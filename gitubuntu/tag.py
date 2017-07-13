import argparse
import logging
import os
import sys
from gitubuntu.git_repository import GitUbuntuRepository, git_dep14_tag

class GitUbuntuTag:
    def __init__(self):
        pass

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Given a %(prog)s import\'d tree, tag a commit respecting DEP14',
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
        parser.add_argument('--bug',
                            help='Launchpad bug for the tags (primarily '
                                 'used in the merge workflow)',
                            type=str)
        parser.add_argument('-d', '--directory', type=str,
                            help='Use git repository at specified location.',
                            default=os.path.abspath(os.getcwd())
                           )
        parser.add_argument('-f', '--force',
                            help='Overwrite existing tags and branches, where '
                                 'applicable.',
                            action='store_true'
                           )
        parser.add_argument(
            '--print-name-only',
            help="No-op: only print the name of the tag that would be created",
            action='store_true',
        )
        if not subparsers:
            return parser.parse_args()
        return 'tag - %s' % kwargs['description']

    def main(self, args):
        # Suppress INFO logging in case --print-name-only has been used
        logging.getLogger().setLevel(logging.WARNING)

        self.local_repo = GitUbuntuRepository(args.directory)

        self.commitish = args.commitish
        self.changelog_commitish = args.commitish
        self.force = args.force
        self.msg_format = None
        self.bug = args.bug

        self.tag_prefix = ''
        if self.bug:
            self.tag_prefix = 'lp%s/' % self.bug

        if args.logical:
            self.format = '%slogical/%%(version)s' % self.tag_prefix
            self.changelog_commitish = 'old/ubuntu'
            self.msg_format = 'Logical delta of %(version)s'
        elif args.reconstruct:
            self.format = '%sreconstruct/%%(version)s' % self.tag_prefix
            self.msg_format = 'Reconstruct delta of %(version)s'
        elif args.deconstruct:
            self.format = '%sdeconstruct/%%(version)s' % self.tag_prefix
            self.msg_format = 'Deconstruct delta of %(version)s'
        elif args.upload:
            self.format = '%supload/%%(version)s' % self.tag_prefix
            self.msg_format = 'Upload of %(version)s to %(dist)s'
        elif args.format:
            self.format = '%s%s' % (self.tag_prefix, args.format)
        else:
            self.format = '%supload/%%(version)s' % self.tag_prefix
            self.msg_format = 'Upload of %(version)s to %(dist)s'

        try:
            self.local_repo.get_commitish(self.commitish)
            self.local_repo.get_commitish(self.changelog_commitish)
        except:
            logging.error('%s is not a defined object in this git '
                          'repository.' % self.commitish
                         )
            sys.exit(1)

        if len(self.local_repo.raw_repo.status()) != 0:
            logging.error('Working tree must be clean to continue.')
            sys.exit(1)
 
        version, _ = self.local_repo.get_changelog_versions_from_treeish(self.changelog_commitish)
        dist = self.local_repo.get_changelog_distribution_from_treeish(self.changelog_commitish)
        tag = self.format % {'version': git_dep14_tag(version)}
        msg = None
        if self.msg_format:
             msg = self.msg_format % {'version': version, 'dist': dist}

        if args.print_name_only:
            print(tag)
        else:
            try:
                self.local_repo.annotated_tag(
                    tag,
                    self.commitish,
                    self.force,
                    msg
                )
            except:
                sys.exit(1)
