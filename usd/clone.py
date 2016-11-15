import argparse
import logging
import os
import pygit2
import re
from subprocess import CalledProcessError
import sys
from usd.git_repository import USDGitRepository
from usd.run import decode_binary, run

LP_USER_NONE = 'NONE'

class USDClone:
    def __init__(self):
        self.lpusi = 'usd-import-team'
        self.lpusd = 'ubuntu-server-dev'

    def parse_args(self, subparsers=None, base_subparser=None):
        kwargs = dict(
            description='Clone package to a directory',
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
        if base_subparser:
            kwargs['parents'] = [base_subparser]
        if subparsers:
            parser = subparsers.add_parser('clone', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('package', type=str,
                            help='Name of source package to clone'
                           )
        parser.add_argument('directory', type=str,
                            help='Local directory to clone to. If not '
                                 'specified, a directory with the same '
                                 'name as PACKAGE will be used',
                            default=None,
                            nargs='?'
                           )
        known_protos = ['git', 'http', 'https']
        parser.add_argument('--proto',
                            metavar='[%s]' % '|'.join(known_protos),
                            choices=known_protos,
                            help='Specify protocol to use. Default: %(default)s',
                            default='git'
                           )
        parser.add_argument('--no-launchpad-user', action='store_true',
                            help='Do not prompt for launchpad user'
                           )
        parser.add_argument('-l', '--launchpad-user', type=str,
                            help='Specify launchpad user'
                           )
        if not subparsers:
            return parser.parse_args()
        return 'clone - %s' % kwargs['description']

    @staticmethod
    def find_lp_user(user_in=None):
        # find a launchpad user.
        # return 1 on error, 2 on "just didn't find anything"
        if user_in is not None:
            return user_in
        rmatch = re.compile(
            r'^(url.*(git\+|)ssh://(.*)@git.launchpad.*).insteadof.*')
        gitcmd = ['git', 'config', '--get-regexp', 'url.*ssh://.*.insteadof']
        try:
            # ideally could use self.local_repo.config.get_multivar
            # but it does not support getting by regex
            cp = run(gitcmd)
            for line in decode_binary(cp.stdout).splitlines():
                m = rmatch.match(line)
                if m is not None:
                    logging.debug("found user '%s' in '%s'",
                                  m.group(3), m.group(1))
                    return m.group(3)
        except CalledProcessError:
            # if no insteadof found
            logging.debug("Unable to find a launchpad user in git config.")
            return None

    @staticmethod
    def prompt_for_lpuser(default=LP_USER_NONE):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            logging.error('Input not a terminal, assuming user=%s', default)
            return default
        user = input('What is your launchpad username? [Enter to skip] ')
        if len(user) == 0:
            logging.error("pass --no-launchpad-user to avoid this prompt.")
            return default
        url = 'ssh://%s@git.launchpad.net/' % user
        args = ['git', 'config', '--global', 'url.%s.insteadof' % url, 'lp:']
        logging.error('I can store this answer for next time by adding '
                      'a git config alias of "lp:" to "%s"\n'
                      'Command to do that is:\n  %s',
                      url, ' '.join(args))
        add = input('Shall I do that now? [Y/n] ').lower()
        if add in ("", "y", "yes"):
            try:
                run(args)
            except CalledProcessError:
                logging.error('failed to configure git with %s',
                              ' '.join(args))
                sys.exit(1)
        elif add not in ("n", "no"):
            logging.error('Assuming "%s" meant no.', add)
        return user

    def render_url(self, proto, user):
        base = 'git.launchpad.net/~%s/ubuntu/+source/%s' % (user,
                                                            self.package
                                                           )
        if self.package.endswith('/'):
            self.package = self.package[:-1]
        if user is None:
            logging.error('empty user')
            return None
        if self.package is None:
            logging.error('empty package')
            return None
        if proto == 'ssh':
            if self.lp_user is None or self.lp_user == LP_USER_NONE:
                logging.error("ssh requires lpuser")
                return None
            return '%s://%s@%s' % (proto, self.lp_user, base)
        else:
            return '%s://%s' % (proto, base)

    def main(self, args):
        self.package = args.package
        self.proto = args.proto
        if args.no_launchpad_user:
            self.lp_user = LP_USER_NONE
        else:
            self.lp_user = args.launchpad_user
        self.directory = (
            os.path.abspath(args.directory) if args.directory else
            os.path.join(os.path.abspath(os.getcwd()),
                                         self.package
                        )
                         )
        if os.path.isdir(self.directory):
            logging.error('directory %s exists' % self.directory)
            sys.exit(1)

        self.local_repo = USDGitRepository(self.directory)

        self.lp_user = self.find_lp_user(self.lp_user)
        if self.lp_user is None:
            self.lp_user = self.prompt_for_lpuser()

        usd_proto = 'ssh'
        if self.lp_user == LP_USER_NONE:
            usd_proto = self.proto

        remotes = [
            (self.proto, self.lpusi, 'importer'),
            (usd_proto, self.lpusd, 'lpusd')
                  ]
        if self.lp_user != LP_USER_NONE:
            remotes += [('ssh', self.lp_user, self.lp_user)]

        for proto, user, namespace in remotes:
            url = self.render_url(proto, user)
            if not url:
                logging.error('Failed to render url for %s %s %s %s' %
                              (proto, self.package, user, self.lp_user)
                             )
                sys.exit(1)

            self.local_repo.add_and_fetch_remote(url, namespace)
            logging.debug("added remote %s -> %s" % (namespace, url))

        try:
            self.local_repo.create_tracking_branch('ubuntu/devel',
                                                   'importer/ubuntu/devel'
                                                  )
            self.local_repo.checkout_commitish('ubuntu/devel')
        except:
            logging.error('Unable to checkout ubuntu/devel, does '
                          'importer/ubuntu/devel exist?'
                         )

        if os.path.isfile(os.path.join(self.directory,
                                       '.gitignore'
                                      )
                         ):
            logging.warning('A .gitignore file exists in the source '
                            'package. This will affect the behavior of '
                            'git. Consider backing up the gitignore '
                            'while working on this package to ensure '
                            'all changes are tracked or passing '
                            'appropriate flags to git commands (e.g., '
                            'git status --ignored).'
                           )

# vi: ts=4 expandtab
