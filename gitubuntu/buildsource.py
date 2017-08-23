# git ubuntu build-source usage
# Equivalent of running git ubuntu build -- -S -nc -d -sa -i -I from the current directory

import argparse
import logging
import os
import sys
from gitubuntu.build import GitUbuntuBuild
from gitubuntu.cache import CACHE_PATH

class GitUbuntuBuildSource(GitUbuntuBuild):
    def __init__(self):
        super().__init__()

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(
            description="Build a source package and changes file",
            formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('build-source', **kwargs)
            help_text = "build-source - Build a source package"
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('--dl-cache', type=str,
            help=("Cache directory for downloads."),
            default=os.path.join(os.getcwd(), '.git', CACHE_PATH),
        )
        parser.add_argument('--sign', action='store_true',
            help="Sign the source package.",
        )
        parser.add_argument('--for-merge', action='store_true',
            help=("Build an Ubuntu merge. Implies searching Debian for "
                "published versions first and passing -sa to "
                "dpkg-buildpackage."
            ),
        )
        parser.add_argument(
            '--no-pristine-tar',
            action='store_true',
            help="Do not use pristine-tar branches to generate orig "
                "tarballs. This can be necessary as we stabilize the pristine-tar "
                "data generation, particularly if multiple component tarballs are "
                "present.",

        )
        parser.add_argument('rem_args', help=argparse.SUPPRESS,
            nargs=argparse.REMAINDER
        )
        if not subparsers:
            return parser.parse_args()
        return "build-source - %s" % kwargs['description']

    def main(self, args):
        if len(args.rem_args) != 0:
            logging.warning('Passing specified flags (%s) on to '
                            'dpkg-buildpackage. Did you mean to '
                            'call `git ubuntu build` instead?' %
                            ' '.join(args.rem_args)
                           )
        else:
            args.rem_args = ['--', '-S', '-nc', '-d', '-i', '-I']
            if args.for_merge:
                args.rem_args += ['-sa']
            if not args.sign:
                args.rem_args += ['-us', '-uc']
        super().main(args)
