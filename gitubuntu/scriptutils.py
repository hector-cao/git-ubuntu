from collections import namedtuple
import functools
import hashlib
import multiprocessing
import os
import sys
import subprocess
import time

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

from gitubuntu.run import run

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
    phasing_main=1,
    dry_run=False,
    use_whitelist=True,
    reimport=False,
)


def should_import_srcpkg(
    pkgname,
    component,
    whitelist,
    blacklist,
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
    whitelist - a list of of packages to always import
    blacklist - a list of packages to never import
    phasing_main - a integer percentage of all packages in main to import
    phasing_universe - a integer percentage of all packages in universe to import

    Returns:
    True if @pkgname should be imported, False if not.
    """
    if pkgname in blacklist:
        return False
    if pkgname in whitelist:
        return True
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


def import_srcpkg(pkgname, dry_run, reimport):
    """Invoke git ubuntu import on @pkgname

    Arguments:
    pkgname - string name of a source package
    dry_run - a boolean to indicate a dry-run operation
    reimport - a boolean to indicate a reimport operation

    Returns:
    A tuple of a string and a boolean, where the boolean is the success
    or failure of the import and the string is the package name.
    """
    # try up to 3 times before declaring failure, in case of
    # racing with the publisher finalizing files and/or
    # transient download failure

    for attempt in range(3):
        cmd = [
            'git',
            'ubuntu',
            'import',
            '-l',
            'usd-importer-bot',
        ]
        if reimport:
           cmd.append('--reimport')
        cmd.append(pkgname)
        try:
            print(' '.join(cmd))
            if not dry_run:
                run(cmd, check=True)
            return pkgname, True
        except subprocess.CalledProcessError:
            print(
                "Failed to import %s (attempt %d/3)" % (
                    pkgname,
                    attempt+1,
                )
            )
            time.sleep(10)

    return pkgname, False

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
    reimport,
    pkgnames,
):
    """Use a multiprocessing.Pool to parallel import source packages

    Arguments:
    num_workers - integer number of worker processes to use
    dry_run - a boolean to indicate a dry-run operation
    reimport- a boolean to indicate a reimport operation
    pkgnames - a list of string names of source packages
    """
    map_args = [
        functools.partial(
            import_srcpkg,
            dry_run=dry_run,
            reimport=reimport,
        ),
        pkgnames,
    ]

    if num_workers:
        with multiprocessing.Pool(processes=num_workers) as pool:
            results = pool.map(*map_args)
    else:
        results = map(*map_args)

    return (
        [pkg for pkg, success in results if success],
        [pkg for pkg, success in results if not success],
    )
