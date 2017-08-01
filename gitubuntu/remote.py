import argparse
import logging
import os
import pygit2
import re
from subprocess import CalledProcessError
import sys
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
    GitUbuntuChangelogError,
)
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

        if not self.no_fetch:
            try:
                self.local_repo.fetch_remote(self.remote_name, verbose=True)
            except GitUbuntuRepositoryFetchError:
                pass

        logging.debug("added remote '%s' -> %s", self.remote_name,
                      self.local_repo.raw_repo.remotes[self.remote_name].url)

    def main(self, args):
        self.user = args.user
        self.url = args.url
        self.lp_user = args.lp_user
        if args.directory is not None:
            directory = os.path.abspath(args.directory)
        else:
            directory = os.getcwd()
        if args.remote_name is not None:
            self.remote_name = args.remote_name
        else:
            self.remote_name = self.user
        self.no_fetch = args.no_fetch

        self.local_repo = GitUbuntuRepository(
            local_dir=directory,
            lp_user=self.lp_user,
            fetch_proto=args.proto
        )

        try:
            repo_pkg = self.local_repo.get_changelog_srcpkg_from_treeish('HEAD')
        except GitUbuntuChangelogError:
            repo_pkg = None

        if args.package is not None:
            self.package = args.package
            if repo_pkg is not None and repo_pkg != self.package:
                logging.warning('Specified sourcepackage (%s) does not '
                                'match debian/changelog (%s).',
                                self.package, repo_pkg)
        else:
            if repo_pkg:
                self.package = repo_pkg
            else:
                logging.error('Unable to determine source package name. '
                              'Does debian/changelog exist in the '
                              'current branch?')
                sys.exit(1)

        if args.subsubcommand == 'add':
            self.do_add()

# vi: ts=4 expandtab
