import bz2
from collections import namedtuple
import functools
import gzip
import hashlib
import itertools
import lzma
import multiprocessing
import os
import sys
import subprocess
import time

import debian.deb822
import pkg_resources

# We expect to be running from a git repository in master for this
# script, because the snap's python code is not exposed except within
# the snap
try:
    REALPATH = os.readlink(__file__)
except OSError:
    REALPATH = __file__
sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(REALPATH), os.path.pardir)
    )
)

import gitubuntu.apt_repo
from gitubuntu.run import run
from gitubuntu.source_information import GitUbuntuSourceInformation

Defaults = namedtuple(
    'Defaults',
    [
        'num_workers',
        'whitelist',
        'blacklist',
        'phasing_universe',
        'phasing_main',
        'dry_run',
        'use_whitelist',
        'reimport',
    ],
)

DEFAULTS = Defaults(
    num_workers=10,
    whitelist=pkg_resources.resource_filename(
        'gitubuntu',
        'source-package-whitelist.txt',
    ),
    blacklist=pkg_resources.resource_filename(
        'gitubuntu',
        'source-package-blacklist.txt',
    ),
    phasing_universe=0,
    phasing_main=100,
    dry_run=False,
    use_whitelist=True,
    reimport=False,
)

UBUNTU_SOURCES_ROOT = 'http://archive.ubuntu.com/ubuntu'
DEBIAN_SOURCES_ROOT = 'http://cdn-fastly.deb.debian.org/debian'

def should_import_srcpkg(
    pkgname,
    component,
    phasing_main,
    phasing_universe,
):
    """indicate if a given source package should be imported

    The phasing is implemented similarly to update-manager. If the
    md5sum of the source package name is less than the (appropriate
    percentage * 2^128) (the maximum representable md5sum), the source
    package name is in the appropriate phasing set.

    Arguments:
    pkgname - string name of a source package
    component - string archive component of @pgkname
    phasing_main - a integer percentage of all packages in main to import
    phasing_universe - a integer percentage of all packages in universe to import

    Returns:
    True if @pkgname should be imported, False if not.
    """
    md5sum = int(
        hashlib.md5(
            pkgname.encode('utf-8')
        ).hexdigest(),
        16,
    )
    if component == 'main':
        if md5sum <= (phasing_main / 100) * (2**128):
            return True
    elif component == 'universe':
        if md5sum <= (phasing_universe / 100) * (2**128):
            return True
    # skip partner and multiverse for now
    return False

def _iter_source_paragraphs(
    base_url,
    series,
    component,
    pocket_suffix,
    trusted_keyring_paths,
):
    """Helper generator of Sources file contents

    :param str base_url: a URL of the top-level apt repository to search,
        e.g. 'http://archive.ubuntu.com/ubuntu'
    :param str series: the name of a series, e.g., 'xenial'
    :param str component: name of the component, e.g., 'main'
    :param str pocket_suffix: the pocket suffix, e.g., '-updates'
    :param list(str) trusted_keyring_paths: filesystem paths to gpg keyrings to
        trust. See gitubuntu.apt_repo.Release.from_base_url() for details.

    :rtype: sequence(debian.Deb822)
    :returns: a sequence of debian.Deb822 objects for each paragraph
        in satisfying the specified constraints.
    """
    release = gitubuntu.apt_repo.Release.from_base_url(
        base_url=base_url,
        suite=series + pocket_suffix,
        trusted_keyring_paths=trusted_keyring_paths,
    )

    compressions = {
        '.xz': lzma.decompress,
        '.bz2': bz2.decompress,
        '.gz': gzip.decompress,
    }

    file_prefix = '%s/source/Sources' % component
    for compression, decompresser in compressions.items():
        if release.has_file(file_prefix + compression):
            return debian.deb822.Sources.iter_paragraphs(
                decompresser(
                    release.get_file_bytes(file_prefix + compression)
                ),
                use_apt_pkg=False,
            )
    else:
        raise RuntimeError(
            "Unable to find any Sources file for component=%s, "
            "series=%s, pocket=%s" % (
                component,
                series,
                pocket_suffix,
            )
        )

def srcpkgs_to_import_list(
    phasing_main,
    phasing_universe,
    trusted_keyring_paths,
):
    """Obtain a list of source package names satisfying some criteria

    Packages only published in Debian are treated like universe
    packages.

    :param int phasing_main: the percentage of all packages in main to import.
    :param int phasing_universe: the percentage of all packages in universe to
        import.
    :param list(str) trusted_keyring_paths: filesystem paths to gpg keyrings to
        trust. See gitubuntu.apt_repo.Release.from_base_url() for details.

    :rtype: set(str)
    :returns: a set of source package names that should be imported, which can
        be empty.

    :raises RuntimeError: if any active component/series/pocket URL is not
        found.
    """

    all_ubuntu_pkgnames = set()
    pkgnames_to_import = set()

    for series in GitUbuntuSourceInformation(
        'ubuntu'
    ).active_series_name_list:
        for pocket_suffix in ['-proposed', '-updates', '-security', '']:
            for component in ['main', 'universe']:
                for src in _iter_source_paragraphs(
                    base_url=UBUNTU_SOURCES_ROOT,
                    series=series,
                    component=component,
                    pocket_suffix=pocket_suffix,
                    trusted_keyring_paths=trusted_keyring_paths,
                ):
                    pkgname = src['Package']
                    all_ubuntu_pkgnames.add(pkgname)
                    if should_import_srcpkg(
                        pkgname=pkgname,
                        component=component,
                        phasing_main=phasing_main,
                        phasing_universe=phasing_universe,
                    ):
                        pkgnames_to_import.add(pkgname)

    # find source packages only published in Debian and treat them like
    # they are in Universe
    for series in GitUbuntuSourceInformation(
        'debian'
    ).active_series_name_list:
        for src in _iter_source_paragraphs(
            base_url=DEBIAN_SOURCES_ROOT,
            series=series,
            component='main',
            pocket_suffix='',
            trusted_keyring_paths=trusted_keyring_paths,
        ):
            pkgname = src['Package']
            if pkgname not in all_ubuntu_pkgnames:
                if should_import_srcpkg(
                    pkgname=pkgname,
                    component='universe',
                    phasing_main=phasing_main,
                    phasing_universe=phasing_universe,
                ):
                    pkgnames_to_import.add(pkgname)

    return pkgnames_to_import

def import_srcpkg(request, dry_run, lp_user, lp_owner):
    """Invoke git ubuntu import on an import request

    :param ImportRequest request: the package request, as returned
        by importer_service.State.get_pending_imports().
    :param bool dry_run: a boolean to indicate a dry-run operation
    :param str lp_user: the LP user to authenticate against for the import, as
        passed to "git ubuntu import -l"
    :param str lp_owner: the LP user or team holding the target imported
        repository, as passed to "git ubuntu import -o"

    :rtype: tuple(ImportRequest, bool)
    :returns: the original request together with a boolean describing the
        success (True) or failure (False) of the import.
    """
    # try up to 3 times before declaring failure, in case of
    # racing with the publisher finalizing files and/or
    # transient download failure

    for attempt in range(3):
        cmd = [
            'git',
            'ubuntu',
            'import',
        ]
        if lp_user:
            cmd.extend(['-l', lp_user])
        if lp_owner:
            cmd.extend(['-o', lp_owner])
        if request.level == request.level.REIMPORT:
           cmd.append('--reimport')
        cmd.append(request.package)
        try:
            print(' '.join(cmd))
            if not dry_run:
                run(cmd, check=True)
            return request, True
        except subprocess.CalledProcessError:
            print(
                "Failed to import %s (attempt %d/3)" % (
                    request.package,
                    attempt+1,
                )
            )
            time.sleep(10)

    return request, False

def setup_git_config(
    name='Ubuntu Git Importer',
    email='usd-importer-announce@lists.canonical.com',
):
    """Ensure global required Git configuration values are set

    Arguments:
    name - string name to set as user.name in Git config
    email - string email to set as user.email in Git config
    """
    try:
        run(['git', 'config', '--global', 'user.name'], check=True)
    except subprocess.CalledProcessError:
        run(['git', 'config', '--global', 'user.name', name])
    try:
        run(['git', 'config', '--global', 'user.email'], check=True)
    except subprocess.CalledProcessError:
        run(['git', 'config', '--global', 'user.email', email])

def pool_map_import_srcpkg(
    num_workers,
    dry_run,
    requests,
    lp_user,
    lp_owner,
):
    """Use a multiprocessing.Pool to parallel import source packages

    :param int num_workers: the number of worker processes to use.
    :param bool dry_run: whether to do a dry-run operation.
    :param list(tuple(str, bool)) requests: a list of package import requests
        in the form returned by importer_service.State.get_pending_imports().
    :param str lp_user: the LP user to authenticate against for the import, as
        passed to "git ubuntu import -l"
    :param str lp_owner: the LP user or team holding the target imported
        repositories, as passed to "git ubuntu import -o"
    """
    map_args = [
        functools.partial(
            import_srcpkg,
            dry_run=dry_run,
            lp_user=lp_user,
            lp_owner=lp_owner,
        ),
        requests,
    ]

    if num_workers:
        with multiprocessing.Pool(processes=num_workers) as pool:
            results = pool.map(*map_args)
    else:
        results = map(*map_args)

    return (
        [request for request, success in results if success],
        [request for request, success in results if not success],
    )
