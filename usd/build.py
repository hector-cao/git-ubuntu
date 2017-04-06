# usd build usage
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
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
from usd.run import run, runq
from usd.source_information import USDSourceInformation, NoPublicationHistoryException
from usd.cache import CACHE_PATH
try:
    pkg = 'python3-debian'
    from debian.changelog import Changelog
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import Dsc
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


class NoUpstreamFoundException(Exception):
    pass

class USDBuild:
    def __init__(self):
        self.CACHE_DIR = os.path.join(os.getcwd(), '.git', CACHE_PATH)
        self.orig_re = re.compile(r'.*\.orig(-[^.]+)?\.tar\.[^.]+$')

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(
            description='Build a usd-cloned tree with dpkg-buildpackage',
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
                            help=('Cache directory for downloads.'),
                            default=self.CACHE_DIR
                           )
        parser.add_argument('--for-merge', action='store_true',
                            help=('Build an Ubuntu merge. Implies '
                                  'searching Debian for published '
                                  'versions first.'
                                 )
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
            logging.error('Working tree must be clean to continue.')
            run(['git', 'status'], stdout=None)
            sys.exit(1)

        if not os.path.isfile('debian/changelog'):
            logging.error('No debian/changelog found, is this a source '
                          'package repository? See `usd clone`.'
                         )
            sys.exit(1)

    def main(self, args):
        rem_args = args.rem_args
        if len(rem_args) > 0:
            rem_args = rem_args[1:]

        dl_cache = args.dl_cache
        if dl_cache is None:
            dl_cache = self.CACHE_DIR

        self.check_repository()

        changelog = Changelog(file=open('debian/changelog'))

        srcpkg_name = changelog.get_package()

        if '-' not in changelog.full_version:
            logging.info('%s appears to be a native package, '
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
            cache_is_valid = True
            logging.info('Found a DSC file at %s' % cached_dsc_path)
            # used later for symlinking as well
            dsc = Dsc(open(cached_dsc_path))
            # Adapted from ubuntutools.archive.SourcePackage.verify_orig
            for entry in dsc['Files']:
                if self.orig_re.match(entry['name']):
                    orig = os.path.join(srcpkg_cache_dir,
                                        entry['name']
                                       )
                    logging.debug('Verifying orig tarball %s' % orig)
                    if not dsc.verify_file(orig):
                        logging.warn('Cache dir found, but verification '
                                     'of orig tarball %s failed.' % orig
                                    )
                        cache_is_valid = False
                        break
            upstream_version_found = cache_is_valid

        if not cache_is_valid:
            debian_source_information = USDSourceInformation(
                'debian',
                srcpkg_name,
                os.path.abspath(args.pullfile),
                args.retries,
                args.retry_backoffs
                                                            )
            ubuntu_source_information = USDSourceInformation(
                'ubuntu',
                srcpkg_name,
                os.path.abspath(args.pullfile),
                args.retries,
                args.retry_backoffs
                                                            )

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
                    for spi in \
                            dist_sinfo.launchpad_versions_published(workdir=dl_cache):
                        logging.debug('Checking if upstream version of '
                                      'publish %s matches %s' %
                                      (spi.version, last_upstream_version)
                                     )
                        if spi.upstream_version == last_upstream_version:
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
                                if self.orig_re.match(entry['name']):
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
        for entry in dsc['Files']:
            if self.orig_re.match(entry['name']):
                logging.debug('Symlinking %s' % entry['name'])
                try:
                    os.unlink(os.path.join('..', entry['name']))
                except FileNotFoundError:
                    pass
                os.symlink(os.path.join(srcpkg_cache_dir,
                                        entry['name']
                                       ),
                           os.path.join('..', entry['name'])
                          )

        try:
            run(['dpkg-buildpackage'] + rem_args)
        except CalledProcessError as e:
            logging.error('Failed to build package.')
