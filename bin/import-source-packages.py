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
import datetime
import os
import pprint
import sys
import tempfile
import time
import systemd.daemon
import smtplib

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

import gitubuntu.importer_service as importer_service
import gitubuntu.scriptutils as scriptutils
from gitubuntu.source_information import launchpad_login
from gitubuntu.mailer import Mailer

def request_new_imports(
    pkgnames_to_import,
    num_days_ago,
    service_state,
):
    """Import all new publishes since a prior execution

    Arguments:
    pkgnames_to_import - list of source package names that should be
    considered for import, if publish records are found
    num_days_ago - a integer of how many days ago to start iterating
    Launchpad publishes at
    service_state - the importer_service.State object where persistent data on
    the status of the import may be stored

    Returns: nothing. The purpose of this function is the side-effect of moving
    along service_state's last_seen_publication timestamps, sweeping any
    publications found along the way into pending imports as required.

    """
    timestamps = service_state.read_timestamps(num_days_ago)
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
            timestamps[dist_name] = timestamp = importer_service.Timestamp(
                time=dist_newest_spphr.date_published.timestamp(),
                link=str(dist_newest_spphr),
            )

    service_state.request_imports(filtered_pkgnames, timestamps)
    print("Requested imports for:")
    pprint.pprint(filtered_pkgnames)


def perform_pending_imports(
    num_workers,
    service_state,
    lp_user,
    lp_owner,
    start_time=None,
):
    """Perform all imports marked as pending

    :param int num_workers: the number of worker processes to use.
    :param importer_service.State service_state: the state object of the
        importer service.
    :param datetime.datetime start_time: the time the imports should be treated
        as having begun, such that all Launchpad publications made prior to
        that time will have been imported if the import is successful. If None,
        the current time is used.
    :param str lp_user: the LP user to authenticate against for the import, as
        passed to "git ubuntu import -l"
    :param str lp_owner: the LP user or team holding the target imported
        repository, as passed to "git ubuntu import -o"
    :rtype: tuple(list(ImportRequest), list(ImportRequest))
    :returns: a tuple of two lists, where the first list are the requests that
        succeeded, and the second list are the request that failed. Each list
        is in the form returned by
        importer_service.State.get_pending_imports().
    """
    start_time = start_time or time.time()
    requests = list(service_state.get_pending_imports())
    service_state.mark_running(requests)
    completed_requests, failed_requests = scriptutils.pool_map_import_srcpkg(
        num_workers=num_workers,
        dry_run=False,
        requests=requests,
        lp_user=lp_user,
        lp_owner=lp_owner,
    )
    service_state.mark_import_outcomes(
        reckoning_time=start_time,
        completed_requests=completed_requests,
        failed_requests=failed_requests,
    )

    return completed_requests, failed_requests


def main(
    num_workers=scriptutils.DEFAULTS.num_workers,
    whitelist_path=scriptutils.DEFAULTS.whitelist,
    blacklist_path=scriptutils.DEFAULTS.blacklist,
    phasing_main=scriptutils.DEFAULTS.phasing_main,
    phasing_universe=scriptutils.DEFAULTS.phasing_universe,
    num_days_ago=1,
    data_directory=os.getcwd(),
    only_request_new_imports_once=False,
    lp_user='usd-importer-bot',
    lp_owner=None,
):
    """Main entry point to the script

    :param int num_workers: number of worker threads to use
    :param str whitelist_path: filesystem path to a text file of packages
        to always import
    :param str blacklist_path: filesystem path to a text file of packages
        to never import
    :param int phasing_main: percentage of all packages in main to import
    :param int phasing_universe: percentage of all packages in universe to
        import
    :param int num_days_ago: how many days ago the script should start
        iterating Launchpad publishes
    :param str data_directory: the path where persistent data on the status of
        the import may be stored
    :param bool only_request_new_imports_once: if True, add new any requests to
        the state database only and then return immediately
    :param str lp_user: the LP user to authenticate against for the imports, as
        passed to "git ubuntu import -l"
    :param str lp_owner: the LP user or team holding the target imported
        repositories, as passed to "git ubuntu import -o"
    :returns: None
    """
    scriptutils.setup_git_config()
    service_state = importer_service.State(os.path.join(data_directory, 'db'))
    service_state.unmark_running()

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
    smtp = smtplib.SMTP('localhost')
    mailer = Mailer(smtp, mail_interval_hours=24)

    # Initialize system notification
    systemd.daemon.notify('READY=1')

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
        # Notify systemd that we're still alive
        systemd.daemon.notify('WATCHDOG=1')

        request_new_imports(pkgnames_to_import, num_days_ago, service_state)
        if only_request_new_imports_once:
            break
        completed_requests, failed_requests = perform_pending_imports(
            num_workers=num_workers,
            service_state=service_state,
            lp_user=lp_user,
            lp_owner=lp_owner,
        )
        print("Imported %d source packages" % len(completed_requests))

        if mailer.notify(completed_requests, failed_requests):
            print("Package status email notification sent")

        # if we have caught up to the publisher, go to sleep
        if not completed_requests:
            # Again notify systemd that we're still alive
            systemd.daemon.notify('WATCHDOG=1')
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
    parser.add_argument(
        '--only-request-new-imports-once',
        help="Request new imports in the database and then exit immediately",
        default=False,
        action='store_true',
    )
    parser.add_argument(
        '-l',
        '--lp-user',
        type=str,
        help=(
            "The Launchpad user to authenticate against for the imports, as "
            "passed to 'git ubuntu import -l'"
        ),
        default='usd-importer-bot',
    )
    parser.add_argument(
        '-o',
        '--lp-owner',
        type=str,
        help=(
            "The Launchpad user or team that will own the git repository "
            "being imported, as passed to 'git ubuntu import -o'"
        ),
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
        num_days_ago=args.num_days_ago,
        data_directory=args.data_directory,
        only_request_new_imports_once=args.only_request_new_imports_once,
        lp_user=args.lp_user,
        lp_owner=args.lp_owner,
    )

if __name__ == '__main__':
    cli_main()
