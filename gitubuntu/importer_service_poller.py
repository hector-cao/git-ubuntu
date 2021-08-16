"""Implementation of the "poller" IPC component"""

import argparse
import os
import sys
import time

import systemd.daemon

import gitubuntu.apt_repo
import gitubuntu.importer_service as importer_service
import gitubuntu.scriptutils as scriptutils
from gitubuntu.source_information import launchpad_login

def main_loop(
    lp,
    service_state,
    poll_interval,
    filter_func=None,
):
    """Main loop for the importer service poller process

    :param importer_service.State service_state: the state object of the
        importer service.
    :param int poll_interval: how often to poll, in seconds.
    :param filter_func: a function that when called with a sole parameter
        string providing a package name, returns a bool that specifies whether
        or not that package should be imported.
    """
    while True:
        # Notify systemd that we're still alive
        systemd.daemon.notify('WATCHDOG=1')

        importer_service.request_new_imports(
            lp=lp,
            num_days_ago=1,
            service_state=service_state,
            filter_func=filter_func,
        )
        time.sleep(poll_interval)


def create_filter_func(
    lp,
    pkgnames_to_import=frozenset(),
    blacklist=frozenset(),
    whitelist=frozenset(),
    whitelist_team=None,
):
    """Create a function to filter imported packages

    Return a function that, when called with a package name string as its sole
    parameter, returns a bool specifying if that package should be imported.

    This is split out to faciliate testing.

    :param frozenset(pkgnames_to_import): the set of packages selected for
        import by default, except when overriden by the following parameters.
    :param frozenset(blacklist): packages to never import. This overrides the
        following parameters.
    :param frozenset(whitelist): packages to always import.
    :param str whitelist_team: treat as whitelisted any package that this team
        has already imported.
    :rtype: function
    :returns: a function that accepts a single package string parameter and
        returns a bool that specifies whether that package should be imported.
    """
    def filter_func(package):
        return bool(
            package not in blacklist
            and (
                package in pkgnames_to_import
                or package in whitelist
                or (
                    whitelist_team
                    and importer_service.has_import_repository(
                        lp=lp,
                        team=whitelist_team,
                        package=package,
                    )
                )
            )
        )
    return filter_func


def main(
    data_directory,
    whitelist_path,
    blacklist_path,
    whitelist_team,
    phasing_main,
    phasing_universe,
    poll_interval,
    extra_trusted_keyrings=None,
):
    """Entry point for the importer service poller process

    :param str data_directory: the path where persistent data on the status of
        the import may be stored
    :param str whitelist_path: filesystem path to a text file of packages
        to always import
    :param str blacklist_path: filesystem path to a text file of packages
        to never import
    :param str whitelist_team: treat as whitelisted any package that this team
        has already imported.
    :param int phasing_main: percentage of all packages in main to import
    :param int phasing_universe: percentage of all packages in universe to
        import
    :param int poll_interval: how often to poll, in seconds.
    :param list(str) extra_trusted_keyrings: additional keyrings, in addition
        to gitubuntu.apt_repo.DEFAULT_TRUSTED_KEYRINGS, that can be trusted.
        See gitubuntu.apt_repo.Release.from_base_url() for details. If None,
        then no extra trusted keyrings are added.
    """
    service_state = importer_service.State(os.path.join(data_directory, 'db'))
    whitelist = frozenset(importer_service.read_package_list(whitelist_path))
    blacklist = frozenset(importer_service.read_package_list(blacklist_path))

    trusted_keyring_paths = list(
        gitubuntu.apt_repo.DEFAULT_TRUSTED_KEYRING_PATHS,
    )
    if extra_trusted_keyrings:
        trusted_keyring_paths.extend(extra_trusted_keyrings)
    pkgnames_to_import = scriptutils.srcpkgs_to_import_list(
        phasing_main=phasing_main,
        phasing_universe=phasing_universe,
        trusted_keyring_paths=trusted_keyring_paths,
    )

    # Initialize system notification
    systemd.daemon.notify('READY=1')

    print("Monitoring %r packages" % len(pkgnames_to_import), file=sys.stderr)
    sys.stderr.flush()  # systemd-run services buffer stderr by default

    lp = launchpad_login()

    main_loop(
        lp=lp,
        service_state=service_state,
        poll_interval=poll_interval,
        filter_func=create_filter_func(
            lp=lp,
            pkgnames_to_import=pkgnames_to_import,
            blacklist=blacklist,
            whitelist=whitelist,
            whitelist_team=whitelist_team,
        ),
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
        '--whitelist-team',
        type=str,
        help="Launchpad team whose Ubuntu git package repositories to add to "
            "the whitelist",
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
    parser.add_argument(
        '--extra-trusted-keyring',
        dest='extra_trusted_keyrings',
        nargs='*',
        help=(
            "Additional gpg keyring containing keys that can be trusted "
            "when validating apt repository data"
        ),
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
        whitelist_team=args.whitelist_team,
        phasing_main=args.phasing_main,
        phasing_universe=args.phasing_universe,
        poll_interval=args.poll_interval,
        extra_trusted_keyrings=args.extra_trusted_keyrings,
    )
