import argparse
import glob
import logging
import os
import sys
import tempfile
from gitubuntu.build import derive_source_from_changelog
from gitubuntu.dsc import GitUbuntuDsc
from gitubuntu.git_repository import (
    Changelog,
    GitUbuntuRepository,
    git_dep14_tag,
)
from gitubuntu.run import run, runq
from gitubuntu.version import VERSION
from gitubuntu.importer import (
    parse_parentfile,
    dsc_to_tree_hash,
    import_unapplied_dsc,
    import_applied_dsc,
)
from gitubuntu.versioning import version_compare
try:
    pkg = 'python3-pygit2'
    import pygit2
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


def main(
    directory,
    namespace,
    dsc_path,
    skip_applied,
    skip_orig,
    parentfile,
):
    repo = GitUbuntuRepository(directory)
    if not directory:
        logging.info('Using git repository at %s', repo.local_dir)

    if len(repo.raw_repo.status()) != 0:
        logging.error('Working tree must be clean to continue.')
        run(['git', 'status'], stdout=None)
        return 1

    if os.path.exists(dsc_path):
        dsc_path = os.path.abspath(dsc_path)
    else:
        dsc_dir = tempfile.mkdtemp()

        oldcwd = os.getcwd()
        os.chdir(dsc_dir)

        runq(['dget', '--quiet', '--allow-unauthenticated',
              '--download-only', dsc_path])
        dscs = glob.glob(os.path.join(dsc_dir, '*.dsc'))
        if len(dscs) == 0:
            logging.error('Unable to obtain DSC file.')
            return 1
        if len(dscs) > 1:
            logging.error('Multiple DSCs found in temporary directory.')
            return 1
        dsc_path = os.path.join(dsc_dir, dscs[0])
        os.chdir(oldcwd)
    logging.debug('Importing DSC at local path %s', dsc_path)
    dsc = GitUbuntuDsc(dsc_path)
    if not dsc.verify():
        logging.error(
            'Unable to verify orig tarball specified by DSC %s',
            dsc_path,
        )
        return 1

    pkgname = dsc['Source']

    oldcwd = os.getcwd()
    os.chdir(repo.local_dir)

    repo.clean_repository_state()

    parent_overrides = parse_parentfile(parentfile, pkgname)

    unapplied_import_tree_hash = dsc_to_tree_hash(repo.raw_repo, dsc_path)

    import_tree_versions = repo.get_all_changelog_versions_from_treeish(
        unapplied_import_tree_hash
    )

    changelog_version = import_tree_versions[0]

    parent_overrides = parse_parentfile(parentfile, pkgname)

    import_unapplied_dsc(
        repo=repo,
        version=changelog_version,
        namespace=namespace,
        dist=None,
        dsc_pathname=dsc_path,
        head_name=None,
        skip_orig=skip_orig,
        parent_overrides=parent_overrides,
        fallback_author=None,
        fallback_date=None,
    )

    import_applied_dsc(
        repo=repo,
        version=changelog_version,
        namespace=namespace,
        dist=None,
        dsc_pathname=dsc_path,
        head_name=None,
        allow_applied_failures=False,
        parent_overrides=parent_overrides,
        fallback_author=None,
        fallback_date=None,
    )

    repo.clean_repository_state()

    os.chdir(oldcwd)

    repo.garbage_collect()

    return 0

def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(description='Import a DSC file locally',
                  #usage='%(prog)s [options] -- ...',
                  epilog='Unlike Launchpad imports, local imports '
                         'require specifying a namespace to uniquely '
                         'identify the source of the DSC file. This '
                         'means that if you want to tie history '
                         'together for several DSCs from the same '
                         'source, you must use the same namespace value.',
                  formatter_class=argparse.ArgumentDefaultsHelpFormatter
                 )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('import-local', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('namespace',
                        help='String namespace to use for tagging the imports')
    parser.add_argument('-d', '--directory', type=str,
                        help='Use git repository at specified location rather '
                             'than a temporary directory. '
                             'Will create the local repository if needed.',
                        default=argparse.SUPPRESS
                       )
    parser.add_argument('dsc', type=str,
                        help='Path to or URL of DSC file')
    parser.add_argument('--skip-applied', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument('--skip-orig', action='store_true',
                        help=argparse.SUPPRESS)
    if not subparsers:
        return parser.parse_args()
    return 'import-local - %s' % kwargs['description']

def cli_main(args):
    try:
        directory = args.directory
    except AttributeError:
        directory = None

    return main(
        directory,
        args.namespace,
        args.dsc,
        args.skip_applied,
        args.skip_orig,
        args.parentfile,
    )
