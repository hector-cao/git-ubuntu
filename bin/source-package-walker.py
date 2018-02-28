#!/usr/bin/env python3

# General design:
# let publishes be the set of srcpkg names
# for srcpkg in publishes:
#    If srcpkg in blacklist: skip
#    If srcpkg not in PHASING_{component}: skip
#    try to import srcpkg
# Report on successful and failed imports

import argparse
import bz2
import itertools
import gzip
import lzma
import os
import sys
import urllib.request

from debian.deb822 import Sources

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
from gitubuntu.source_information import GitUbuntuSourceInformation

def import_all_published_sources(
    num_workers,
    whitelist,
    blacklist,
    phasing_main,
    phasing_universe,
    dry_run,
    reimport,
):
    """Import all publishes satisfying a {white,black}list and phasing

    Arguments:
    num_workers - integer number of worker processes to use
    whitelist - a list of of packages to always import
    blacklist - a list of packages to never import
    phasing_main - a integer percentage of all packages in main to import
    phasing_universe - a integer percentage of all packages in universe to import
    dry_run - a boolean to indicate a dry-run operation
    reimport - a boolean to indicate source packages should be reimported

    Returns:
    A tuple of two lists, the first containing the names of all
    successfully imported source packages, the second containing the
    names of all source packages that failed to import.
    """
    serieses = GitUbuntuSourceInformation('ubuntu').active_series_name_list
    components = ['main', 'universe']
    pocket_suffixes = ['-proposed', '-updates', '-security', '']
    compressions = {
        '.xz': lzma.open,
        '.bz2': bz2.open,
        '.gz': gzip.open,
    }

    base_sources_url = (
        'http://archive.ubuntu.com/ubuntu/dists/%s%s/%s/source/Sources'
    )
    pkgnames = set()
    for component in components:
        for series, pocket_suffix in itertools.product(
            serieses,
            pocket_suffixes,
        ):
            url = base_sources_url % (
                series,
                pocket_suffix,
                component,
            )
            for compression, opener in compressions.items():
                try:
                    with urllib.request.urlopen(
                        url + compression
                    ) as source_url_file:
                        with opener(source_url_file, mode='r') as sources:
                            for src in Sources.iter_paragraphs(
                                sources,
                                use_apt_pkg=False,
                            ):
                                pkgname = src['Package']
                                if scriptutils.should_import_srcpkg(
                                    pkgname,
                                    component,
                                    whitelist,
                                    blacklist,
                                    phasing_main,
                                    phasing_universe,
                                ):
                                    pkgnames.add(pkgname)
                        break
                except urllib.error.HTTPError:
                    pass
            else:
                print(
                    "Unable to find any Sources file for component=%s, "
                    "series=%s, pocket=%s" % (
                        component,
                        series,
                        pocket_suffix,
                    )
                )
                sys.exit(1)

    if not pkgnames:
        print("No relevant publishes found")
        return [], []

    return scriptutils.pool_map_import_srcpkg(
        num_workers=num_workers,
        dry_run=dry_run,
        reimport=reimport,
        pkgnames=pkgnames,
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

    imported_srcpkgs, failed_srcpkgs = import_all_published_sources(
        num_workers,
        whitelist,
        blacklist,
        phasing_main,
        phasing_universe,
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
        default=not scriptutils.DEFAULTS.use_whitelist,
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
