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
    import_orig,
    import_dsc,
    get_changelog_for_commit,
    dsc_to_tree_hash,
    import_patches_applied_tree,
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

    logging.debug(
        'Found changelog version %s in newly imported tree',
        changelog_version
    )

    head = None
    head_version = None
    if not repo.raw_repo.head_is_unborn:
        head = repo.raw_repo.head
    # check if the version to import has already been imported to
    # this head
    if head is not None:
        head_version, _ = repo.get_changelog_versions_from_treeish(
            str(head.peel().id)
        )

    logging.debug('Head version is %s', head_version)

    unapplied_changelog_parent_commit = None
    applied_changelog_parent_commit = None

    if version_compare(changelog_version, head_version) <= 0:
        logging.warn('Version to import (%s) is not after HEAD '
            'version (%s), history may not make sense.',
            changelog_version, head_version
        )

    # Walk changelog backwards until we find an imported version
    for version in import_tree_versions:
        unapplied_tag_ref = '%s/import/%s' % (namespace, git_dep14_tag(version))
        applied_tag_ref = '%s/applied/%s' % (namespace, git_dep14_tag(version))
        unapplied_changelog_parent_tag = repo.get_tag_reference(unapplied_tag_ref)
        applied_changelog_parent_tag = repo.get_tag_reference(applied_tag_ref)
        if unapplied_changelog_parent_tag is not None:
            # sanity check that version from d/changelog of the
            # tagged parent matches ours
            parent_changelog_version, _ = \
                repo.get_changelog_versions_from_treeish(
                    str(unapplied_changelog_parent_tag.peel(pygit2.Tree).id),
                )
            # if the parent was imported via a parent override
            # itself, assume it is valid without checking its
            # tree's debian/changelog, as it wasn't used
            if (version not in parent_overrides and
                parent_changelog_version != version
            ):
                logging.error('Found a tag corresponding to '
                    'parent version %s, but d/changelog '
                    'version (%s) differs. Will '
                    'orphan commit.',
                    version,
                    parent_changelog_version
                 )
            else:
                unapplied_changelog_parent_commit = str(
                    unapplied_changelog_parent_tag.peel().id
                )
                if applied_changelog_parent_tag:
                    applied_changelog_parent_commit = str(
                        applied_changelog_parent_tag.peel().id
                    )
                logging.debug('Changelog parent (tag) is %s',
                    repo.tag_to_pretty_name(unapplied_changelog_parent_tag)
                )
            break

    dist = derive_source_from_changelog(
        Changelog.from_treeish(repo, unapplied_import_tree_hash),
    )
    import_dsc(
        repo=repo,
        dsc=dsc,
        namespace=namespace,
        version=changelog_version,
        dist=dist,
    )
    try:
        if not skip_orig:
            import_orig(
                repo=repo,
                dsc=dsc,
                namespace=namespace,
                version=changelog_version,
                dist=dist,
            )
    except Exception as e:
        logging.error('Unable to import orig tarball for %s: %s',
                      changelog_version, e)
        raise
        return 1

    msg = (
        b'Import unapplied version %b\n\nImported using git-ubuntu-import.' %
        (changelog_version.encode())
    )

    parents = []

    tag = None
    tag_ref = '%s/import/%s' % (
        namespace,
        git_dep14_tag(changelog_version)
    )
    if repo.get_tag_reference(tag_ref) is None:
        # Not imported before
        tag = tag_ref

    if unapplied_changelog_parent_commit is not None:
        msg += b'\n'
        parents.append(unapplied_changelog_parent_commit)
        msg += b'\nChangelog parent: %b' % unapplied_changelog_parent_commit.encode()

    changelog_entry = get_changelog_for_commit(
        repo=repo,
        tree_hash=unapplied_import_tree_hash,
        changelog_parent_commit=unapplied_changelog_parent_commit,
    )

    msg += b'%b' % changelog_entry
    unapplied_parent_commit = repo.commit_tree_hash(
        unapplied_import_tree_hash,
        parents,
        msg,
        fallback_author=None,
        fallback_date=None,
    )
    if tag is None:
        logging.info('Committed unapplied import of %s as %s',
                          changelog_version, unapplied_parent_commit)
    else:
        logging.debug('Creating tag %s pointing to %s', tag,
                      unapplied_parent_commit
        )
        repo.git_run(['tag', '-a', '-m', 'git-ubuntu import v%s' % VERSION,
                      tag, unapplied_parent_commit
                     ]
        )

    if not skip_applied:
         # Assume no patches to apply
         applied_import_tree_hash = unapplied_import_tree_hash
         for (
             applied_import_tree_hash,
             patch_name,
             patch_desc,
         ) in import_patches_applied_tree(repo, dsc_path):
             # special case for .pc removal
             if patch_name is None:
                 msg = b'%b.' % (patch_desc.encode())
             else:
                 if patch_desc is None:
                     patch_desc = '%s\n\nNo DEP3 Subject or Description header found' % patch_name
                 msg = b'%b\n\nGbp-Pq: %b.' % (patch_desc.encode(), patch_name.encode())
             unapplied_parent_commit = repo.commit_tree_hash(
                 applied_import_tree_hash,
                 [unapplied_parent_commit],
                 msg,
                 fallback_author=None,
                 fallback_date=None,
             )

             logging.debug('Committed patch-application of %s as %s',
                           patch_name, unapplied_parent_commit
                          )

         tag = None
         tag_ref = '%s/applied/%s' % (namespace,
                                      git_dep14_tag(changelog_version))
         if repo.get_tag_reference(tag_ref) is None:
             # Not imported before
             tag = tag_ref

         if tag is None:
             logging.info('Committed applied import of %s as %s',
                 changelog_version,
                 unapplied_parent_commit
             )
         else:
             logging.debug('Creating tag %s pointing to %s', tag,
                 unapplied_parent_commit
             )
             repo.git_run(
                 [
                     'tag',
                     '-a',
                     '-m',
                     'git-ubuntu import v%s' % VERSION,
                     tag,
                     unapplied_parent_commit,
                 ]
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
