# git ubuntu build-source usage
# Equivalent of running git ubuntu build -- -S -nc -d -sa -i -I from the current directory

import argparse
import logging
import os
from subprocess import CalledProcessError
import sys
import gitubuntu.build
from gitubuntu.cache import CACHE_PATH
import gitubuntu.git_repository
from gitubuntu.run import run

def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(
        description="Build a source package and changes file",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
                 )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('build-source', **kwargs)
        help_text = "build-source - Build a source package"
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('--dl-cache', type=str,
        help=("Cache directory for downloads."),
        default=os.path.join(
            os.getcwd(),
            os.getenv('GIT_DIR', '.git'),
            CACHE_PATH
        ),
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
    parser.add_argument(
        '--no-lxd',
        action='store_true',
        help="Do not use LXD to build the package, but build directly "
            "on the host.",
    )
    parser.add_argument(
        '--keep-build-env',
        action='store_true',
        help="Do not remove the build environment. By default, the "
            "build environment is removed.",
    )
    parser.add_argument(
        '--lxd-profile',
        type=str,
        help="LXD profile to use. If not specified, the default profile "
            "is used.",
    )
    parser.add_argument(
        '--lxd-image',
        type=str,
        help="LXD image to use. If not specified, the image will be "
             "derived from distribution value of HEAD:debian/changelog.",
    )
    parser.add_argument(
        '--commit',
        type=str,
        help="Git commitish to build.",
        default='HEAD',
    )
    parser.add_argument(
        'rem_args',
        help=argparse.SUPPRESS,
        nargs=argparse.REMAINDER,
    )
    if not subparsers:
        return parser.parse_args()
    return "build-source - %s" % kwargs['description']

def cli_main(args):
    default_rem_args = set(['-S', '-i', '-I', '-us', '-uc'])
    if len(args.rem_args) != 0:
        logging.warning(
            "Appending specified flags (%s) to `dpkg-buildpackage %s`. "
            "Did you mean to  call `git ubuntu build` instead?",
            ' '.join(args.rem_args[1:]),
            ' '.join(default_rem_args),
        )
    return gitubuntu.build.cli_main(
        args=args,
        default_rem_args=default_rem_args,
    )
