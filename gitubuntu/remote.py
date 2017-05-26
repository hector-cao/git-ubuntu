import argparse
import logging
import os
import pygit2
import re
from subprocess import CalledProcessError
import sys
from gitubuntu.git_repository import GitUbuntuRepository
from gitubuntu.run import decode_binary, run


class GitUbuntuRemote:
    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(
            description='Add a launchpad user\'s repository as a remote',
            formatter_class=argparse.RawTextHelpFormatter)
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('remote', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('subsubcommand',
                            help='add - Add a launchpad user\'s repository as a remote',
                            metavar='add',
                            choices=['add'])
        parser.add_argument('user', type=str,
                            help='Launchpad user to add as a remote')
        parser.add_argument('url', type=str,
                            help='Specify URL to add as a remote. If '
                                 'not specified, a URL is derived from '
                                 'USER and the repository source package.',
                            default=None,
                            nargs='?')
        parser.add_argument('--directory', type=str,
                            help='Local git directory to modify. If not '
                                 'specified, the current directory is '
                                 'assumed')
        parser.add_argument('-l', '--lp-user', type=str,
                            help=argparse.SUPPRESS)
        parser.add_argument('-r', '--remote-name', type=str,
                            help='Specify remote name. If not '
                                 'specified the remote will be named '
                                 'after the user argument.')
        parser.add_argument('--no-fetch', action='store_true',
                            help='Do not fetch the remote after adding')
        parser.add_argument('--package', type=str,
                            help='Specify the source package rather than '
                                 'automatically determining it from '
                                 'debian/changelog')
        if not subparsers:
            return parser.parse_args()
        return 'remote - %s' % kwargs['description']

    def do_add(self):
        if self.url:
            self.local_repo.git_run(
                ['remote', 'add', self.remote_name, self.url]
            )
        else:
            self.local_repo.add_remote(
                self.package, repo_owner=self.user,
                remote_name=self.remote_name
            )

        if not args.no_fetch:
            self.local_repo.fetch_remote(self.remote_name, must_exist=False)

        logging.debug("added remote '%s' -> %s", self.remote_name,
                      self.local_repo.remotes[self.remote_name].url)

    def main(self, args):
        self.user = args.user
        self.url = args.url
        try:
            self.lp_user = args.lp_user
        except AttributeError:
            self.lp_user = None
        try:
            directory = os.path.abspath(args.directory)
        except AttributeError:
            directory = os.getcwd()
        try:
            self.remote_name = args.remote_name
        except AttributeError:
            self.remote_name = user

        self.local_repo = GitUbuntuRepository(
            local_dir=directory,
            lp_user=lp_user,
            fetch_proto=args.proto
        )

        try:
            repo_pkg = self.local_repo.get_changelog_srcpkg_from_treeish('HEAD')
        except:
            repo_pkg = None

        try:
            self.package = args.package
            if repo_pkg is not None and repo_pkg != self.package:
                logging.warning('Specified sourcepackage (%s) does not '
                                'match debian/changelog (%s).',
                                self.package, repo_pkg)
        except AttributeError:
            if repo_pkg:
                self.package = repo_pkg
            else:
                logging.error('Unable to determine source package name. '
                              'Does debian/changelog exist in the '
                              'current branch?')

        if args.subsubcommand == 'add':
            self.do_add()

# vi: ts=4 expandtab
