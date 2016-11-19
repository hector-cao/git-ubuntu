# Requirements from Barcelon sprint with Ubuntu Server Team:
# Run with "importer-command <package>"
# Needs access to:
# 	Launchpad git push to ~usd-import-team, unless --no-push is
# 	specified
#	Local git cache (maybe optional for a prototype).
# Must be idempotent.
# Must pick up any (zero or more) intermediate uploads since the previous
# import. Use Launchpad publishing history perhaps?
# Import new Debian versions automatically
#	Verification: second changelog entry must match version tag in debian
#	tracking branch.
# Import new Ubuntu versions automatically
#	Verification: second changelog entry must match version tag in current
#	Ubuntu tracking branch, OR match a newer parent version tag in debian
#	tracking branch.
#	Import will use the verified parent as the parent commit.
# If verification fails, then import anyway, but log and use an orphan commit.
#
# Results in a set of branches (git heads):
#    - One per distribution/series/pocket
#      + note in LP web UI that series is called target
#    - For a given import, the parent(s) of that commit are:
#       + the previous published version in distribution/series/pocket
#       + the last imported version from debian/changelog

import argparse
import atexit
import getpass
import logging
import os
import shutil
import sys
from usd.cache import CACHE_PATH
from usd.git_repository import USDGitRepository
from usd.source_information import USDSourceInformation, NoPublicationHistoryException
from usd.version import VERSION

class USDImport:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparser=None):
        kwargs = dict(description='Update a launchpad git tree based upon '
                                  'the state of the Ubuntu and Debian archives',
                      formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if base_subparser:
            kwargs['parents'] = [base_subparser]
        if subparsers:
            parser = subparsers.add_parser('import', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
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
        parser.add_argument('--no-push', action='store_true',
                            help='Do not push to the remote')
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
        return 'import - %s' % kwargs['description']

    def cleanup(self, no_clean, local_dir):
        """Recursively remove local_dir if no_clean is not True"""
        if not no_clean:
            shutil.rmtree(local_dir)
        else:
            print('Leaving %s as directed' % local_dir)

    def main(self, args):
        pkgname = args.package
        owner = args.lp_owner
        user = args.lp_user
        no_clean = args.no_clean
        try:
            directory = args.directory
            no_clean = True
        except AttributeError:
            directory = None
        no_push = args.no_push
        try:
            dl_cache = args.dl_cache
        except AttributeError:
            dl_cache = None

        print('Ubuntu Server Team importer v%s' % VERSION)

        local_repo = USDGitRepository(directory,
                                      args.proto,
                                      os.path.abspath(args.parentfile)
                                     )
        local_repo.ensure_importer_branches_exist()

        atexit.register(self.cleanup, no_clean, local_repo.local_dir)


        if owner != 'usd-import-team':
            local_repo.add_and_fetch_remote(pkgname, owner, owner, user)
        else:
            local_repo.add_and_fetch_lpusip(pkgname, user)

        debian_source_information = USDSourceInformation(
            'debian',
            pkgname,
            os.path.abspath(args.pullfile),
            args.retries,
            args.retry_backoffs
                                                        )
        ubuntu_source_information = USDSourceInformation(
            'ubuntu',
            pkgname,
            os.path.abspath(args.pullfile),
            args.retries,
            args.retry_backoffs
                                                        )

        debian_head_versions = local_repo.get_imported_heads_and_versions('debian')
        for head_name in sorted(debian_head_versions):
            _, _, pretty_head_name = head_name.partition('lpusip/')
            logging.info('Last imported %s version is %s',
                pretty_head_name,
                debian_head_versions[head_name]['version']
                )

        ubuntu_head_versions = local_repo.get_imported_heads_and_versions('ubuntu')
        for head_name in sorted(ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition('lpusip/')
            logging.info('Last imported %s version is %s',
                pretty_head_name,
                ubuntu_head_versions[head_name]['version']
                )

        oldcwd = os.getcwd()
        os.chdir(local_repo.local_dir)

        if dl_cache is None:
            workdir = os.path.join(local_repo.git_dir, CACHE_PATH)
        else:
            workdir = dl_cache

        os.makedirs(workdir, exist_ok=True)

        history_found = []
        for distname, versions, dist_sinfo in (
                ("debian", debian_head_versions, debian_source_information),
                ("ubuntu", ubuntu_head_versions, ubuntu_source_information)):
            try:
                for srcpkg_information in \
                        dist_sinfo.launchpad_versions_published_after(versions,
                                                                      workdir=workdir):
                    local_repo.import_spi(srcpkg_information)
                history_found.append(distname)
            except NoPublicationHistoryException:
                logging.warning("No publication history found for %s in %s. ",
                                pkgname, distname)

        if len(history_found) == 0:
            logging.error("No publication history for '%s' in debian or ubuntu."
                          "  Wrong source package name?", pkgname)
            sys.exit(1)

        devel_hash = None
        devel_name = None
        for rel in ubuntu_source_information.series_list:
            for suff in ("-proposed", ""):
                devel_name = "lpusip/ubuntu/%s%s" % (rel, suff)
                p = local_repo.get_head_by_name(devel_name)
                if p:
                    devel_hash = p.peel().id
                    break
            if devel_hash:
                break

        if devel_hash is None:
            logging.warn("Package '%s' does not appear to have been published "
                         "in Ubuntu.  No lpusip/ubuntu/devel branch created.",
                         pkgname)
        else:
            logging.debug("Setting lpusip/ubuntu/devel branch to '%s' (%s)",
                          devel_name, devel_hash)
            local_repo.update_head_to_commit("lpusip/ubuntu/devel", devel_hash)

        os.chdir(oldcwd)

        local_repo.garbage_collect()

        if no_push:
            print('Not pushing to remote as specified')
        else:
            if owner != 'usd-import-team':
                local_repo.push(owner)
            else:
                local_repo.push_lpusip()
