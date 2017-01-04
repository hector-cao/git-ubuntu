import argparse
import logging
import os
import sys
from usd.git_repository import USDGitRepository, git_dep14_tag

class USDTag:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Given a usd-import\'d tree, tag a commit respecting DEP14',
                      formatter_class=argparse.RawTextHelpFormatter,
                      epilog='By default, an upload tag is created. Working tree must be clean.'
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('tag', **kwargs)
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)

        parser.add_argument('commitish',
                            help='Commitish to tag',
                            type=str,
                            default='HEAD',
                            nargs='?'
                           )
        group = parser.add_mutually_exclusive_group()
        group.add_argument('--logical', action='store_true',
                           help='Equivalent to --format=\'logical/%%(version)s\', with version extracted from the commit tagged as old/ubuntu')
        group.add_argument('--deconstruct', action='store_true',
                           help='Equivalent to --format=\'deconstruct/%%(version)s\'')
        group.add_argument('--reconstruct', action='store_true',
                           help='Equivalent to --format=\'reconstruct/%%(version)s\'')
        group.add_argument('--upload', action='store_true',
                           help='Equivalent to --format=\'upload/%%(version)s\'')
        group.add_argument('--format', type=str,
                           help='Use FORMAT when tagging commit'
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
        if not subparsers:
            return parser.parse_args()
        return 'tag - %s' % kwargs['description']

    def main(self, args):
        self.local_repo = USDGitRepository(args.directory)

        self.commitish = args.commitish
        self.changelog_commitish = args.commitish
        self.force = args.force

        if args.logical:
            self.format = 'logical/%(version)s'
            self.changelog_commitish = 'old/ubuntu'
        elif args.reconstruct:
            self.format = 'reconstruct/%(version)s'
        elif args.deconstruct:
            self.format = 'deconstruct/%(version)s'
        elif args.upload:
            self.format = 'upload/%(version)s'
        elif args.format:
            self.format = args.format
        else:
            self.format = 'upload/%(version)s'

        try:
            self.local_repo.get_commitish(self.commitish)
            self.local_repo.get_commitish(self.changelog_commitish)
        except:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.commitish
                         )
            sys.exit(1)

        if len(self.local_repo.status()) != 0:
            logging.error('Working tree must be clean to continue.')
            sys.exit(1)
 
        version, _ = self.local_repo.get_changelog_versions_from_treeish(self.changelog_commitish)
        tag = self.format % {'version': git_dep14_tag(version)}

        try:
            self.local_repo.annotated_tag(tag, self.commitish, self.force)
        except:
            sys.exit(1)
