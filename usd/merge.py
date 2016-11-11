import argparse
import logging
import os
from pygit2 import Commit
import shutil
import sys
import textwrap
from usd.git_repository import USDGitRepository
from usd.run import decode_binary

class USDMerge:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None):
        known_subcommands = ['tag', 'reconstruct', 'commit']
        kwargs = dict(description='Given a usd-import\'d tree, assist with an Ubuntu merge',
                      formatter_class=argparse.RawTextHelpFormatter,
                      epilog='Working tree must be clean.'
                     )
        if subparsers:
            parser = subparsers.add_parser('merge', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)

        width, _ = shutil.get_terminal_size()
        subhelp_width = width - 30
        subhelp_text = '\n'.join(textwrap.wrap(
             'commit - appropriately parent the executed merge '
             'to be compatible with `usd import`. Also possibly '
             'moves the reference of <commitish> if it is a '
             'head name.',
             subhelp_width
                                              )
                                )
        subhelp_text += '\n'
        subhelp_text += '\n'.join(textwrap.wrap(
             'reconstruct - Break the specified Ubuntu merge ' +
             'into a sequence of non-git-merge-commits ' +
             'suitable for rebasing.',
             subhelp_width
                                               )
                                 )
        subhelp_text += '\n'
        subhelp_text += '\n'.join(textwrap.wrap(
             'tag - Create old/ubuntu, old/debian and new/debian ' +
             'tags for the specified Ubuntu merge.',
             subhelp_width
                                               )
                                 )
        parser.add_argument(dest='subcommand',
                            metavar='%s' % '|'.join(sorted(known_subcommands)),
                            choices=known_subcommands,
                            help=subhelp_text
                           )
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
            'importer/<onto>.',
            subhelp_width
                                              )
                                )
        parser.add_argument('onto',
                            help=subhelp_text,
                            type=str,
                            default='debian/sid',
                            nargs='?'
                           )
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location.',
                            default=os.path.abspath(os.getcwd())
                           )
        parser.add_argument('-f', '--force',
                            help='Overwrite existing tags and branches, where '
                                 'applicable.',
                            action='store_true'
                           )
        parser.add_argument('-v', '--verbose', action='store_true',
                            help='Increase verbosity')
 
        if not subparsers:
            return parser.parse_args()
        return 'merge - %s' % kwargs['description']

    def git_tag(self, tag_name, commitish):
        try:
            args = ['tag', tag_name, commitish]
            if self.force:
                args += ['-f']
            self.local_repo.git_run(args)
        except:
            logging.error('Unable to tag %s. Does it already exist (pass -f)?' %
                          tag_name
                         )

    def do_tag(self):
        self.git_tag('old/ubuntu', self.commitish)
        self.git_tag('old/debian', self.merge_base_id)
        self.git_tag('new/debian', self.onto)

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
            args = ['cherry-pick', '-x',
                    '--allow-empty', '--keep-redundant-commits',
                   ]
            if len(obj.peel(Commit).parents) > 1:
                args += ['-m', '2']
            args += [str(obj.id)]
            self.local_repo.git_run(args)
        if len(self.local_repo.diff(self.commitish)) != 0:
            logging.error('Resulting cleaned-up commit is not '
                          'source-identical to %s' % self.commitish
                         )
            sys.exit(1)

        old_head_version, _ = self.local_repo.get_changelog_versions_from_treeish(
                                  self.commitish
                                                                      )
        self.git_tag(self.local_repo.reconstruct_tag(old_head_version),
                     str(self.local_repo.get_commitish('HEAD').id)
                    )

    def do_commit(self):
        # verify ONTO is an ancestor of HEAD, meaning it does not need to be
        # a direct parent
        try:
            self.local_repo.git_run(['merge-base', '--is-ancestor',
                                     self.onto, 'HEAD'
                                    ]
                                   )
        except:
            logging.error('%s is not an ancestor of current HEAD. '
                          'Unable to commit.' % self.onto
                         )
            sys.exit(1)
 
        # commit an empty commit that has as ancestors the current HEAD and
        # (passed-in) OLDHEAD
        new_head_version, _ = self.local_repo.get_changelog_versions_from_treeish('HEAD')
        cp = self.local_repo.git_run(['commit-tree',
                                      self.local_repo.head.peel(Pygit2.Tree).id,
                                      '-p', 'HEAD',
                                      '-p', self.commitish,
                                      '-m', 'Upload of %s' % new_head_version
                                     ]
                                    )
        upload_commit = decode_binary(cp.stdout).strip()
 
        # tag that commit as upload/version (because we want the importer logic
        # to be able to follow from tagged versions back up the ancestry)
        # XXX: should be annotated
        self.git_tag(self.local_repo.upload_tag(new_head_version),
                     upload_commit)
 
        try:
            self.local_repo.lookup_branch(self.commitish).set_target(upload_commit)
        except:
            pass

    def main(self):
        args = self.parse_args()

        self.local_repo = USDGitRepository(args.directory)

        self.commitish = args.commitish
        self.onto = args.onto
        self.force = args.force

        if args.verbose:
            logging.basicConfig(level=logging.DEBUG,
                                format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )
        else:
            logging.basicConfig(format='%(asctime)s - %(levelname)s:%(message)s',
                                datefmt='%m/%d/%Y %H:%M:%S',
                               )

        try:
            self.onto_obj = self.local_repo.get_commitish(self.onto)
        except:
            logging.info('%s is not a defined object in this '
                         'git repository.' %
                         self.onto
                        )
            logging.info('Creating a local branch named %s '
                         'tracking importer/%s.' %
                         (self.onto, self.onto)
                        )
            try:
                branch = self.local_repo.create_tracking_branch(
                            self.onto,
                            'importer/%s' % self.onto,
                            force=self.force
                                                               )
                branch.upstream = self.local_repo.lookup_branch('importer/%s' % self.onto)
            except:
                logging.error('Failed to create local branch. '
                              'Does it already exist (pass -f)?'
                             )
                sys.exit(1)
 
        try:
            self.commitish_obj = self.local_repo.get_commitish(self.commitish)
        except:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.commitish
                         )
            sys.exit(1)

        ref = local_repo.get(self.onto)
        if ref is None:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.onto
                         )
            sys.exit(1)
        self.onto_ref = ref
 
        if len(local_repo.status()) != 0:
            logging.error('Working tree must be clean to continue.')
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
 
        if args.subcommand == 'tag':
            self.do_tag()
        elif args.subcommand == 'reconstruct':
            self.do_reconstruct()
        elif args.subcommand == 'commit':
            self.do_commit()
