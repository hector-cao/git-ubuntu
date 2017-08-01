import argparse
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
)
from gitubuntu.run import decode_binary, run

try:
    pkg = 'python3-pygit2'
    import pygit2
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

class GitUbuntuClone:
    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(
            description='Clone a source package git repository to a directory',
            formatter_class=argparse.RawTextHelpFormatter,
            epilog='''
Example:
   * clone to open-iscsi/
     %(prog)s open-iscsi
   * clone to ubuntu.git
     %(prog)s open-iscsi ubuntu.git
   * use https rather than git protocol for read-only remotes:
     %(prog)s --https open-iscsi
'''
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('clone', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('package', type=str,
            help='Name of source package to clone'
        )
        parser.add_argument('directory', type=str,
            help='Local directory to clone to. If not specified, a '
                 ' directory with the same name as PACKAGE will be '
                 'used',
            default=None,
            nargs='?'
        )
        parser.add_argument('-l', '--lp-user', type=str, help=argparse.SUPPRESS)
        if not subparsers:
            return parser.parse_args()
        return 'clone - %s' % kwargs['description']

    @staticmethod
    def copy_hooks(src, dst):
        try:
            os.mkdir(dst)
        except FileExistsError:
            pass

        for hook in os.listdir(src):
            shutil.copy2(
                os.path.join(src, hook),
                dst,
            )

    def main(self, args):
        try:
            lp_user = args.lp_user
        except AttributeError:
            lp_user = None
        directory = (
            os.path.abspath(args.directory)
            if args.directory
            else os.path.join(os.path.abspath(os.getcwd()), args.package)
        )

        if os.path.isdir(directory):
            logging.error('directory %s exists' % directory)
            sys.exit(1)

        local_repo = GitUbuntuRepository(
            local_dir=directory,
            lp_user=lp_user,
            fetch_proto=args.proto,
        )

        self.copy_hooks(
            os.path.join(os.path.dirname(__file__), os.path.pardir, 'hooks'),
            os.path.join(directory, '.git', 'hooks')
        )

        try:
            local_repo.add_base_remotes(args.package)
            local_repo.fetch_base_remotes(verbose=True)
        except GitUbuntuRepositoryFetchError:
            logging.error("Unable to find an imported repository for %s. "
                "Please request an import by e-mailing "
                "usd-import-team@lists.launchpad.net.",
                args.package
            )
            shutil.rmtree(local_repo.local_dir)
            raise

        try:
            local_repo.add_lpuser_remote(pkgname=args.package)
            local_repo.fetch_lpuser_remote(verbose=True)

            logging.debug("added remote '%s' -> %s", local_repo.lp_user,
                local_repo.raw_repo.remotes[local_repo.lp_user].url
            )
        except GitUbuntuRepositoryFetchError:
            pass

        try:
            local_repo.create_tracking_branch(
                'ubuntu/devel',
                'pkg/ubuntu/devel'
            )
            local_repo.checkout_commitish('ubuntu/devel')
        except:
            logging.error('Unable to checkout ubuntu/devel, does '
                'pkg/ubuntu/devel branch exist?'
            )

        if os.path.isfile(os.path.join(directory, '.gitignore')):
            logging.warning('A .gitignore file exists in the source '
                'package. This will affect the behavior of git. Consider '
                'backing up the gitignore while working on this package '
                'to ensure all changes are tracked or passing appropriate '
                'flags to git commands (e.g., git status --ignored).'
            )

# vi: ts=4 expandtab
