"""Implementation of the "poller" IPC component"""

import argparse
import os
import sys
import time

import systemd.daemon

import gitubuntu.importer_service as importer_service
import gitubuntu.scriptutils as scriptutils

def main_loop(service_state, pkgnames_to_import, poll_interval):
    """Main loop for the importer service poller process

    :param importer_service.State service_state: the state object of the
        importer service.
    :param list(str) pkgnames_to_import: list of source package names that
        should be considered for import if publish records are found.
    :param int poll_interval: how often to poll, in seconds.
    """
    while True:
        # Notify systemd that we're still alive
        systemd.daemon.notify('WATCHDOG=1')

        importer_service.request_new_imports(
            pkgnames_to_import=pkgnames_to_import,
            num_days_ago=1,
            service_state=service_state,
        )
        time.sleep(poll_interval)

def main(
    data_directory,
    whitelist_path,
    blacklist_path,
    phasing_main,
    phasing_universe,
    poll_interval,
):
    """Entry point for the importer service poller process

    :param str data_directory: the path where persistent data on the status of
        the import may be stored
    :param str whitelist_path: filesystem path to a text file of packages
        to always import
    :param str blacklist_path: filesystem path to a text file of packages
        to never import
    :param int phasing_main: percentage of all packages in main to import
    :param int phasing_universe: percentage of all packages in universe to
        import
    :param int poll_interval: how often to poll, in seconds.
    """
    service_state = importer_service.State(os.path.join(data_directory, 'db'))
    whitelist = importer_service.read_package_list(whitelist_path)
    blacklist = importer_service.read_package_list(blacklist_path)

    pkgnames_to_import = scriptutils.srcpkgs_to_import_list(
        whitelist=whitelist,
        blacklist=blacklist,
        phasing_main=phasing_main,
        phasing_universe=phasing_universe,
    )

    # Initialize system notification
    systemd.daemon.notify('READY=1')

    print("Monitoring %r packages" % len(pkgnames_to_import), file=sys.stderr)
    sys.stderr.flush()  # systemd-run services buffer stderr by default

    main_loop(
        service_state=service_state,
        pkgnames_to_import=pkgnames_to_import,
        poll_interval=poll_interval,
    )  # never returns

def parse_args(subparsers=None, base_subparsers=None):
    kwargs = {
        'description': (
            "Monitor Launchpad for new publications and request imports "
            "accordingly"
        ),
        'formatter_class': argparse.ArgumentDefaultsHelpFormatter,
    }
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('importer-service-poller', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)

    parser.add_argument(
        '--data-directory',
        help="Directory to store persistent data",
        default='/var/local/git-ubuntu',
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
        '--poll-interval',
        type=int,
        help=(
            "Polling interval in seconds to examine Launchpad for new "
            "publications"
        ),
        default=600,
    )
    if not subparsers:
        return parser.parse_args()
    return 'import-service-poller - %s' % kwargs['description']

def cli_main(args):
    """CLI entry point for the importer service poller process"""
    main(
        data_directory=args.data_directory,
        whitelist_path=args.whitelist,
        blacklist_path=args.blacklist,
        phasing_main=args.phasing_main,
        phasing_universe=args.phasing_universe,
        poll_interval=args.poll_interval,
    )
