#!/usr/bin/env python3

import argparse
import functools
import lzma
import multiprocessing
import os
import sys
import urllib

import scriptutils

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

from gitubuntu.source_information import launchpad_login_auth

def update_git_repository(package, dry_run, unset):
    """update_git_repository - set the default Git Repository on Launchpad for a source package

    Arguments:
    package - string name of a source package
    dry_run - a boolean to indicate a dry-run operation
    unset - a boolean to indicate the URL should be set to None instead
    of the usd-import-team repository
    """
    launchpad = launchpad_login_auth()
    quoted_package = urllib.parse.quote(package)
    target = launchpad.load('ubuntu/+source/%s' % quoted_package)
    current_default = launchpad.git_repositories.getDefaultRepository(
        target=target,
    )
    logmsg = list()
    if current_default:
        logmsg.append(
            "Current default Git repository for %s: %s" % (
                package,
                current_default.git_https_url,
            )
        )
    else:
        logmsg.append("No default Git repository set for %s" % package)

    if unset:
        logmsg.append("Unsetting default Git repository for %s" % package)
        if not dry_run:
            launchpad.git_repositories.setDefaultRepository(
                repository=None,
                target=target,
            )
    else:
        path = '~usd-import-team/ubuntu/+source/%s/+git/%s' % (
            quoted_package,
            quoted_package,
        )
        repository = launchpad.git_repositories.getByPath(path=path)
        if repository:
            logmsg.append(
                "Setting default Git repository for %s to %s" % (
                    package,
                    path,
                )
            )
            if not dry_run:
                launchpad.git_repositories.setDefaultRepository(
                    repository=repository,
                    target=target,
                )
        else:
            logmsg.append("No usd-import-team repository for %s" % package)

    print('\n'.join(logmsg))

# add whitelist, blacklist, phasing and loop
def main(
    num_workers=scriptutils.DEFAULTS.num_workers,
    whitelist_path=scriptutils.DEFAULTS.whitelist,
    blacklist_path=scriptutils.DEFAULTS.blacklist,
    phasing_main=scriptutils.DEFAULTS.phasing_main,
    phasing_universe=scriptutils.DEFAULTS.phasing_universe,
    dry_run=scriptutils.DEFAULTS.dry_run,
    unset=False,
    use_whitelist=scriptutils.DEFAULTS.use_whitelist,
):
    """main - Main entry point to the script

    Set the default Git Repository target on Launchpad for all source
    packages imported to usd-import-team to the usd-import-team
    repository.

    Arguments:
    num_workers - integer number of worker threads to use
    whitelist - a list of of packages to always import
    blacklist - a list of packages to never import
    phasing_main - a integer percentage of all packages in main to import
    phasing_universe - a integer percentage of all packages in universe to import
    dry_run - a boolean to indicate a dry-run operation
    unset - a boolean to indicate the URL should be set to None instead
    of the usd-import-team repository
    use_whitelist - a boolean to control whether the whitelist data is
    used

    use_whitelist exists because during the rampup of imports, we want
    to import the whitelist packages and the phased packages. But after
    that first operation to import (or possibly reimport), we do not
    want to keep hitting the whitelist set (we only want to adjust the
    phasing). This is more important in other scripts, but is relevant
    here too.
    """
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

    main_packages = list()
    with urllib.request.urlopen(
        'http://archive.ubuntu.com/ubuntu/dists/devel/main/source/Sources.xz'
    ) as source_url_file:
        with lzma.open(source_url_file, mode='rt') as main_sources:
            for line in main_sources:
                if line.startswith('Package:'):
                    _, pkgname = line.split(':')
                    main_packages.append(pkgname.strip())

    universe_packages = list()
    with urllib.request.urlopen(
        'http://archive.ubuntu.com/ubuntu/dists/devel/universe/source/Sources.xz'
    ) as source_url_file:
        with lzma.open(source_url_file, mode='rt') as universe_sources:
            for line in universe_sources:
                if line.startswith('Package:'):
                    _, pkgname = line.split(':')
                    universe_packages.append(pkgname.strip())

    filtered_pkgnames = set()
    for pkgname in main_packages:
        if scriptutils.should_import_srcpkg(
            pkgname=pkgname,
            component='main',
            whitelist=whitelist,
            blacklist=blacklist,
            phasing_main=phasing_main,
            phasing_universe=phasing_universe,
        ):
            filtered_pkgnames.add(pkgname)
    for pkgname in universe_packages:
        if scriptutils.should_import_srcpkg(
            pkgname=pkgname,
            component='universe',
            whitelist=whitelist,
            blacklist=blacklist,
            phasing_main=phasing_main,
            phasing_universe=phasing_universe,
        ):
            filtered_pkgnames.add(pkgname)

    if not filtered_pkgnames:
        print("No relevant publishes found")
        return

    with multiprocessing.Pool(processes=num_workers) as pool:
        pool.map(
            functools.partial(
                update_git_repository,
                dry_run=dry_run,
                unset=unset,
            ),
            filtered_pkgnames,
        )

def cli_main():
    """cli_main - main entry point for CLI
    """
    parser = argparse.ArgumentParser(
        description='Update the default Git repository for imported source packages',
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
        default=False,
    )
    parser.add_argument(
        '--unset',
        action='store_true',
        help="Unset default repository (for testing)",
        default=False,
    )

    args = parser.parse_args()

    main(
        num_workers=args.num_workers,
        whitelist_path=args.whitelist,
        blacklist_path=args.blacklist,
        phasing_main=args.phasing_main,
        phasing_universe=args.phasing_universe,
        dry_run=args.dry_run,
        unset=args.unset,
        use_whitelist=args.use_whitelist,
    )

if __name__ == '__main__':
    cli_main()
