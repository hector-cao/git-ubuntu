import argparse
import atexit
import getpass
import logging
import os
import re
import sys
from gitubuntu.cache import CACHE_PATH
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
)
from gitubuntu.importer import GitUbuntuImport
from gitubuntu.source_information import GitUbuntuSourceInformation, NoPublicationHistoryException, SourceExtractionException, launchpad_login_auth
from gitubuntu.version import VERSION
try:
    pkg = 'python3-pygit2'
    import pygit2
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import DownloadError
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


class GitUbuntuImportPPA(GitUbuntuImport):
    def __init__(self):
        self.parent_overrides = None

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Update a launchpad git tree based upon '
                                  'the state of a PPA archive',
                      epilog='PPA must be specified as ppa:<name>',
                      formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('import-ppa', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('ppa', type=str,
                            help='Name of PPA to update in the git tree')
        parser.add_argument('package', type=str,
                            help='Which package to update in the git tree')
        parser.add_argument('-o', '--lp-owner', type=str,
                            help='Which launchpad user\'s tree to update',
                            default='usd-import-team')
        parser.add_argument('-l', '--lp-user', type=str,
                            help='Specify the Launchpad user to use',
                            default=getpass.getuser())
        parser.add_argument('--dl-cache', type=str,
                            help=('Cache directory for downloads. Default is to '
                                  'put downloads in <directory>/.git/%s' %
                                  CACHE_PATH
                                 ),
                            default=argparse.SUPPRESS)
        parser.add_argument('--no-fetch', action='store_true',
                            help='Do not fetch from the remote (DANGEROUS: '
                                 'only useful for debugging); implies '
                                 '--no-push')
        parser.add_argument('--no-push', action='store_true',
                            help='Do not push to the remote (WARNING: '
                                 'PPA imports are a work-in-progress and '
                                 'pushing is currently disabled)',
                            default=True)
        parser.add_argument('--no-clean', action='store_true',
                            help='Do not clean the temporary directory')
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location rather '
                                 'than a temporary directory (implies --no-clean). '
                                 'Will create the local repository if needed.',
                            default=argparse.SUPPRESS
                           )
        if not subparsers:
            return parser.parse_args()
        return 'import-ppa - %s' % kwargs['description']

    def main(self, args):
        if re.match(r'ppa:\w+', args.ppa) is None:
            logging.error('Specified PPA (%s) is not in the format '
                          'ppa:<name>', args.ppa)
            sys.exit(1)
        ppa = args.ppa
        self.pkgname = args.package
        owner = args.lp_owner
        user = args.lp_user
        no_clean = args.no_clean
        try:
            directory = args.directory
            no_clean = True
        except AttributeError:
            directory = None
        no_push = True
        try:
            dl_cache = args.dl_cache
        except AttributeError:
            dl_cache = None

        # what other transformations?
        self.namespace = ppa.replace(':', '_')

        logging.info('Ubuntu Server Team importer v%s' % VERSION)

        self.local_repo = GitUbuntuRepository(directory, user, args.proto)
        if not directory:
            logging.info('Using git repository at %s', self.local_repo.local_dir)
        self.local_repo.ensure_importer_branches_exist(self.namespace)

        atexit.register(self.cleanup, no_clean, self.local_repo.local_dir)

        self.local_repo.add_remote(self.pkgname, owner, self.namespace)
        if not args.no_fetch:
            try:
                self.local_repo.fetch_remote(self.namespace)
            except GitUbuntuRepositoryFetchError:
                pass

        source_information = GitUbuntuSourceInformation(ppa, self.pkgname,
            os.path.abspath(args.pullfile),
            args.retries, args.retry_backoffs)

        ubuntu_head_versions = self.local_repo.get_heads_and_versions(
            'ubuntu', self.namespace
        )
        for head_name in sorted(ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition('%s/', self.namespace)
            logging.debug('Last imported %s version is %s',
                pretty_head_name,
                ubuntu_head_versions[head_name]['version']
            )

        applied_ubuntu_head_versions = self.local_repo.get_heads_and_versions(
            'applied/ubuntu', self.namespace
        )
        for head_name in sorted(applied_ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition('%s/', self.namespace)
            logging.debug('Last applied %s version is %s',
                pretty_head_name,
                applied_ubuntu_head_versions[head_name]['version']
            )

        oldcwd = os.getcwd()
        os.chdir(self.local_repo.local_dir)

        if dl_cache is None:
            workdir = os.path.join(self.local_repo.git_dir, CACHE_PATH)
        else:
            workdir = dl_cache

        os.makedirs(workdir, exist_ok=True)

        self.parse_parentfile(pkgname, args.parentfile)

        history_found = False
        try:
            for srcpkg_information in \
                source_information.launchpad_versions_published_after(ubuntu_head_versions,
                                                                      self.namespace,
                                                                      workdir=workdir):
                try:
                    self.import_unapplied_spi(srcpkg_information)
                except DownloadError:
                    # it is non-fatal for a PPA to not have files for older
                    # publishes
                    pass
            history_found = True
        except NoPublicationHistoryException:
            logging.warning("No publication history found for %s in %s. ",
                            self.pkgname, ppa)

        if not history_found:
            logging.error("No publication history for '%s' in %s. "
                          "Wrong source package name?", self.pkgname, ppa)
            sys.exit(1)

        try:
            for srcpkg_information in \
                    source_information.launchpad_versions_published_after(applied_ubuntu_head_versions,
                                                                          '%s/applied' % self.namespace,
                                                                          workdir=workdir):
                try:
                    self.import_applied_spi(srcpkg_information)
                except DownloadError:
                    # it is non-fatal for a PPA to not have files for older
                    # publishes
                    pass
        except NoPublicationHistoryException:
            logging.warning("No publication history found for %s in %s. ",
                            self.pkgname, ppa)
        except:
            logging.error("Unable to import patches-applied to %s", ppa)

        os.chdir(oldcwd)

        self.local_repo.garbage_collect()

        if no_push:
            logging.info('Not pushing to remote as specified')
        else:
            # what are appropriate refspects to push and where?
            pass
