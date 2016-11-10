import argparse
import logging
import os
import pygit2
import re
from subprocess import CalledProcessError
import sys
from usd.git_repository import USDGitRepository
from usd.run import decode_binary

class USDClone:
    def __init__(self):
        self.lpusi = 'usd-import-team'
        self.lpusd = 'ubuntu-server-dev'
        self.LP_USER_NONE = 'NONE'

    def parse_args(self, subparsers=None):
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
        parser.add_argument('-v', '--verbose', action='store_true',
                            help='Increase verbosity'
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

    def find_lp_user(self, user_in):
        # find a launchpad user.
        # return 1 on error, 2 on "just didn't find anything"
        if user_in is not None:
            return user_in
        try:
            # ideally could use self.local_repo.config.get_multivar
            # but it does not support getting by regex
            cp = self.local_repo.git_run(['config', '--get-regexp',
                                          'url.git.*.insteadof'
                                         ]
                                        )
            instead_of_re = r'^(url.git\+ssh://(.*)@git.launchpad.*).insteadof.*'
            for instead_of in decode_binary(cp.stdout).strip():
                m = re.match(instead_of_re, instead_of)
                if m is not None:
                    logging.debug('found user %s in %s' % (m.group(1),
                                                           m.group(0)
                                                          )
                                 )
                    return m.group(1)
                    break
        except CalledProcessError:
            # if no insteadof found
            logging.debug("Unable to find a launchpad user in git config.")
            return None

    def prompt_for_lpuser(self):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            logging.error('Input not a terminal, assuming user=%s' %
                          self.LP_USER_NONE
                         )
            return self.LP_USER_NONE
        user = input('What is your launchpad username? [Enter to skip] ')
        if len(user) == 0:
            logging.error("pass --no-launchpad-user to avoid this prompt.")
            _RET="$none"
            return self.LP_USER_NONE
        url = 'git+ssh://%s@git.launchpad.net/' % user
        args = ['config', '--global', 'url.%s.insteadof' % url, 'lp:']
        logging.error('I can store this answer for next time by adding '
                      'a git config alias of "lp:" to "%s"\n'
                      'Command to do that is:\n%s' %
                      (url, ' '.join(args))
                     ) 
        add = input('Shall I do that now? [Y/n] ')
        if len(add) == 0:
            add = 'y'
        if add == 'y' or add == 'Y' or add == 'yes' or add == 'Yes':
            add = 'y'
        if add == 'n' or add == 'N' or add == 'no' or add == 'No':
            add = 'n'
        if add != 'y' and add != 'n':
            logging.error('Assuming "%s" meant no.' % add)
            add='n'
        if add == 'y':
            try:
                self.local_repo.git_run(args)
            except CalledProcessError:
                logging.error('failed to configure git with %s' %
                              ' '.join(args)
                             )
                sys.exit(1)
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
        if proto == 'git+ssh':
            if self.lp_user is None or self.lp_user == self.LP_USER_NONE:
                logging.error("git+ssh requires lpuser")
                return None
            return '%s://%s@%s' % (proto, self.lp_user, base)
        else:
            return '%s://%s' % (proto, base)

    def main(self):
        args = self.parse_args()

        self.package = args.package
        self.proto = args.proto
        if args.no_launchpad_user:
            self.lp_user = self.LP_USER_NONE
        else:
            self.lp_user = args.launchpad_user
        self.directory = (
            os.path.abspath(args.directory) if args.directory else
            os.path.join(os.path.abspath(os.getcwd()),
                                         self.package
                        )
                         )
        if args.verbose:
            logging.basicConfig(level=logging.DEBUG,
                                format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        else:
            logging.basicConfig(format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        if os.path.isdir(self.directory):
            logging.error('directory %s exists' % self.directory)
            sys.exit(1)

        self.local_repo = USDGitRepository(self.directory)

        self.lp_user = self.find_lp_user(self.lp_user)
        if self.lp_user is None:
            self.lp_user = self.prompt_for_lpuser()

        usd_proto = 'git+ssh'
        if self.lp_user == self.LP_USER_NONE:
            usd_proto = self.proto

        remotes = [
            (self.proto, self.lpusi, 'importer'),
            (usd_proto, self.lpusd, 'lpusd')
                  ]
        if self.lp_user != self.LP_USER_NONE:
            remotes += [('git+ssh', self.lp_user, self.lp_user)]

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
            self.local_repo.checkout('ubuntu/devel')
        except:
            logging.error('Unable to checkout ubuntu/devel, does '
                          'importer/ubuntu/devel exist?'
                         )

# vi: ts=4 expandtab
