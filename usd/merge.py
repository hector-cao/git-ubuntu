import argparse
import logging
import os
from pygit2 import Commit
import shutil
import sys
import textwrap
from usd.git_repository import USDGitRepository, git_dep14_tag
from usd.run import decode_binary, run

class TagException(Exception):
    pass

class ReconstructException(Exception):
    pass

class USDMerge:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Given a usd-import\'d tree, assist with an Ubuntu merge',
                      formatter_class=argparse.RawTextHelpFormatter,
                      epilog='Creates old/ubuntu, old/debian and new/debian '
                             'tags for the specified Ubuntu merge.\n'
                             'Breaks the specified Ubuntu merge '
                             'into a sequence of non-git-merge-commits '
                             'suitable for rebasing.\n'
                             'Working tree must be clean.'
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('merge', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)

        width, _ = shutil.get_terminal_size()
        subhelp_width = width - 30
        subhelp_text = '\n'.join(textwrap.wrap(
            'A reference to a commit whose corresponding ' +
            'version is to be merged.',
            subhelp_width
                                              )
                                )
        parser.add_argument('commitish',
                            type=str,
                            help=subhelp_text
                           )
        subhelp_text = '\n'.join(textwrap.wrap(
            'A reference to a commit whose corresponding ' +
            'version to prepare to merge with. If not ' +
            'specified, debian/sid is used. ' +
            'If <onto> does not already exist as a ' +
            'local branch, it will be created and track ' +
            'lpusip/<onto>.',
            subhelp_width
                                              )
                                )
        parser.add_argument('onto',
                            help=subhelp_text,
                            type=str,
                            default='debian/sid',
                            nargs='?'
                           )
        parser.add_argument('--bug',
                            help='Launchpad bug to close with this merge.',
                            type=str)
        parser.add_argument('--release',
                            help='Ubuntu release to target with merge. If not '
                            'specified, the current development release from '
                            'Launchpad is used.')
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location.',
                            default=os.path.abspath(os.getcwd())
                           )
        parser.add_argument('-f', '--force',
                            help='Overwrite existing tags and branches, where '
                                 'applicable.',
                            action='store_true'
                           )
        parser.add_argument('--tag-only',
                            help='When rebasing a previous merge, only '
                                 'tag old/ubuntu, old/debian and new/debian.',
                            action='store_true'
                           )
        if not subparsers:
            return parser.parse_args()
        return 'merge - %s' % kwargs['description']

    def do_tag(self):
        errors = False
        prefix = ''
        if self.bug:
            prefix = 'lp%s/' % self.bug
        try:
            self.local_repo.tag('%sold/ubuntu' % prefix, self.commitish,
                                self.force)
        except:
            errors = True
        try:
            self.local_repo.tag('%sold/debian' % prefix, self.merge_base_id,
                                self.force)
        except:
            errors = True
        try:
            self.local_repo.tag('%snew/debian' % prefix, self.onto,
                                self.force)
        except:
            errors = True
        if errors:
            raise TagException('Failed to tag commits.')

    def do_reconstruct(self):
        versions=()
        self.local_repo.checkout_commitish(self.merge_base_id)
        cp = self.local_repo.git_run(['rev-list', '--ancestry-path',
                                      '--reverse',
                                     '%s..%s' % (self.merge_base_id, self.commitish)
                                     ]
                                    )
        for commit in cp.stdout.split(b'\n'):
            commit = decode_binary(commit).strip()
            # empty newline
            if len(commit) == 0:
                continue
            obj = self.local_repo.get_commitish(commit)
            args = ['cherry-pick',
                    '--allow-empty', '--keep-redundant-commits',
                   ]
            if len(obj.peel(Commit).parents) > 1:
                args += ['-m', '2']
            args += [str(obj.id)]
            self.local_repo.git_run(args)
        try:
            cp = self.local_repo.git_run(['diff', '--exit-code',
                                          self.commitish
                                         ]
                                        )
        except:
            logging.error('Resulting cleaned-up commit is not '
                          'source-identical to %s' % self.commitish
                         )
            logging.error(decode_binary(cp.stdout))
            raise ReconstructException('Failed to reconstruct commit.')

        old_head_version, _ = self.local_repo.get_changelog_versions_from_treeish(
                                  self.commitish
                                                                      )
        self.local_repo.tag('reconstruct/%s' % git_dep14_tag(old_head_version),
                            str(self.local_repo.get_commitish('HEAD').id),
                            self.force
                           )

    def main(self, args):
        self.local_repo = USDGitRepository(args.directory)

        self.commitish = args.commitish
        self.onto = args.onto
        self.force = args.force
        self.tag_only = args.tag_only
        self.pullfile = args.pullfile
        self.bug = args.bug
        self.release = args.release

        commitish_version, _ = self.local_repo.get_changelog_versions_from_treeish(self.commitish)
        onto_version, _ = self.local_repo.get_changelog_versions_from_treeish(self.onto)
        if self.local_repo.version_compare(commitish_version, onto_version) >= 0:
            if self.force:
                logging.info('%s version (%s) is after %s version (%s), '
                             'but --force passed.')
            else:
                logging.error('%s version (%s) is after %s version (%s). '
                              'Are you sure you want to merge? '
                              '(Pass -f to force the merge).')
                sys.exit(1)

        try:
            self.onto_obj = self.local_repo.get_commitish(self.onto)
        except:
            logging.info('%s is not a defined object in this '
                         'git repository.' %
                         self.onto
                        )
            logging.info('Creating a local branch named %s '
                         'tracking lpusip/%s.' %
                         (self.onto, self.onto)
                        )
            try:
                branch = self.local_repo.create_tracking_branch(
                            self.onto,
                            'lpusip/%s' % self.onto,
                            force=self.force
                                                               )
                branch.upstream = self.local_repo.lookup_branch('lpusip/%s' % self.onto)
            except:
                logging.error('Failed to create local branch (%s). '
                              'Does it already exist (pass -f)?' %
                              self.onto
                             )
                sys.exit(1)
            self.onto_obj = self.local_repo.get_commitish(self.onto)
 
        try:
            self.commitish_obj = self.local_repo.get_commitish(self.commitish)
        except:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.commitish
                         )
            sys.exit(1)

        if len(self.local_repo.status()) != 0:
            logging.error('Working tree must be clean to continue.')
            run(['git', 'status'], stdout=None)
            sys.exit(1)
 
        merge_base_id = self.local_repo.merge_base(self.onto_obj.id,
                                                   self.commitish_obj.id
                                                  )
        if merge_base_id is None:
            logging.error('Unable to find a common ancestor for '
                          '%s and %s.' % (self.onto, self.commitish)
                         )
            sys.exit(1)
        self.merge_base_id = str(merge_base_id)
        merge_base_version, _ = self.local_repo.get_changelog_versions_from_treeish(self.merge_base_id)
 
        try:
            self.do_tag()
            if not args.tag_only:
                self.do_reconstruct()
        except (TagException, ReconstructException):
            sys.exit(1)
