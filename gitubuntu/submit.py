import argparse
import logging
import os
from pygit2 import Commit
import shutil
from subprocess import CalledProcessError
import sys
import tempfile
import textwrap
from gitubuntu.git_repository import GitUbuntuRepository, git_dep14_tag
from gitubuntu.run import decode_binary, run
from gitubuntu.source_information import GitUbuntuSourceInformation, launchpad_login_auth

try:
    pkg = 'python3-lazr.restfulclient'
    from lazr.restfulclient.errors import BadRequest
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


class GitUbuntuSubmit:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Submit changes as a Launchpad Merge Proposal (EXPERIMENTAL)',
                      formatter_class=argparse.RawTextHelpFormatter,
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('submit', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)

        parser.add_argument('--release', type=str,
            help='Release to target with merge proposal. If not '
                 'specified, the release from debian/changelog is used. '
                 'To propose an Ubuntu merge to Debian experimental, for '
                 'example, this would be "experimental". To propose an Ubuntu '
                 'bugfix to Xenial, this would be "xenial".'
        )
        parser.add_argument('--for-merge', action='store_true',
            help='Specify the merge proposal is for an Ubuntu merge. This '
                 'will default to using debian/sid as the target. If another '
                 'Debian release should be used, specify it with --release.'
        )
        parser.add_argument('--reviewer', action='append',
            help='Specify reviewers for the proposed merge. This '
		 'will default to the canonical-server team. This option can be '
                 'specified multiple times.',
            default=['canonical-server']
        )
        parser.add_argument('-d', '--directory', type=str,
            help='Use git repository at specified location.',
            default=os.path.abspath(os.getcwd())
        )
        parser.add_argument('-f', '--force',
            help='Overwrite existing tags and branches, where applicable.',
            action='store_true'
        )
        parser.add_argument('--target-user', type=str,
            help='Target user\'s repository to merge into',
            default='usd-import-team'
        )
        parser.add_argument('--branch', type=str,
            help='The branch to merge. Defaults to branch pointed to by HEAD.'
        )
        parser.add_argument('--no-push', action='store_true',
                            help='Do not push the specified branch before '
                                 'submitting the merge proposal'
        )
        parser.add_argument('-l', '--lp-user', type=str, help=argparse.SUPPRESS)
        if not subparsers:
            return parser.parse_args()
        return 'submit - %s' % kwargs['description']

    def main(self, args):
        self.directory = args.directory
        self.force = args.force
        self.pullfile = args.pullfile
        self.release = args.release
        self.target_user = args.target_user
        try:
            self.user = args.lp_user
        except AttributeError:
            self.user = None
        self.for_merge = args.for_merge

        self.local_repo = GitUbuntuRepository(self.directory, self.user, args.proto)

        if args.branch:
            self.source_branch = 'refs/heads/%s' % args.branch
            if not self.local_repo.get_head_by_name(args.branch):
                logging.warning("Specified branch (%s) does not exist locally.",
                    args.branch
                )
        else:
            if self.local_repo.head_is_detached:
                logging.error("Please create a local branch before submitting.")
                sys.exit(1)
            self.source_branch = self.local_repo.head.name

        logging.debug("source branch: %s", self.source_branch)

        self.pkgname = self.local_repo.get_changelog_srcpkg_from_treeish('HEAD')

        logging.debug("source package: %s", self.pkgname)

        if not args.no_push:
            try:
                # the refspec is specific because we may not be on the source
                # branch
                self.local_repo.git_run(
                    ['push', self.local_repo.lp_user,
                     '%s:%s' % (self.source_branch, self.source_branch)]
                )
            except CalledProcessError:
                logging.error('Unable to push %s to remote %s',
                    self.source_branch, self.local_repo.lp_user
                )
                sys.exit(1)

        if self.for_merge:
            release = self.release if self.release else 'sid'
            target_head = 'debian/%s' % release
        else:
            release = self.release if self.release else self.local_repo.get_changelog_distribution_from_treeish('HEAD')
            target_head = 'ubuntu/%s-devel' % release

        logging.debug("target release: %s", target_head)

        lp = launchpad_login_auth()

        # get target git_ref object
        target_git_repo = lp.git_repositories.getByPath(
            path='~%s/ubuntu/+source/%s/+git/%s' %
                 (self.target_user, self.pkgname, self.pkgname)
        )
        target_git_ref = target_git_repo.getRefByPath(
            path='refs/heads/%s' % target_head
        )
        logging.debug("target git ref: %s", target_git_ref)

        logging.debug("Deduced user: %s", self.local_repo.lp_user)
        # get source git_ref object
        source_git_repo = lp.git_repositories.getByPath(
            path='~%s/ubuntu/+source/%s/+git/%s' %
                 (self.local_repo.lp_user, self.pkgname, self.pkgname)
        )
        source_git_ref = source_git_repo.getRefByPath(path=self.source_branch)
        if source_git_ref == None:
            logging.error("Unable to find branch %s in %s's repository. "
                          "Is a `git push` needed or does the branch "
                          "name need to be specified with --branch?",
                          self.source_branch, self.local_repo.lp_user
                         )
            sys.exit(1)
        logging.debug("Source git ref: %s", source_git_ref)

        # create MP
        try:
            mp = source_git_ref.createMergeProposal(merge_target=target_git_ref)
        except BadRequest as e:
            logging.error("Unable to create merge proposal: %s", e)
            sys.exit(1)
        # only take unique reviewers
        for potential_reviewer in set(args.reviewer):
            try:
                mp.nominateReviewer(reviewer=lp.people[potential_reviewer])
            except KeyError:
                logging.error('Unable to nominate reviewer %s: not found',
                    potential_reviewer
                )
            except:
                logging.error('Unable to nominate reviewer %s: unknown error',
                    potential_reviewer
                )
        print('Your merge proposal is now available at: %s' % mp.web_link)
        print('If it looks ok, please move it "Needs Review" state.')
