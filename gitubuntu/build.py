# git ubuntu build usage
# Equivalent of running dpkg-buildpackage from the current directory

# uses a cache in .git/
# 1) grab orig tarballs to build with
#    a) if native package, skip
#    b) look up required upstream version based upon debian/changelog in
#    working directory
#    c) does .git/build_cache/<srcpkg>/<upstream version>/<dsc file> exist
#    d) does every orig tarball file mentioned in dsc file exist in
#    .git/build_cache/<srcpkg>/<upstream version>/ or ../
#    e) if yes, success
#    f) if no, for distro in ubuntu, debian
#        i) walk lp publishing history for srcpkg in distro backwards
#        ii) if upstream versions match, pull dsc, orig tarballs into
#        .git/build_cached/<srcpkg>/<upstream version/<dsc file>
# 2) call dpkg-buildpackage $@

import argparse
from collections import namedtuple
from contextlib import ExitStack
import functools
from itertools import filterfalse
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
import tempfile
import time
import traceback
from gitubuntu.__main__ import top_level_defaults
from gitubuntu.cache import CACHE_PATH
from gitubuntu.dsc import GitUbuntuDsc
import gitubuntu.lint
import gitubuntu.git_repository
from gitubuntu.run import (
    decode_binary,
    get_cmd_in_origpath,
    run,
    runq,
    run_lxc,
)
from gitubuntu.source_information import (
    GitUbuntuSourceInformation,
    NoPublicationHistoryException,
    derive_source_from_series,
    derive_codename_from_series,
)
from gitubuntu.test_util import get_test_changelog
try:
    pkg = 'python3-debian'
    from debian.debfile import PART_EXTS
    pkg = 'python3-petname'
    import petname
    pkg = 'python3-pygit2'
    import pygit2
    pkg = 'python3-pytest'
    import pytest
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

from distro_info import DebianDistroInfo, UbuntuDistroInfo


# We don't really know for certain if we have the correct set of orig tarballs
# in the parent directory until we try to build the package. To try and infer
# the real truth without trying to build it would involve re-implementing some
# of dpkg-source, which we'd like to avoid. Instead, we will attempt various
# ways of fetching the orig tarballs and consider it done when a build is
# successful.

# An "orig search list" is a list of OrigSearchListEntry namedtuples that tells
# us in what order to look for an orig tarball using different sources and
# mechanisms.
OrigSearchListEntry = namedtuple(
    'OrigSearchListEntry',
    [
        'mechanism',   # how we look
        'source',      # where we look (eg. 'debian' or 'ubuntu')
        'must_build',  # whether a build failure terminates the search
    ],
)


# All of the fetch* functions have expected semantics:
# - They take a gitubuntu.git_repository.Changelog object and a source
#   string (see OrigSearchListEntry for the possible values)
# - They return:
#   - None if nothing has been done, and the parent directory does not
#     contain suitable orig tarballs
#   - A list of string paths on the filesystem that contain tarballs
#     needed to build, which might be empty.

def fetch_orig_noop(changelog, source):
    """Just return an empty list

    Used for a "nothing: just try to build it" fetch mechanism that complies
    with the generic fetch mechanism protocol. This is useful if the package
    can have no orig tarball because it is a native package, for example.
    """
    return []


def fetch_orig_from_parent_dir(changelog, source):
    """Look for orig tarballs in the parent directory

    @changelog: gitubuntu.git_repository.Changelog object representing required version
    @source: ignored; only to match generic fetch mechanism protocol

    Returns the list of orig tarball paths if found using a regex

    XXX Before 1.0, this should be updated to use pristine-tar, if
    possible, to see if the provided tarballs are verifiable. We can use
    derive_source_from_changelog to determine which pristine-tar
    branches to use. An exception should be raised if they fail to
    verify.
    XXX It is unclear what to do if tarballs are present in the parent
    directory, but not in pristine-tar. By default, I think we should
    use them (perhaps with a warning) and provide a mechanism to
    override that behavior (e.g., by allowing the user to specify the
    mechanism explicitly to be launchpad or pristine-tar)

    Returns None if orig tarballs were not found in the parent directory.
    """
    assert changelog.upstream_version and changelog.srcpkg
    prefix = '%s_%s.orig.tar.' % (changelog.srcpkg, changelog.upstream_version)
    possible_filenames = frozenset([
        (prefix + ext) for ext in PART_EXTS
    ])
    for f in possible_filenames:
        path = os.path.join(os.path.pardir, f)
        if os.path.exists(path):
            return [path,]
    return None


def _symlink_into_parent_dir(path):
    """Sybmolic link file into parent directory.

    @param path: string path of the target of the intended link

    Creates a symlink with the same name as the target file in the parent
    directory.

    Returns as a string the relative path to the new symlink.
    """
    destination_path = os.path.join(os.path.pardir, os.path.basename(path))
    if os.path.exists(destination_path):
        if not os.path.islink(destination_path):
            raise FileExistsError('File exists %s' % destination_path)
        target = os.readlink(destination_path)
        if not target.startswith('/'):
            target = os.path.join(os.path.dirname(destination_path), target)
        if target == path:
            return None
        raise FileExistsError('Link at %s does not point to %s' %
            (
                destination_path,
                path,
            )
        )
    os.symlink(path, destination_path)
    return destination_path


def _populate_cache(cache, src_path, cache_file_name=None):
    """Copy file to path in cache

    @param cache: path to cache directory
    @param src_path: path to file to cache
    @param cache_file_name: name of file to store in cache. If None, use
    the same name as src_path

    returns path to cached file
    """

    if cache_file_name is None:
        cache_file_name = os.path.basename(src_path)

    target_path = os.path.join(cache, cache_file_name)
    shutil.copyfile(
        src_path,
        target_path,
    )

    return target_path


def _symlink_paths_into_parent_dir(paths):
    """Symbolic link a list of paths into parent directory.

    @param paths: list of paths to symlink into parent directory

    Creates a symlink with the same name as the target file in the parent
    directory.

    Returns as a string the relative path to the new symlink.
    """
    # refuse to override a file without force
    # if a file already exists and points to where we want it, that's ok
    # if a file already exists and is either not a link or does not
    # point where we want it, raise an exception

    unwind_unlink_paths = []
    for path in paths:
        try:
            new_path = _symlink_into_parent_dir(path)
            if new_path is not None:
                unwind_unlink_paths.append(new_path)
        except:
            for path in unwind_unlink_paths:
                os.unlink(path)
            raise


def fetch_orig_from_cache(changelog, source, dl_cache=None):
    """Look for orig tarballs in the download cache

    @param changelog: gitubuntu.git_repository.Changelog object representing required
    version
    @param source: 'debian' or 'ubuntu': which cache to use
    @param dl_cache: string path to use as the cache directory; if
    None the the global CACHE_PATH is used

    Returns a list of orig tarball paths if found and the dsc verifies.
    Returns None if no matching upstream version was found in the cache.

    Raises XXX if a dsc found but failed to verify.
    """
    assert changelog.upstream_version and changelog.srcpkg
    cached_dsc_path = os.path.join(
        dl_cache or os.path.join(
            os.getcwd(),
            os.getenv('GIT_DIR', '.git'),
            CACHE_PATH
        ),
        source,
        changelog.srcpkg,
        changelog.upstream_version,
        'DSC',
    )
    try:
        dsc = GitUbuntuDsc(cached_dsc_path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if dsc.verify() is None:
        logging.warn(
            "Cache dir found, but verification of orig tarball(s) failed."
        )
        return None # XXX decide - see docstring

    orig_paths = dsc.all_tarball_paths
    _symlink_paths_into_parent_dir(orig_paths)
    return orig_paths


def fetch_orig_from_pristine_tar(changelog, source, repo):
    """Fetch orig tarballs from pristine-tar branches

    @changelog: gitubuntu.git_repository.Changelog object representing required version
    @source: 'debian' or 'ubuntu': which branch to use
    @repo: gitubuntu.git_repository.GitRepository object containing pristine-tar data

    Returns a list of orig tarball paths if found and extracted to
    parent directory.
    Returns None if matching orig tarballs were not found in the
    pristine-tar branches.
    """
    try:
        results = repo.pristine_tar_exists(
            changelog.srcpkg,
            changelog.upstream_version,
        )
    except gitubuntu.git_repository.MultiplePristineTarFoundError as e:
        logging.warning("%s. This is often because the orig "
            "tarball compression changed and it is not possible "
            "to determine which tarball to use automatically.", e
        )
        return None

    if len(results) == 0:
        logging.warning("No pristine-tar data found for %s",
            changelog.upstream_version
        )
        return None

    if len(results) == 1 and source not in results:
        logging.warning("pristine-tar data found for %s, but expected to "
            "find %s", next(iter(results)), source
        )
        return None

    if len(results) == 2:
        logging.warning("pristine-tar data found for both debian and "
            "ubuntu, using %s", source
        )

    try:
        return repo.pristine_tar_extract(
            changelog.srcpkg,
            changelog.upstream_version,
            source,
        )
    except CalledProcessError:
        return None


def fetch_orig_from_launchpad(changelog, source, pullfile, retries,
    retry_backoffs, dl_cache=None,
):
    """Fetch orig tarballs from Launchpad

    @changelog: gitubuntu.git_repository.Changelog object representing required version
    @source: 'debian' or 'ubuntu': which Launchpad distribution to search

    Returns a list of matching orig tarball paths if found and extracted
    to parent directory.

    Returns None if matching orig tarballs were not found in the
    specified distribution in Launchpad.
    """
    assert changelog.upstream_version and changelog.srcpkg
    assert source in ['debian', 'ubuntu']
    dist_sinfo = GitUbuntuSourceInformation(
        dist_name=source,
        pkgname=changelog.srcpkg,
        pull_overrides_filename=os.path.abspath(pullfile),
        retries=retries,
        retry_backoffs=retry_backoffs,
    )

    try:
        versions_published = dist_sinfo.launchpad_versions_published(
            workdir=dl_cache,
            sorted_by_version=True,
        )
    except NoPublicationHistoryException:
        logging.warning(
            "No publication history found for %s in %s. ",
            changelog.srcpkg,
            source,
        )
        return None

    for spi in versions_published:
        logging.debug(
            "Checking if upstream version of publish %s matches %s",
            spi.version,
            changelog.upstream_version,
        )
        if spi.upstream_version < changelog.upstream_version:
            logging.info(
                "New upstream version detected (%s) which is after the last "
                "published upstream version (%s).",
                changelog.upstream_version,
                spi.upstream_version,
            )
            return None
        elif spi.upstream_version == changelog.upstream_version:
            logging.debug(
                "Upstream version of publish %s matches",
                spi.version,
            )

            spi.pull()
            dsc = GitUbuntuDsc(spi.dsc_pathname)
            orig_paths = dsc.all_tarball_paths
            if dl_cache is None:
                _symlink_paths_into_parent_dir(orig_paths)
            else:
                srcpkg_cache_dir = os.path.join(
                    dl_cache,
                    derive_source_from_changelog(changelog),
                    changelog.srcpkg,
                    changelog.upstream_version,
                )
                if not os.path.isdir(srcpkg_cache_dir):
                    os.makedirs(srcpkg_cache_dir, exist_ok=True)
                # populate cache
                logging.debug("Caching dsc file")
                _populate_cache(srcpkg_cache_dir, dsc.dsc_path, 'DSC')

                cached_paths  = []
                for path in orig_paths:
                    cached_paths.append(_populate_cache(srcpkg_cache_dir, path))
                _symlink_paths_into_parent_dir(cached_paths)

            return orig_paths

    # Fell out of the for loop: didn't find anything.
    return None


def check_repository(repo, commitish):
    try:
        stdout, _ = run(['git', 'status', '--porcelain'])
    except CalledProcessError:
        logging.error('Is the current directory a git repository?')
        return False

    try:
        repo.get_commitish(commitish)
    except:
        logging.error(
            "%s is not a defined object in this git repository.",
            commitish,
        )
        return False

    if len(stdout) > 0:
        logging.warning(
            "Working tree is not clean. `git status` output follows."
        )
        run(['git', 'status'], stdout=None)
        return False

    if not os.path.isfile('debian/changelog'):
        logging.error(
            "No debian/changelog found, is this a source "
            "package repository? See `git ubuntu clone`."
        )
        return False

    return True


def main(
    repo,
    commitish,
    search_list,
    rem_args,
    for_merge,
    sign,
    use_lxd=True,
    keep_build_env=False,
    lxd_profile=None,
    lxd_image=None,
    retries=top_level_defaults.retries,
    retry_backoffs=top_level_defaults.retry_backoffs,
):
    """main entry point for build

    @param repo: a gitubuntu.git_repository.GitUbuntuRepository object
    @param commitish: string commitish to build
    @param search_list: list of OrigSearchListEntry namedtuples
    @param rem_args: list of remaining arguments to pass onto dpkg-buildpackage
    @param for_merge: if True, the build is an Ubuntu merge
    @param sign: if True, sign the resulting changes file
    @param use_lxd: if True, use a LXD container to build the package
    @param keep_build_env: if True, do not purge the build environment
    after building
    @param lxd_profile: string LXD profile to use, if @use_lxd is True.
    If None, the default profile is used.
    @param lxd_image: string LXD image to use, if @use_lxd is True.
    If None, the image will be derived from HEAD:debian/changelog
    @param retries: integer number of download retries to attempt
    @param retry_backoffs: list of backoff durations to use between retries

    Returns the list of paths to built files, if any.
    """
    if not check_repository(repo, commitish):
        return []

    try:
        pkg_remote_branch_string = gitubuntu.lint.derive_target_branch(
            repo,
            commitish,
        )

        # Implies a merge
        if 'debian' in pkg_remote_branch_string or for_merge:
            oldubuntu_version, _ = repo.get_changelog_versions_from_treeish(
                'pkg/ubuntu/devel',
            )
            if all('-v' not in arg for arg in rem_args):
                rem_args.append('-v%s' % oldubuntu_version)
            else:
                logging.warning(
                    "-v specified manually, not passing -v%s automatically",
                    oldubuntu_version,
                )

        files = fetch_orig_and_build(
            repo,
            commitish,
            search_list,
            rem_args,
            use_lxd,
            keep_build_env,
            lxd_profile,
            lxd_image,
            retries,
            retry_backoffs,
        )
        if len(files) and sign:
            changes_files = [f for f in files if 'changes' in f]
            if len(changes_files) == 0:
                logging.error("No changes file")
            if len(changes_files) > 1:
                logging.error("Multiple changes files?")

            changes_file = changes_files.pop()
            try:
                logging.info("Signing changes file %s", changes_file)
                run(['debsign', '-p%s' % _gpg_abspath(), changes_file,])
            except CalledProcessError as e:
                raise RuntimeError(
                    "Failed to sign changes file %s" % changes_file
                ) from e
        return files
    except RuntimeError as e:
        traceback.print_exc()
        return []


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description='Build a git-ubuntu-cloned tree with dpkg-buildpackage',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        usage='%(prog)s [options] -- ...',
        epilog='Any arguments after -- are passed to dpkg-buildpackage.'
                 )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('build', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('--dl-cache', type=str,
        help='Cache directory for downloads.',
        default=os.path.join(
            os.getcwd(),
            os.getenv('GIT_DIR', '.git'),
            CACHE_PATH
        ),
    )
    parser.add_argument('--sign', action='store_true',
        help="Sign the resulting changes file with debsign.",
    )
    parser.add_argument(
        '--for-merge',
        action='store_true',
        help="Build an Ubuntu merge. Implies searching Debian for "
            "published versions first.",
    )
    parser.add_argument(
        '--no-pristine-tar',
        action='store_true',
        help="Do not use pristine-tar branches to generate orig "
            "tarballs. This can be necessary as we stabilize the pristine-tar "
            "data generation, particularly if multiple component tarballs are "
            "present.",
    )
    parser.add_argument(
        '--no-lxd',
        action='store_true',
        help="Do not use LXD to build the package, but build directly "
            "on the host.",
    )
    parser.add_argument(
        '--keep-build-env',
        action='store_true',
        help="Do not remove the build environment. By default, the "
            "build environment is removed.",
    )
    parser.add_argument(
        '--lxd-profile',
        type=str,
        help="LXD profile to use. If not specified, the default profile "
            "is used.",
    )
    parser.add_argument(
        '--lxd-image',
        type=str,
        help="LXD image to use. If not specified, the image will be "
             "derived from distribution value of HEAD:debian/changelog.",
    )
    parser.add_argument(
        '--commit',
        type=str,
        help="Git commitish to build.",
        default='HEAD',
    )
    parser.add_argument('rem_args', help=argparse.SUPPRESS,
                        nargs=argparse.REMAINDER)
    if not subparsers:
        return parser.parse_args()
    return 'build - %s' % kwargs['description']


def derive_orig_search_list_from_args(
    repo,
    commitish,
    for_merge,
    no_pristine_tar,
    pullfile=top_level_defaults.pullfile,
    retries=top_level_defaults.retries,
    retry_backoffs=top_level_defaults.retry_backoffs,
    dl_cache=None,
):
    native = is_native_package(
        repo.get_changelog_from_treeish(commitish)
    )

    if native:
        # No orig tarball required
        return [
            OrigSearchListEntry(
                mechanism=fetch_orig_noop,
                source=[],
                must_build=True,
            ),
        ]

    source = 'debian' if for_merge else 'ubuntu'
    orig_search_list = [
        OrigSearchListEntry(
            mechanism=fetch_orig_from_parent_dir,
            source=None,
            must_build=True,
        ),
        OrigSearchListEntry(
            mechanism=fetch_orig_from_cache,
            source=source,
            must_build=False,
        ),
    ]
    if not no_pristine_tar:
        orig_search_list.append(
            OrigSearchListEntry(
                mechanism=functools.partial(fetch_orig_from_pristine_tar,
                    repo=repo,
                ),
                source=source,
                must_build=False,
            )
        )
    orig_search_list.extend([
        OrigSearchListEntry(
            mechanism=functools.partial(fetch_orig_from_launchpad,
                pullfile=pullfile,
                retries=retries,
                retry_backoffs=retry_backoffs,
                dl_cache=dl_cache,
            ),
            source=source,
            must_build=False,
        ),
    ])

    return orig_search_list


def cli_main(args, default_rem_args=None):
    if default_rem_args is None:
        default_rem_args = ['-i', '-I', '-us', '-uc']

    if len(args.rem_args) > 0:
        rem_args = (default_rem_args +
                    [a for a in args.rem_args[1:] if a not in default_rem_args])
    else:
        rem_args = default_rem_args

    if args.for_merge:
        rem_args.append('-sa')

    repo = gitubuntu.git_repository.GitUbuntuRepository('.')

    try:
        repo.get_commitish(args.commit)
    except:
        logging.error(
            "%s is not a defined object in this git repository.",
            args.commit,
        )
        return 1

    try:
        orig_search_list = derive_orig_search_list_from_args(
            repo,
            args.commit,
            args.for_merge,
            args.no_pristine_tar,
            args.pullfile,
            args.retries,
            args.retry_backoffs,
            args.dl_cache,
        )
    except NativenessMismatchError as e:
        logging.error("%s" % e)
        return 1

    # See http://pad.ubuntu.com/KKB1kMR0JH for logic
    if len(
        main(
            repo,
            args.commit,
            orig_search_list,
            rem_args,
            for_merge=args.for_merge,
            sign=args.sign,
            use_lxd=not args.no_lxd,
            keep_build_env=args.keep_build_env,
            lxd_profile=args.lxd_profile,
            lxd_image=args.lxd_image,
            retries=args.retries,
            retry_backoffs=args.retry_backoffs,
        )
    ) > 0:
        return 0
    else:
        return 1


def derive_source_from_changelog(changelog):
    series = changelog.distribution.split('-')[0]
    return derive_source_from_series(series)

@pytest.mark.parametrize('changelog_name, expected', [
    ('test_distribution_source_1', 'ubuntu'),
    ('test_distribution_source_2', 'ubuntu'),
    ('test_distribution_source_3', 'debian'),
    ('test_distribution_source_4', 'ubuntu'),
])
def test_derive_source_from_changelog(changelog_name, expected):
    assert derive_source_from_changelog(
        get_test_changelog(changelog_name),
    ) == expected

def derive_codename_from_changelog(changelog):
    series = changelog.distribution.split('-')[0]
    return derive_codename_from_series(series)

@pytest.mark.parametrize('changelog_name, expected', [
    ('test_distribution_source_1', 'xenial'),
    ('test_distribution_source_2', 'zesty'),
    ('test_distribution_source_3', 'sid'),
])
def test_derive_codename_from_changelog(changelog_name, expected):
    assert derive_codename_from_changelog(
        get_test_changelog(changelog_name),
    ) == expected
    with pytest.raises(ValueError):
        derive_codename_from_changelog(
            get_test_changelog('test_distribution_source_4'),
        )

def expand_changelog_source_aliases(orig_search_list, changelog):
    """Replace 'changelog' sources by reading debian/changelog

    @param orig_search_list: list of OrigSearchListEntry namedtuples
    Returns: a sequence with changelog sources expanded
    """
    for entry in orig_search_list:
        if entry.source == 'changelog':
            yield entry._replace(
                source=derive_source_from_changelog(changelog),
            )
        else:
            yield entry


def do_build(
    repo,
    commitish,
    tarballs,
    rem_args,
    use_lxd,
    keep_build_env,
    lxd_profile,
    lxd_image,
    retries,
    retry_backoffs,
):
    with ExitStack() as stack:
        changelog = repo.get_changelog_from_treeish(commitish)

        commitish_tree_hash = str(repo.get_commitish(commitish).peel(pygit2.Tree).id)

        if gitubuntu.git_repository.is_3_0_quilt(repo, commitish):
            tree_hash = repo.quiltify_and_changelogify_tree_hash(commitish)
        else:
            tree_hash = commitish_tree_hash

        archive_tarball = stack.enter_context(
            tempfile.NamedTemporaryFile(
                suffix='.tar.gz',
            )
        )
        archive_prefix = '%s-%s' % (
            changelog.srcpkg,
            changelog.version,
        )
        cmd = [
            'git',
            'archive',
            '-o', archive_tarball.name,
            '--prefix=%s/' % archive_prefix,
            tree_hash,
        ]
        try:
            run(cmd)
        except Exception as e:
            raise RuntimeError("Failed to archive the repository") from e

        if use_lxd:
            built_files = do_build_lxd_exitstack(
                changelog,
                archive_tarball.name,
                tarballs,
                rem_args,
                keep_build_env,
                lxd_profile,
                lxd_image,
                retries,
                retry_backoffs,
                stack,
            )
        else:
            built_files = do_build_host_exitstack(
                changelog,
                archive_prefix,
                archive_tarball.name,
                tarballs,
                rem_args,
                keep_build_env,
                stack,
            )

        # Did we do a quiltify/changelogify fixup?
        if commitish_tree_hash != tree_hash:
            fixup_commit_hash = repo.commit_tree_hash(
                tree_hash=tree_hash,
                parents=[commitish],
                log_message=b'Automatically generated git-ubuntu fixup.',
                fallback_author=None,
                fallback_date=None,
            )
            logging.info(
"""We automatically generated fixup changes relative to
%s as commit %s.
If you would like to create a branch at that commit, run:
\tgit checkout -b <branch name> %s""",
                commitish,
                fixup_commit_hash,
                fixup_commit_hash,
            )

        return built_files

def do_build_host_exitstack(
    changelog,
    archive_prefix,
    archive_tarball_name,
    tarballs,
    rem_args,
    keep_build_env,
    stack,
):
    tempdir = tempfile.mkdtemp()
    if keep_build_env:
        logging.info(
            "Not cleaning up build directory %s, it will need to be "
            "manually removed",
            tempdir,
        )
    else:
        stack.callback(shutil.rmtree, tempdir)

    for tarball in tarballs:
        shutil.copy(tarball, tempdir)

    try:
        run(['tar', 'zxCf', tempdir, archive_tarball_name,])
    except Exception as e:
        raise RuntimeError(
            "Failed to untar archive tarball in temporary directory"
        ) from e

    oldcwd = os.getcwd()
    stack.callback(os.chdir, oldcwd)
    os.chdir(os.path.join(tempdir, archive_prefix))

    old_pardir_contents = set(os.listdir(os.pardir))
    run(['dpkg-buildpackage'] + list(rem_args))
    new_pardir_contents = set(os.listdir(os.pardir))
    temp_pardir_contents = new_pardir_contents - old_pardir_contents
    built_pardir_contents = []
    for f in temp_pardir_contents:
        shutil.copy(
            os.path.join(os.pardir, f),
            os.path.join(oldcwd, os.pardir)
        )
        built_pardir_contents.append(os.path.join(os.pardir, f))

    return built_pardir_contents

@functools.lru_cache()
def _gpg_abspath():
    orig_gpg = get_cmd_in_origpath('gpg')
    if orig_gpg:
        return orig_gpg
    raise RuntimeError("Unable to find a gpg binary, is it installed?")

def _cleanup_lxd(container_name):
    run_lxc(['stop', '--force', container_name])


def container_has_user(container_name, user):
    """Return boolean indicating if 'user' exists in 'container'."""
    try:
        _run_in_lxd(container_name, ['id', user], verbose_on_failure=False)
        return True
    except CalledProcessError as e:
        if e.returncode != 1:
            raise e
        return False


def container_create_user_if_needed(container_name, user):
    """Create user 'user' in container if it does not exist."""
    if container_has_user(container_name, user):
        return True
    _run_in_lxd(container_name,
                ['adduser', user, '--disabled-password', '--gecos=""'])


def _run_in_lxd(container_name, args, user=None, **kwargs):
    _args = ['exec', container_name, '--',]
    # user == None means run as root
    if user:
        _args.extend(['sudo', '-s', '-H', '-u', user,])
    _args.extend(args)
    return run_lxc(_args, **kwargs)


def derive_image_from_codename(codename):
    """Return a default lxd image input to build a package.

    Codename is like 'buster', 'sid', 'experimental', 'precise', 'bionic' ...
    Return value is 'ubuntu-daily:<codename>' or 'images:debian/<codename>'.

    This is git-ubuntu, so 'unstable' builds in ubuntu."""
    # WARNING: inside a snap, distro_info_data will not receive updates
    # through apt, so distro info data will become out of date.

    fmt_ubuntu = "ubuntu-daily:{codename}"
    fmt_debian = "images:debian/{codename}"

    udi = UbuntuDistroInfo()
    ddi = DebianDistroInfo()
    if codename in ("unstable", "testing"):
        codename = "devel"
        fmt = fmt_ubuntu
    elif codename in udi.all:
        fmt = fmt_ubuntu
    elif codename in ddi.all:
        fmt = fmt_debian
    else:
        raise ValueError("Unknown codename %s" % codename)

    return fmt.format(codename=codename)


def wait_for_container_boot(name, timeout=180):
    """Wait for the container 'name' to finish booting."""
    blob = """\
#!/bin/sh
is_done_cloudinit() { [ -f /run/cloud-init/result.json ]; }
is_done_other() { ping -c 1 archive.ubuntu.com; }

[ -x /usr/bin/cloud-init ] &&
    check=is_done_cloudinit || check=is_done_other

timeout="$1"
while :; do
    $check && exit 0
    read up idle < /proc/uptime
    [ "${up%.*}" -gt "$timeout" ] && exit 1
    sleep 1
done
"""
    _run_in_lxd(name, ['sh', '-c', blob, 'boot-wait', "%s" % int(timeout)])


def install_container_build_deps(name, src_dir):
    """Install build-deps inside container 'name' for package with src_dir.

    Use 'apt-get build-dep' to install dependencies.
    Install 'fakeroot' explicitly as build-dep won't do it for us.  It is
    needed as we build as non-root.

    On older releases (trusty), 'apt-get build-dep' cannot be used, so
    install dependencies with 'mk-build-deps' from devscripts."""
    cd_exec = [
        'sh', '-ec', 'cd "$1" && shift && exec "$@"', 'cd_exec', src_dir]
    env_pre = ['env', 'DEBIAN_FRONTEND=noninteractive']

    try:
        # if eatmydata is available, use it to avoid fsync in pkg installs.
        _run_in_lxd(name, ['which', 'eatmydata'])
        emd = ['eatmydata']
    except CalledProcessError:
        emd = []

    base_apt = emd + [
        'apt-get', '--assume-yes', '--no-install-recommends',
        '--option=DPkg::options::=--force-confdef',
        '--option=DPkg::options::=--force-confold',
        '--option=Debug::pkgProblemResolver=yes']

    try:
        codename = _run_in_lxd(name, ['lsb_release', '-sc'])[0].strip()
    except CalledProcessError:
        codename = "unavailable"

    cmds = [['apt-get', 'update', '--quiet']]
    if codename == "trusty":
        # Trusty's version of apt-get does not support build-dep from a dir.
        # So we have to use mk-build-deps.
        # equivs is needed for use of 'mk-build-deps', but not listed as
        # a depends (or Recommends).
        cmds.append(env_pre + base_apt + ['install', 'devscripts', 'equivs'])
        cmds.append(
            cd_exec + env_pre +
            ['mk-build-deps',  '--install', '--remove',
             '--tool=%s' % ' '.join(base_apt), 'debian/control'])
    else:
        cmds.append(env_pre + base_apt + ['install', 'fakeroot'])
        cmds.append(cd_exec + env_pre + base_apt + ['build-dep', src_dir])

    for cmd in cmds:
        try:
            _run_in_lxd(name, cmd)
        except CalledProcessError as e:
            raise RuntimeError("Failed to run: %s" % ' '.join(cmd)) from e


def do_build_lxd_exitstack(
    changelog,
    archive_tarball_name,
    tarballs,
    rem_args,
    keep_build_env,
    profile,
    image,
    retries,
    retry_backoffs,
    stack,
):
    try:
        run_lxc(['list'])
    except Exception as e:
        raise RuntimeError("LXD running?") from e

    container_name = petname.Generate(2, '-')
    user = 'buildd'
    buildd = "/home/%s/build" % user

    if not image:
        try:
            codename = derive_codename_from_changelog(changelog)
            image = derive_image_from_codename(codename)
        except ValueError:
            logging.error(
                "Unable to determine image for changelog series '%s'\n"
                "Please pass --lxd-image to specify what image to use.",
                codename)

    try:
        run_lxc(['launch', '--ephemeral'] +
                (['--profile=%s' % profile] if profile else []) +
                [image, container_name])
    except Exception as e:
        raise RuntimeError("Failed to launch ephemeral build container") from e

    logging.info("Started build container %s", container_name)
    if not keep_build_env:
        stack.callback(_cleanup_lxd, container_name)
    else:
        logging.info(
            "Not cleaning up build container, it will need to be "
            "manually stopped with:\n\tlxc stop --force %s",
            container_name,
        )

    wait_for_container_boot(container_name, timeout=180)

    container_create_user_if_needed(container_name, user)

    input_files = [archive_tarball_name] + tarballs
    try:
        _run_in_lxd(container_name, ['mkdir', '-p', buildd], user=user)
    except Exception as e:
        raise RuntimeError(
            "Failed creating '%s' as user '%s' in container '%s'" %
            (buildd, user, container_name)) from e

    logging.debug("container=%s build_dir=%s user=%s",
                  container_name, buildd, user)

    try:
        run_lxc(
            ['file', 'push'] + input_files +
            ['%s/%s/' % (container_name, buildd)])
    except Exception as e:
        raise RuntimeError(
            "Failed to push archive tarball to ephemeral build container"
        ) from e

    logging.info(
        "Copied build files to %s %s: %s",
        container_name, buildd,
        [os.path.basename(f) for f in input_files])

    _run_in_lxd(container_name, ['chown', '--recursive', user, buildd])

    try:
        _run_in_lxd(
            container_name,
            [
                'tar',
                'zxCf',
                buildd,
                '%s/%s' % (buildd, os.path.basename(archive_tarball_name)),
            ],
            user=user,
       )
    except Exception as e:
        raise RuntimeError(
            "Failed to untar archive tarball in container"
        ) from e

    container_path = buildd + '/%s-%s' % (
        changelog.srcpkg,
        changelog.version,
    )

    logging.info("Installing build dependencies in %s", container_name)
    install_container_build_deps(container_name, container_path)

    logging.info("Running dpkg-buildpackage in %s", container_name)
    try:
        _run_in_lxd(
            container_name,
            [
                'sh',
                '-c',
                'cd %s && dpkg-buildpackage %s' % (
                    container_path,
                    ' '.join(rem_args),
                ),
            ],
            user=user,
        )
    except Exception as e:
        raise RuntimeError("dpkg-buildpackage failed in the container") from e

    ls_out, _ = _run_in_lxd(
        container_name, ['ls', buildd], user=user)
    new_contents = [f for f in ls_out.splitlines() if f]
    built_contents = (
        set(new_contents) - set([os.path.basename(i) for i in input_files]) -
        set((os.path.basename(container_path),)))
    if not built_contents:
        raise RuntimeError("No new files in build dir. build failed?")
    logging.debug("Build produced files: %s" % built_contents)

    args = ['file', 'pull']
    args.extend([
            '%s%s' % (container_name, os.path.join(buildd, f))
            for f in built_contents
        ]
    )
    args.extend([os.pardir,])
    run_lxc(args)

    return [os.path.join(os.pardir, f) for f in built_contents]


def fetch_orig(
    orig_search_list,
    changelog,
):
    unaliased_orig_search_list = expand_changelog_source_aliases(
        orig_search_list,
        changelog,
    )
    # Follow searches already attempted as a 'changelog' source alias
    # may expand to a duplicate.
    for entry in unique_everseen(unaliased_orig_search_list):
        try:
            mechanism_name = entry.mechanism.__name__
        except AttributeError:
            mechanism_name = entry.mechanism.func.__name__
        tarballs = entry.mechanism(changelog, entry.source)
        if tarballs is None:
            logging.debug('%s(source=%s) failed',
                mechanism_name,
                entry.source,
            )
            continue  # search returned negative; try next search entry
        logging.info('Successfully fetched%susing %s(source=%s)',
            ':\n' + '\n'.join(tarballs) + '\n' if tarballs else ' ',
            mechanism_name,
            entry.source,
        )
        return tarballs

def fetch_orig_and_build(
    repo,
    commitish,
    orig_search_list,
    rem_args=None,
    use_lxd=True,
    keep_build_env=False,
    lxd_profile=None,
    lxd_image=None,
    retries=top_level_defaults.retries,
    retry_backoffs=top_level_defaults.retry_backoffs,
):
    if not rem_args:
        rem_args = []

    changelog = repo.get_changelog_from_treeish(commitish)
    unaliased_orig_search_list = expand_changelog_source_aliases(
        orig_search_list,
        changelog,
    )
    # Follow searches already attempted as a 'changelog' source alias
    # may expand to a duplicate.
    for entry in unique_everseen(unaliased_orig_search_list):
        try:
            mechanism_name = entry.mechanism.__name__
        except AttributeError:
            mechanism_name = entry.mechanism.func.__name__
        tarballs = entry.mechanism(changelog, entry.source)
        if tarballs is None:
            logging.debug('%s(source=%s) failed',
                mechanism_name,
                entry.source,
            )
            continue  # search returned negative; try next search entry
        try:
            built_files = do_build(
                repo,
                commitish,
                tarballs,
                rem_args,
                use_lxd,
                keep_build_env,
                lxd_profile,
                lxd_image,
                retries,
                retry_backoffs,
            )
        except RuntimeError as e:
            if entry.must_build:
                # Build failed and the search list declares this fatal
                logging.error("Failed to build")
                raise RuntimeError("Unable to build using %s(source=%s)" % (
                    mechanism_name,
                    entry.source,
                )) from e
            else:
                # Build failed, but the search list entry declares that
                # this should not be fatal and so we try the next search
                # entry
                # First, remove any tarballs fetched with this mechanism
                for tarball in tarballs:
                    os.remove(tarball)
                logging.debug(
                    "Ignoring failure to build using %s(source=%s)",
                    mechanism_name,
                    entry.source,
                )
                continue
        else:
            logging.info('Successfully built%susing %s(source=%s)',
                ':\n' + '\n'.join(built_files) + '\n' if built_files else ' ',
                mechanism_name,
                entry.source,
            )
            return built_files
    else:
        raise RuntimeError(
            "All potential search mechanisms were tried, "
            "but none produced a successful build."
        )


class NativenessMismatchError(Exception): pass

def is_native_package(changelog):
    """Determine if package is native

    @changelog: gitubuntu.git_repository.Changelog object

    os.getpwd() is used to look for debian/source/format
    """
    version_is_native = '-' not in changelog.version

    try:
        with open('debian/source/format', 'r') as f:
            if 'native' not in f.read() and version_is_native:
                raise NativenessMismatchError(
                    "Native versioning found in debian/changelog, but "
                    "debian/source/format does not indicate a native "
                    "source package."
                )
    except FileNotFoundError:
        logging.warning(
            "No debian/source/format file found. "
            "Unable to verify native packaging format."
        )
        return version_is_native


# Adapted from https://docs.python.org/3/library/itertools.html
def unique_everseen(iterable):
    "List unique elements, preserving order. Remember all elements ever seen."
    # unique_everseen('AAAABBBCCDAABBB') --> A B C D
    seen = set()
    # I'm not sure I like the idea of modifying the seen set during the
    # iteration of filterfalse. This then depends on the exact evaluation
    # order of filterfalse (eg. if it started looking ahead, this function
    # would return incorrect results). But this is what the officially
    # documented example does.
    for element in filterfalse(seen.__contains__, iterable):
        seen.add(element)
        yield element
@pytest.mark.parametrize('iterable, expected', [
    ('AAAABBBCCDAABBB', ['A', 'B', 'C', 'D']),
])
def test_unique_everseen(iterable, expected):
    assert list(unique_everseen(iterable)) == expected
