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
from itertools import filterfalse
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
from gitubuntu.cache import CACHE_PATH
from gitubuntu.dsc import GitUbuntuDsc, orig_re
from gitubuntu.git_repository import Changelog
from gitubuntu.run import run, runq
from gitubuntu.source_information import (
    GitUbuntuSourceInformation,
    NoPublicationHistoryException,
)
from gitubuntu.versioning import version_compare
try:
    pkg = 'python3-debian'
    from debian.debfile import PART_EXTS
    pkg = 'python3-distro-info'
    from distro_info import DebianDistroInfo, UbuntuDistroInfo
    pkg = 'python3-pytest'
    import pytest
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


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
#   - None if nothing has been done, and the parent directory does
#     not contain suitable orig tarballs
#   - True if the parent directory contains suitable tarballs, strictly
#     based upon the mechanism in question

def fetch_orig_noop(changelog, source):
    """Just return True

    Used for a "nothing: just try to build it" fetch mechanism that complies
    with the generic fetch mechanism protocol. This is useful if the package
    can have no orig tarball because it is a native package, for example.
    """
    return True


def fetch_orig_from_parent_dir(changelog, source):
    """Look for orig tarballs in the parent directory

    @changelog: gitubuntu.git_repository.Changelog object representing required version
    @source: ignored; only to match generic fetch mechanism protocol

    Returns True if orig tarballs are found using a regex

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
    if any(f in os.listdir(os.path.pardir) for f in possible_filenames):
        return True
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
            old_path = _symlink_into_parent_dir(path)
            if old_path is not None:
                unwind_unlink_paths.append(old_path)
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

    Returns True if orig tarballs are found and the dsc verifies.
    Returns None if no matching upstream version was found in the cache.

    Raises XXX if a dsc found but failed to verify.
    """
    assert changelog.upstream_version and changelog.srcpkg
    cached_dsc_path = os.path.join(
        dl_cache or os.path.join(os.getcwd(), '.git', CACHE_PATH),
        source,
        changelog.srcpkg,
        changelog.upstream_version,
        'DSC',
    )
    try:
        dsc = GitUbuntuDsc(cached_dsc_path)
    except FileNotFoundError:
        return None
    if dsc.verify() is None:
        logging.warn(
            "Cache dir found, but verification of orig tarball %s failed.",
            orig,
        )
        return None  # XXX decide - see docstring
    _symlink_paths_into_parent_dir(dsc.all_tarball_paths)

    return True


def fetch_orig_from_launchpad(changelog, source, pullfile, retries,
    retry_backoffs, dl_cache=None,
):
    """Fetch orig tarballs from Launchpad

    @changelog: gitubuntu.git_repository.Changelog object representing required version
    @source: 'debian' or 'ubuntu': which Launchpad distribution to search

    Returns True if matching orig tarballs found and extracted to parent
    directory.

    Returns None if matching orig tarballs were not found in the specified
    distribution in Launchpad.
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
            pkgname,
            dist_name,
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

            return True

    # Fell out of the for loop: didn't find anything.
    return None


class NoUpstreamFoundException(Exception):
    pass

class GitUbuntuBuild:
    def parse_args(self, subparsers=None, base_subparsers=None):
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
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('--dl-cache', type=str,
            help='Cache directory for downloads.',
            default=os.path.join(os.getcwd(), '.git', CACHE_PATH),
        )
        parser.add_argument(
            '--for-merge',
            action='store_true',
            help="Build an Ubuntu merge. Implies searching Debian for "
                "published versions first.",
        )
        parser.add_argument('rem_args', help=argparse.SUPPRESS,
                            nargs=argparse.REMAINDER)
        if not subparsers:
            return parser.parse_args()
        return 'build - %s' % kwargs['description']

    def check_repository(self):
        try:
            cp = run(['git', 'status', '--porcelain'])
        except CalledProcessError:
            logging.error('Is the current directory a git repository?')
            sys.exit(1)

        if len(cp.stdout) > 0:
            logging.warning(
                "Working tree is not clean. `git status` output follows."
            )
            run(['git', 'status'], stdout=None)

        if not os.path.isfile('debian/changelog'):
            logging.error(
                "No debian/changelog found, is this a source "
                "package repository? See `git ubuntu clone`."
            )
            sys.exit(1)

    @classmethod
    def derive_orig_search_list_from_args(cls, args):
        source = 'debian' if args.for_merge else 'ubuntu'
        orig_search_list = [
            OrigSearchListEntry(
                mechanism=fetch_orig_from_parent_dir,
                source=None,
                must_build=True,
            ),
            OrigSearchListEntry(
                mechanism=fetch_orig_from_cache,
                source=source,
                must_build=True,
            ),
            OrigSearchListEntry(
                mechanism=functools.partial(fetch_orig_from_launchpad,
                    pullfile=args.pullfile,
                    retries=args.retries,
                    retry_backoffs=args.retry_backoffs,
                    dl_cache=args.dl_cache,
                ),
                source=source,
                must_build=True,
            ),
            OrigSearchListEntry(
                mechanism=fetch_orig_noop,
                source=[],
                must_build=True,
            ),
        ]

        return orig_search_list


    def main(self, args):
        rem_args = args.rem_args
        if len(rem_args) > 0:
            rem_args = rem_args[1:]

        dl_cache = args.dl_cache
        if dl_cache is None:
            dl_cache = self.CACHE_DIR

        self.check_repository()

        changelog = Changelog.from_path('debian/changelog')

        srcpkg_name = changelog.get_package()

        if '-' not in changelog.full_version:
            logging.debug('%s appears to be a native package, '
                         'not caching.' % srcpkg_name
                        )
            run(['dpkg-buildpackage'] + rem_args)
            sys.exit(0)

        last_upstream_version = changelog.upstream_version

        srcpkg_cache_dir = os.path.join(dl_cache,
                                        srcpkg_name,
                                        last_upstream_version
                                       )
        if not os.path.isdir(srcpkg_cache_dir):
            os.makedirs(srcpkg_cache_dir, exist_ok=True)

        cached_dsc_path = os.path.join(srcpkg_cache_dir, 'DSC')

        upstream_version_found = False
        cache_is_valid = False

        logging.debug('Checking for a DSC file at %s' % cached_dsc_path)
        if os.path.isfile(cached_dsc_path):
            logging.debug('Found a DSC file at %s' % cached_dsc_path)
            # used later for symlinking as well
            cache_is_valid = True
            dsc = GitUbuntuDsc(cached_dsc_path)
            if dsc.verify() is None:
                cache_is_valid = False
                logging.warn('Cache dir found, but verification '
                             'of orig tarball %s failed.' % orig)
            upstream_version_found = cache_is_valid

        if not cache_is_valid:
            debian_source_information = GitUbuntuSourceInformation('debian',
                srcpkg_name, os.path.abspath(args.pullfile),
                args.retries, args.retry_backoffs)
            ubuntu_source_information = GitUbuntuSourceInformation('ubuntu',
                srcpkg_name, os.path.abspath(args.pullfile),
                args.retries, args.retry_backoffs)

            if args.for_merge:
                dist_sinfos = (
                    ("debian", debian_source_information),
                    ("ubuntu", ubuntu_source_information)
                              )
            else:
                dist_sinfos = (
                    ("ubuntu", ubuntu_source_information),
                    ("debian", debian_source_information)
                              )
            for distname, dist_sinfo in dist_sinfos:
                if upstream_version_found:
                    break
                try:
                    for spi in dist_sinfo.launchpad_versions_published(
                        workdir=dl_cache, sorted_by_version=True
                    ):
                        logging.debug('Checking if upstream version of '
                                      'publish %s matches %s' %
                                      (spi.version, last_upstream_version)
                                     )
                        if version_compare(
                            spi.upstream_version,
                            last_upstream_version
                        ) < 0:
                            logging.info('New upstream version detected '
                                '(%s) which is after the last published '
                                'upstream version (%s). Falling through '
                                'to just calling dpkg-buildpackage.',
                                last_upstream_version, spi.upstream_version)
                            upstream_version_found = True
                            break
                        if version_compare(
                            spi.upstream_version,
                            last_upstream_version
                        ) == 0:
                            logging.debug('Upstream version of publish %s '
                                          'matches' % spi.version
                                         )
                            upstream_version_found = True
                            spi.pull()
                            # used later for symlinking
                            dsc = spi.dsc
                            # populate cache
                            logging.debug('Caching dsc file')
                            shutil.copyfile(spi.dsc_pathname,
                                            os.path.join(srcpkg_cache_dir,
                                                         'DSC'
                                                        )
                                           )
                            for entry in spi.dsc['Files']:
                                if orig_re.match(entry['name']):
                                    logging.debug('Caching orig tarball %s' %
                                                  entry['name']
                                                 )
                                    shutil.copy(os.path.join(spi.workdir,
                                                             entry['name']
                                                            ),
                                                srcpkg_cache_dir
                                               )
                            break
                except NoPublicationHistoryException:
                    logging.warning("No publication history found for %s in %s. ",
                                    pkgname, distname)

        if not upstream_version_found:
            raise NoUpstreamFoundException("Unable to find any prior "
                                           "publish with a matching upstream "
                                           "version to %s" % changelog.full_version)

        # symlink orig tarballs
        try:
            for entry in dsc['Files']:
                if orig_re.match(entry['name']):
                    logging.debug('Symlinking %s' % entry['name'])
                    try:
                        os.unlink(os.path.join('..', entry['name']))
                    except FileNotFoundError:
                        pass
                    os.symlink(os.path.join(srcpkg_cache_dir, entry['name']),
                        os.path.join('..', entry['name']))
        except UnboundLocalError:
            pass

        try:
            run(['dpkg-buildpackage'] + rem_args)
        except CalledProcessError as e:
            logging.error('Failed to build package.')

def derive_source_from_changelog(changelog):
    series = changelog.distribution
    if DebianDistroInfo().valid(codename=series):
        return 'debian'
    if UbuntuDistroInfo().valid(codename=series):
        return 'ubuntu'
    raise ValueError("Unable to determine distribution from %s" % series)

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


def fetch_orig(orig_search_list, changelog, rem_args=[]):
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
        if not entry.mechanism(changelog, entry.source):
            logging.debug('%s(source=%s) failed',
                mechanism_name,
                entry.source,
            )
            continue  # search returned negative; try next search entry
        try:
            # Attempt build
            run(['dpkg-buildpackage'] + rem_args)
        except CalledProcessError:
            if must_build:
                # Build failed and the search list declares this fatal
                logging.error("Failed to build")
                raise RuntimeError("Unable to build using %s(source=%s)" % (
                    entry.mechanism.__name__,
                    entry.source,
                ))
            else:
                # Build failed, but the search list entry declares that
                # this should not be fatal and so we try the next search
                # entry
                logging.debug(
                    "Ignoring failure to build using %s(source=%s)",
                    mechanism_name,
                    entry.source,
                )
                continue
        else:
            logging.info('Successfully built using %s(source=%s)',
                mechanism_name,
                entry.source,
            )
            break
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
