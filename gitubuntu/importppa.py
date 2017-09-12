import argparse
import atexit
import getpass
import logging
import os
import re
import sys
from gitubuntu.cache import CACHE_PATH
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
)
from gitubuntu.importer import (
    cleanup,
    parse_parentfile,
    _PARENT_OVERRIDES,
    import_orig,
    import_dsc,
    get_changelog_for_commit,
    import_unapplied_spi,
    import_applied_spi,
    import_patches_unapplied_tree,
    import_patches_applied_tree,
)
from gitubuntu.source_information import (
    GitUbuntuSourceInformation,
    NoPublicationHistoryException,
    SourceExtractionException,
    launchpad_login_auth,
    GitUbuntuSourceInformation,
)
from gitubuntu.version import VERSION
try:
    pkg = 'python3-pygit2'
    import pygit2
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import DownloadError
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


def main(
    ppa,
    pkgname,
    directory,
    owner,
    user,
    pullfile,
    parentfile,
    no_clean,
    dl_cache,
    proto,
    retries,
    retry_backoffs,
    skip_orig,
):
    if re.match(r'ppa:\w+', ppa) is None:
        logging.error(
            "Specified PPA (%s) is not in the format ppa:<name>",
            ppa,
        )
        return 1
    # what other transformations?
    namespace = ppa.replace(':', '_')

    logging.info('Ubuntu Server Team importer v%s' % VERSION)

    repo = GitUbuntuRepository(directory, user, proto)
    if not directory:
        logging.info('Using git repository at %s', repo.local_dir)
    repo.ensure_importer_branches_exist(namespace)

    atexit.register(cleanup, no_clean, repo.local_dir)

    source_information = GitUbuntuSourceInformation(
        ppa,
        pkgname,
        os.path.abspath(pullfile),
        retries,
        retry_backoffs,
    )

    ubuntu_head_versions = repo.get_heads_and_versions(
        'ubuntu',
        namespace,
    )
    for head_name in sorted(ubuntu_head_versions):
        _, _, pretty_head_name = head_name.partition('%s/', namespace)
        logging.debug('Last imported %s version is %s',
            pretty_head_name,
            ubuntu_head_versions[head_name]['version']
        )

    applied_ubuntu_head_versions = repo.get_heads_and_versions(
        'applied/ubuntu',
        namespace,
    )
    for head_name in sorted(applied_ubuntu_head_versions):
        _, _, pretty_head_name = head_name.partition('%s/', namespace)
        logging.debug('Last applied %s version is %s',
            pretty_head_name,
            applied_ubuntu_head_versions[head_name]['version']
        )

    oldcwd = os.getcwd()
    os.chdir(repo.local_dir)

    if dl_cache is None:
        workdir = os.path.join(repo.git_dir, CACHE_PATH)
    else:
        workdir = dl_cache

    os.makedirs(workdir, exist_ok=True)

    parse_parentfile(pkgname, parentfile)

    history_found = False
    try:
        for srcpkg_information in \
            source_information.launchpad_versions_published_after(
                ubuntu_head_versions,
                namespace,
                workdir=workdir
        ):
            try:
                import_unapplied_spi(
                    repo=repo,
                    spi=srcpkg_information,
                    namespace=namespace,
                    ubuntu_sinfo=source_information,
                    skip_orig=skip_orig,
                )
            except DownloadError:
                # it is non-fatal for a PPA to not have files for older
                # publishes
                pass
        history_found = True
    except NoPublicationHistoryException:
        logging.warning("No publication history found for %s in %s.",
            pkgname,
            ppa,
        )

    if not history_found:
        logging.error(
            "No publication history for '%s' in %s. Wrong source package name?",
            pkgname,
            ppa,
        )
        return 1

    try:
        for srcpkg_information in \
                source_information.launchpad_versions_published_after(
                    applied_ubuntu_head_versions,
                    '%s/applied' % namespace,
                    workdir=workdir
        ):
            try:
                import_applied_spi(
                    repo=repo,
                    spi=srcpkg_information,
                    namespace=namespace,
                    ubuntu_sinfo=source_information,
                )
            except DownloadError:
                # it is non-fatal for a PPA to not have files for older
                # publishes
                pass
    except NoPublicationHistoryException:
        logging.warning("No publication history found for %s in %s.",
            pkgname, ppa
        )
    except:
        logging.error("Unable to import patches-applied to %s", ppa)

    os.chdir(oldcwd)

    repo.garbage_collect()

    return 0


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(description='Update a launchpad git tree based upon '
                              'the state of a PPA archive',
                  epilog='PPA must be specified as ppa:<name>',
                  formatter_class=argparse.ArgumentDefaultsHelpFormatter
                 )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('import-ppa', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('ppa', type=str,
                        help='Name of PPA to update in the git tree')
    parser.add_argument('package', type=str,
                        help='Which package to update in the git tree')
    parser.add_argument('-o', '--lp-owner', type=str,
                        help='Which launchpad user\'s tree to update',
                        default='usd-import-team')
    parser.add_argument('-l', '--lp-user', type=str,
                        help='Specify the Launchpad user to use',
                        default=getpass.getuser())
    parser.add_argument('--dl-cache', type=str,
                        help=('Cache directory for downloads. Default is to '
                              'put downloads in <directory>/.git/%s' %
                              CACHE_PATH
                             ),
                        default=argparse.SUPPRESS)
    parser.add_argument('--no-clean', action='store_true',
                        help='Do not clean the temporary directory')
    parser.add_argument('-d', '--directory', type=str,
                        help='Use git repository at specified location rather '
                             'than a temporary directory (implies --no-clean). '
                             'Will create the local repository if needed.',
                        default=argparse.SUPPRESS
                       )
    parser.add_argument(
        '--skip-orig',
        action='store_true',
        help=argparse.SUPPRESS,
    )
    if not subparsers:
        return parser.parse_args()
    return 'import-ppa - %s' % kwargs['description']

def cli_main(args):
    no_clean = args.no_clean
    try:
        directory = args.directory
        no_clean = True
    except AttributeError:
        directory = None
    try:
        dl_cache = args.dl_cache
    except AttributeError:
        dl_cache = None

    return main(
        args.ppa,
        args.package,
        directory,
        args.lp_owner,
        args.lp_user,
        args.pullfile,
        args.parentfile,
        no_clean,
        dl_cache,
        args.proto,
        args.retries,
        args.retry_backoffs,
        args.skip_orig,
    )
