#!/usr/bin/env python3

# General design:
# let publishes be the set of srcpkg names
# for srcpkg in publishes:
#    If srcpkg in blacklist: skip
#    If srcpkg not in PHASING_{component}: skip
#    try to import srcpkg
# Report on successful and failed imports

import argparse
import os
import sys

# We expect to be running from a git repository in master for this
# script, because the snap's python code is not exposed except within
# the snap
try:
    REALPATH = os.readlink(__file__)
except OSError:
    REALPATH = __file__
sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(REALPATH), os.path.pardir)
    )
)

import gitubuntu.scriptutils as scriptutils


def import_all_published_sources(
    num_workers,
    pkgnames_to_import,
    dry_run,
    reimport,
):
    """Import all publishes for a list of source package names

    Arguments:
    num_workers - integer number of worker processes to use
    pkgnames_to_import - list of source package names that should be
    considered for import
    dry_run - a boolean to indicate a dry-run operation
    reimport - a boolean to indicate source packages should be reimported

    Returns:
    A tuple of two lists, the first containing the names of all
    successfully imported source packages, the second containing the
    names of all source packages that failed to import.
    """
    if not pkgnames_to_import:
        print("No relevant publishes found")
        return [], []

    return scriptutils.pool_map_import_srcpkg(
        num_workers=num_workers,
        dry_run=dry_run,
        reimport=reimport,
        pkgnames=pkgnames_to_import,
    )

def main(
    num_workers=scriptutils.DEFAULTS.num_workers,
    whitelist_path=scriptutils.DEFAULTS.whitelist,
    blacklist_path=scriptutils.DEFAULTS.blacklist,
    phasing_main=scriptutils.DEFAULTS.phasing_main,
    phasing_universe=scriptutils.DEFAULTS.phasing_universe,
    dry_run=scriptutils.DEFAULTS.dry_run,
    use_whitelist=scriptutils.DEFAULTS.use_whitelist,
    reimport=scriptutils.DEFAULTS.reimport,
):
    """Main entry point to the script

    Arguments:
    num_workers - integer number of worker threads to use
    whitelist_path - string filesystem path to a text file of packages
    to always import
    blacklist_path - string filesystem path to a text file of packages
    to never import
    phasing_main - a integer percentage of all packages in main to
    import
    phasing_universe - a integer percentage of all packages in universe
    to import
    dry_run - a boolean to indicate a dry-run operation
    use_whitelist - a boolean to control whether the whitelist data is
    used
    reimport - a boolean to indicate source packages should be reimported

    use_whitelist exists because during the rampup of imports, we want
    to import the whitelist packages and the phased packages. But after
    that first operation to import (or possibly reimport), we do not
    want to keep hitting the whitelist set (we only want to adjust the
    phasing). This is more important in other scripts, but is relevant
    here too.
    """
    scriptutils.setup_git_config()

    if use_whitelist:
        try:
            with open(whitelist_path, 'r') as whitelist_file:
                whitelist = [
                    line.strip() for line in whitelist_file
                    if not line.startswith('#')
                ]
        except (FileNotFoundError, IOError):
            whitelist = list()
    else:
        whitelist = list()

    try:
        with open(blacklist_path, 'r') as blacklist_file:
            blacklist = [
                line.strip() for line in blacklist_file
                if not line.startswith('#')
            ]
    except (FileNotFoundError, IOError):
        blacklist = list()

    try:
        pkgnames_to_import = scriptutils.srcpkgs_to_import_list(
            whitelist,
            blacklist,
            phasing_main,
            phasing_universe,
        )
    except RuntimeError as e:
        print("%s" % e)
        sys.exit(1)

    imported_srcpkgs, failed_srcpkgs = import_all_published_sources(
        num_workers,
        pkgnames_to_import,
        dry_run,
        reimport,
    )
    print(
        "Imported %d source packages:\n%s" % (
            len(imported_srcpkgs),
            '\n'.join(imported_srcpkgs),
        )
    )
    print(
        "Failed to import %d source packages:\n%s" % (
            len(failed_srcpkgs),
            '\n'.join(failed_srcpkgs),
        )
    )

def cli_main():
    """CLI entry point to script
    """
    parser = argparse.ArgumentParser(
        description='Script to import all source packages with phasing',
    )
    parser.add_argument(
        '--num-workers',
        type=int,
        help="Number of worker threads to use",
        default=scriptutils.DEFAULTS.num_workers,
    )
    parser.add_argument(
        '--no-whitelist',
        action='store_false',
        dest='use_whitelist',
        help="Do not process packages in the whitelist",
        default=scriptutils.DEFAULTS.use_whitelist,
    )
    parser.add_argument(
        '--whitelist',
        type=str,
        help="Path to whitelist file",
        default=scriptutils.DEFAULTS.whitelist,
    )
    parser.add_argument(
        '--blacklist',
        type=str,
        help="Path to blacklist file",
        default=scriptutils.DEFAULTS.blacklist,
    )
    parser.add_argument(
        '--phasing-universe',
        type=int,
        help="Percentage of universe packages to phase",
        default=scriptutils.DEFAULTS.phasing_universe,
    )
    parser.add_argument(
        '--phasing-main',
        type=int,
        help="Percentage of main packages to phase",
        default=scriptutils.DEFAULTS.phasing_main,
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help="Simulate operation but do not actually do anything",
        default=scriptutils.DEFAULTS.dry_run,
    )
    parser.add_argument(
        '--reimport',
        action='store_true',
        help="Reimport source packages",
        default=scriptutils.DEFAULTS.reimport,
    )

    args = parser.parse_args()

    main(
        num_workers=args.num_workers,
        whitelist_path=args.whitelist,
        blacklist_path=args.blacklist,
        phasing_main=args.phasing_main,
        phasing_universe=args.phasing_universe,
        dry_run=args.dry_run,
        use_whitelist=args.use_whitelist,
        reimport=args.reimport,
    )

if __name__ == '__main__':
    cli_main()
