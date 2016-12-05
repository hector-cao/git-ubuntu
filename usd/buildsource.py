# usd build-source usage
# Equivalent of running usd build -- -S -nc -d from the current directory

import argparse
import logging
import sys
from usd.build import USDBuild
from usd.cache import CACHE_PATH

class USDBuildSource(USDBuild):
    def __init__(self):
        super().__init__()

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(
            description='Build a source package and changes file',
            formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('build-source', **kwargs)
            help_text = 'build-source - Build a source package'
            parser.set_defaults(func=self.main)
        else:
            parser = argparse.ArgumentParser(**kwargs)
        parser.add_argument('--dl-cache', type=str,
                            help=('Cache directory for downloads.'),
                            default=self.CACHE_DIR
                           )
        parser.add_argument('--for-merge', action='store_true',
                            help=('Build an Ubuntu merge. Implies '
                                  'searching Debian for published '
                                  'versions first and passing -sa '
                                  'to dpkg-buildpackage.'
                                 )
                           )
        parser.add_argument('rem_args', help=argparse.SUPPRESS,
                            nargs=argparse.REMAINDER)
        if not subparsers:
            return parser.parse_args()
        return 'build-source - %s' % kwargs['description']

    def main(self, args):
        if len(args.rem_args) != 0:
            logging.warning('Passing specified flags (%s) on to '
                            'dpkg-buildpackage. Did you mean to '
                            'call `usd build` instead?' %
                            ' '.join(args.rem_args)
                           )
        else:
            if args.for_merge:
                args.rem_args = ['--', '-S', '-nc', '-d', '-sa']
            else:
                args.rem_args = ['--', '-S', '-nc', '-d']
        super().main(args)
