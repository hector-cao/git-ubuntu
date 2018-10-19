#!/usr/bin/env python3

# General design:
# Infinite loop:
#   now = time()
#   let new_publishes be the set of unique srcpkg names in publishes between last run and now
#   for srcpkg in new_publishes:
#       If srcpkg in blacklist: skip
#       If srcpkg not in PHASING_{component}: skip
#       try to import srcpkg
#   Report on successful and failed imports
#   If no srcpkgs: sleep for some time to let publisher run

import argparse
import collections
import datetime
import functools
import os
import sys
import tempfile
import time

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

from gitubuntu.run import run, get_cmd_in_origpath
import gitubuntu.scriptutils as scriptutils
from gitubuntu.source_information import launchpad_login

# The 'time' attribute is the publication date, as a timestamp, of the SPPHR
# corresponding to the URL stored in the 'link' attribute.
Timestamp = collections.namedtuple('Timestamp', ['time', 'link'])


def import_new_published_sources(
    num_workers,
    pkgnames_to_import,
    dry_run,
    num_days_ago,
    data_directory,
):
    """Import all new publishes since a prior execution

    Arguments:
    num_workers - integer number of worker processes to use
    pkgnames_to_import - list of source package names that should be
    considered for import, if publish records are found
    dry_run - a boolean to indicate a dry-run operation
    num_days_ago - a integer of how many days ago to start iterating
    Launchpad publishes at
    data_directory - the path, as a string, where persistent data on the
    status of the import may be stored

    Returns:
    A tuple of two lists, the first containing the names of all
    successfully imported source packages, the second containing the
    names of all source packages that failed to import.
    """
    timestamps = read_timestamps(data_directory, num_days_ago)
    launchpad = launchpad_login()

    # filtered_pkgnames is the list of source package names across all
    # distributions we will want to process, based upon
    # scriptutils.should_import_srcpkg
    filtered_pkgnames = set()

    for dist_name in ['debian', 'ubuntu']:
        timestamp = timestamps[dist_name]

        # dist_newest_spphr is the most recent publication record with a
        # valid published date in the distribution
        dist_newest_spphr = None

        # dist_filtered_pkgnames is the set of source package names in
        # the dist_name distribution that qualify for import according to our
        # whitelists, blacklists and phasing requirements
        dist_filtered_pkgnames = set()

        print(
            "Examining publishes in %s since %s" % (
                dist_name,
                datetime.datetime.fromtimestamp(
                    timestamp.time,
                ).strftime("%Y-%m-%d %H:%M:%S"),
            )
        )

        # spph is the raw publication history for a distribution from
        # Launchpad, sorted by publication date in reverse chronological order
        dist = launchpad.distributions[dist_name]
        spph = dist.main_archive.getPublishedSources(order_by_date=True)
        if not spph:
            print("No publishing data found in %s" % dist_name)
            continue

        for spphr in spph:
            # this is the matching upload to the last publish seen
            if str(spphr) == timestamp.link:
                break

            # only check if we should stop iterating due to the
            # timestamps if there is a timestamp to compare to, which
            # means the source package is actually published.
            if spphr.date_published:
                if not dist_newest_spphr:
                    dist_newest_spphr = spphr
                # stop iterating (backwards chronologically) when we see
                # a publish timestamp before the last run
                if spphr.date_published.timestamp() < timestamp.time:
                    break
                if spphr.source_package_name in pkgnames_to_import:
                    dist_filtered_pkgnames.add(spphr.source_package_name)

        if not dist_filtered_pkgnames:
            print(
                "No new relevant publishes found in %s relative to %s" % (
                    dist_name,
                    datetime.datetime.fromtimestamp(
                        timestamp.time
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                )
            )

        filtered_pkgnames = filtered_pkgnames | dist_filtered_pkgnames
        if dist_newest_spphr:
            # Update timestamp
            timestamps[dist_name] = timestamp = Timestamp(
                time=dist_newest_spphr.date_published.timestamp(),
                link=str(dist_newest_spphr),
            )

    ret = scriptutils.pool_map_import_srcpkg(
        num_workers=num_workers,
        dry_run=dry_run,
        reimport=False,
        pkgnames=filtered_pkgnames,
    )

    write_timestamps(data_directory, timestamps)

    return ret

def read_timestamps(data_directory, num_days_ago):
    """Read saved timestamp values from data_directory

    If the log file is not readable (e.g., does not exist), the
    timestamps will be set to 24 hours before now.

    This method is symmetrical to write_timestamps.

    Params:
    num_days_ago - a integer number of days ago to start iterating
    Launchpad publishes.
    data_directory - the path, as a string, of the directory from which the
    timestamps will be read.

    Returns:
    A dictionary with 'debian' and 'ubuntu' keys, each of which is a
    Timestamp namedtuple.
    """
    timestamp_path = os.path.join(data_directory, 'import-source-packages-log')
    try:
        timestamps = dict()
        with open(timestamp_path, 'r') as log_file:
            for line in log_file:
                dist_name, log_type, value = line.split()
                if dist_name not in timestamps:
                    timestamps[dist_name] = dict()
                assert log_type in ['time', 'link']
                assert log_type not in timestamps[dist_name]
                if log_type == 'link':
                    timestamps[dist_name][log_type] = value
                else:
                    timestamps[dist_name][log_type] = float(value)
        return {
            dist: Timestamp(**dict_form)
            for dist, dict_form in timestamps.items()
        }
    except IOError:
        _start = time.time() - (num_days_ago * 24 * 60 * 60)
        return dict(
            ubuntu=Timestamp(time=_start, link=None),
            debian=Timestamp(time=_start, link=None),
        )

def write_timestamps(data_directory, timestamps):
    """Write timestamp values to data_directory

    Arguments:
    timestamps - a dictionary with 'debian' and 'ubuntu' keys, each of which is
    a Timestamp namedtuple.
    data_directory - the path, as a string, of the directory in which the
    timestamps will be written.

    This method is symmetrical to read_timestamps.
    """
    timestamp_path = os.path.join(data_directory, 'import-source-packages-log')
    new_log = timestamp_path + '.new'
    with open(new_log, 'w+') as log_file:
        log_file.write(
            'debian time %f\n' %
            timestamps['debian'].time
        )
        log_file.write(
            'debian link %s\n' %
            timestamps['debian'].link
        )
        log_file.write(
            'ubuntu time %f\n' %
            timestamps['ubuntu'].time
        )
        log_file.write(
            'ubuntu link %s\n' %
            timestamps['ubuntu'].link
        )
    os.replace(new_log, timestamp_path)

@functools.lru_cache()
def _sendmail_abspath():
    orig_sendmail = get_cmd_in_origpath('sendmail')
    if orig_sendmail:
        return orig_sendmail
    raise RuntimeError("Unable to find a sendmail binary, is it installed?")

def main(
    num_workers=scriptutils.DEFAULTS.num_workers,
    whitelist_path=scriptutils.DEFAULTS.whitelist,
    blacklist_path=scriptutils.DEFAULTS.blacklist,
    phasing_main=scriptutils.DEFAULTS.phasing_main,
    phasing_universe=scriptutils.DEFAULTS.phasing_universe,
    dry_run=scriptutils.DEFAULTS.dry_run,
    num_days_ago=1,
    data_directory=os.getcwd(),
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
    num_days_ago - a integer specifying how many days ago the script
    should start iterating Launchpad publishes
    data_directory - the path, as a string, where persistent data on the
    status of the import may be stored
    """
    scriptutils.setup_git_config()

    try:
        with open(whitelist_path, 'r') as whitelist_file:
            whitelist = [
                line.strip() for line in whitelist_file
                if not line.startswith('#')
            ]
    except (FileNotFoundError, IOError):
        whitelist = list()

    try:
        with open(blacklist_path, 'r') as blacklist_file:
            blacklist = [
                line.strip() for line in blacklist_file
                if not line.startswith('#')
            ]
    except (FileNotFoundError, IOError):
        blacklist = list()

    sleep_interval_minutes = 20
    mail_interval_hours = 1

    # pretend we sent an e-mail recently
    last_mail_timestamp = time.time()
    mail_imported_srcpkgs = set()
    mail_failed_srcpkgs = set()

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

    while True:
        imported_srcpkgs, failed_srcpkgs = import_new_published_sources(
            num_workers,
            pkgnames_to_import,
            dry_run,
            num_days_ago,
            data_directory,
        )
        print("Imported %d source packages" % len(imported_srcpkgs))
        mail_imported_srcpkgs |= set(imported_srcpkgs)
        mail_failed_srcpkgs |= set(failed_srcpkgs)
        secs_since_last_mail = time.time() - last_mail_timestamp
        if (
            secs_since_last_mail >= (mail_interval_hours * 60 * 60) and
            (mail_imported_srcpkgs or mail_failed_srcpkgs)
        ):
            msg = b"Subject: Importer report\n"
            if mail_imported_srcpkgs:
                msg += b"Successfully imported the following source packages:\n"
                msg += b"\n".join(
                    map(lambda x: x.encode('utf-8'), mail_imported_srcpkgs)
                )
            if mail_failed_srcpkgs:
                msg += b"\nFailed to import the following source packages:\n"
                msg += b"\n".join(
                    map(lambda x: x.encode('utf-8'), mail_failed_srcpkgs)
                )
            if dry_run:
                print("Would send email with contents:\n%s" % msg.decode())
            else:
                run(
                    [
                        _sendmail_abspath(),
                        '-F', 'Ubuntu Git Importer',
                        '-f', 'usd-importer-do-not-mail@canonical.com',
                        'usd-import-announce@lists.canonical.com',
                    ],
                    input=msg,
                )
            last_mail_timestamp = time.time()
            mail_imported_srcpkgs = set()
            mail_failed_srcpkgs = set()
        # if we have caught up to the publisher, go to sleep
        if not imported_srcpkgs:
            time.sleep(sleep_interval_minutes * 60)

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
        '--num-days-ago',
        type=int,
        help="Number of days ago to start import",
        default=1,
    )
    parser.add_argument(
        '--data-directory',
        help="Directory to store persistent data",
        default='/var/local/git-ubuntu',
    )

    args = parser.parse_args()

    # Fail early. We'll fail later if there's a more specific problem with the
    # directory but we can at least fail early for the common cases easily.
    if not os.access(args.data_directory, os.W_OK | os.X_OK):
        raise RuntimeError(
            "Data directory %s not writeable." % args.data_directory
        )

    main(
        num_workers=args.num_workers,
        whitelist_path=args.whitelist,
        blacklist_path=args.blacklist,
        phasing_main=args.phasing_main,
        phasing_universe=args.phasing_universe,
        dry_run=args.dry_run,
        num_days_ago=args.num_days_ago,
        data_directory=args.data_directory,
    )

if __name__ == '__main__':
    cli_main()
