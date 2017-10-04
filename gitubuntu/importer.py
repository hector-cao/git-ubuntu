# Requirements from Barcelona sprint with Ubuntu Server Team:
# Run with "importer-command <package>"
# Needs access to:
# 	Launchpad git push to ~usd-import-team, unless --no-push is
# 	specified
#	Local git cache (maybe optional for a prototype).
# Must be idempotent.
# Must pick up any (zero or more) intermediate uploads since the previous
# import. Use Launchpad publishing history perhaps?
# Import new Debian versions automatically
#	Verification: second changelog entry must match version tag in debian
#	tracking branch.
# Import new Ubuntu versions automatically
#	Verification: second changelog entry must match version tag in current
#	Ubuntu tracking branch, OR match a newer parent version tag in debian
#	tracking branch.
#	Import will use the verified parent as the parent commit.
# If verification fails, then import anyway, but log and use an orphan commit.
#
# Results in a set of branches (git heads):
#    - One per distribution/series/pocket
#      + note in LP web UI that series is called target
#    - For a given import, the parent(s) of that commit are:
#       + the previous published version in distribution/series/pocket
#       + the last imported version from debian/changelog

import argparse
import atexit
import functools
import getpass
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
import tempfile
import time
from gitubuntu.__main__ import top_level_defaults
from gitubuntu.cache import CACHE_PATH
from gitubuntu.dsc import (
    GitUbuntuDsc,
    GitUbuntuDscError,
)
from gitubuntu.git_repository import (
    GitUbuntuRepository,
    GitUbuntuRepositoryFetchError,
    orphan_tag,
    applied_tag,
    import_tag,
    upstream_tag,
    PristineTarError,
    is_dir_3_0_quilt,
)
from gitubuntu.run import decode_binary, run, runq
from gitubuntu.source_information import (
    GitUbuntuSourceInformation,
    NoPublicationHistoryException,
    SourceExtractionException,
    launchpad_login_auth,
)
from gitubuntu.version import VERSION
from gitubuntu.versioning import version_compare
try:
    pkg = 'python3-pygit2'
    import pygit2
    pkg = 'python3-lazr.restfulclient'
    from lazr.restfulclient.errors import NotFound, PreconditionFailed
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


class GitUbuntuImportError(Exception):
    pass


class GitUbuntuImportOrigError(GitUbuntuImportError):
    pass


class ParentOverrideError(GitUbuntuImportError):
    pass


def dsc_to_tree_hash(repo, dsc_path):
    '''Convert a dsc file into a git tree in the given repo

    repo: GitUbuntuRepository object
    dsc_path: string path to dsc file

    Returns: tree hash as a hex string
    '''
    with tempfile.TemporaryDirectory() as temp_dir:
        # dpkg-source -x <dsc> <output_dir> requires output_dir to not
        # exist. So we use temp_dir to contain the real output_dir, which
        # we call "x". We store the whole path, including the "x", in
        # extracted_dir.

        extracted_dir = os.path.join(temp_dir, 'x')
        run(
            [
                'dpkg-source',
                '-x',
                '--skip-patches',
                dsc_path,
                extracted_dir,  # this is <temp_dir>/x
            ]
        )

        if not os.path.exists(extracted_dir):
            logging.error("No source extracted?")
            raise SourceExtractionException(
                "Failed to find an extracted directory from "
                "dpkg-source -x"
            )

        return repo.dir_to_tree(extracted_dir)


def cleanup(no_clean, local_dir):
    '''Remove a local directory, conditionally

    no_clean: if True, do not remove @local_dir and print a message instead
    local_dir: directory to remove
    '''
    if not no_clean:
        shutil.rmtree(local_dir)
    else:
        logging.info('Leaving %s as directed' % local_dir)


# XXX: need a namedtuple to hold common arguments
def main(
    pkgname,
    owner,
    no_clean,
    no_fetch,
    no_push,
    fixup_devel,
    active_series_only,
    skip_orig,
    skip_applied,
    reimport,
    allow_applied_failures,
    directory=None,
    dl_cache=None,
    user=None,
    proto=top_level_defaults.proto,
    pullfile=top_level_defaults.pullfile,
    parentfile=top_level_defaults.parentfile,
    retries=top_level_defaults.retries,
    retry_backoffs=top_level_defaults.retry_backoffs,
):
    """Main entry point to the importer

    Arguments:
    @pkgname: string name of source package
    @owner: string owner of repository
    @no_clean: if True, do not delete the local directory
    @no_fetch: if True, do not fetch the target repository before
    importing
    @no_push: if True, do not push to the target repository
    @fixup_devel: if True, attempt to fixup the devel branches
    @active_series_only: if True, only import active series
    @skip_orig: if True, do not attempt to use gbp to import orig
    tarballs
    @skip_applied: if True, do not attempt to import patches-applied
    publishes
    @reimport: if True, import the source package from scratch and
    delete/recreate the target repository.
    @allow_import_failures: if True, and patches fail to apply for any
    publish, that patches-applied import will be skipped rather than an
    error
    @directory: string path for local repository
    @user: string user to authenticate to Launchpad as
    @proto: string protocol to use (one of 'http', 'https', 'git')
    @dl_cache: string path where downloaded files should be cached
    @pullfile: string path to file specifying pull overrides
    @parentfile: string path to file specifying parent overrides
    @retries: integer number of download retries to attempt
    @retry_backoffs: list of backoff durations to use between retries

    If directory is None, a temporary directory is created and used.

    If user is None, value of `git config gitubuntu.lpuser` will be
    used.

    If dl_cache is None, CACHE_PATH in the local repository will be
    used.

    Returns 0 on successful import (which includes non-fatal failures);
    1 otherwise.
    """
    if owner == 'usd-import-team':
        namespace = 'importer'
    else:
        namespace = owner

    logging.info('Ubuntu Server Team importer v%s' % VERSION)

    repo = GitUbuntuRepository(directory, user, proto)
    if not directory:
        logging.info('Using git repository at %s', repo.local_dir)

    atexit.register(cleanup, no_clean, repo.local_dir)

    repo.add_base_remotes(pkgname, repo_owner=owner)
    if not no_fetch and not reimport:
        try:
            repo.fetch_base_remotes()
        except GitUbuntuRepositoryFetchError:
            pass

    if not no_fetch:
        repo.delete_branches_in_namespace(namespace)
        repo.delete_tags_in_namespace(namespace)
        repo.copy_base_references(namespace)

    if not no_fetch and not reimport:
        try:
            repo.fetch_remote_refspecs('pkg',
                refspecs=['refs/tags/*:refs/tags/%s/*' % namespace],
            )
        except GitUbuntuRepositoryFetchError:
            pass

    if reimport:
        if no_fetch:
            logging.warning(
                "--reimport specified with --no-fetch. Upload "
                "tags would not be incorporated into the new import "
                "and would be lost forever. This is not currently "
                "supported and --no-fetch will be ignored for upload "
                "tags."
            )
        try:
            repo.fetch_remote_refspecs('pkg',
                refspecs=['refs/tags/upload/*:refs/tags/%s/upload/*' % namespace],
            )
        except GitUbuntuRepositoryFetchError:
            pass

    repo.ensure_importer_branches_exist(namespace)

    debian_sinfo = GitUbuntuSourceInformation(
        'debian',
        pkgname,
        os.path.abspath(pullfile),
        retries,
        retry_backoffs,
    )

    ubuntu_sinfo = GitUbuntuSourceInformation(
        'ubuntu',
        pkgname,
        os.path.abspath(pullfile),
        retries,
        retry_backoffs,
    )

    debian_head_versions = (
        repo.get_heads_and_versions('debian', namespace)
    )
    for head_name in sorted(debian_head_versions):
        _, _, pretty_head_name = head_name.partition('%s/' % namespace)
        logging.debug('Last imported %s version is %s',
            pretty_head_name,
            debian_head_versions[head_name]['version']
        )

    ubuntu_head_versions = (
        repo.get_heads_and_versions('ubuntu', namespace)
    )
    for head_name in sorted(ubuntu_head_versions):
        _, _, pretty_head_name = head_name.partition('%s/' % namespace)
        logging.debug('Last imported %s version is %s',
            pretty_head_name,
            ubuntu_head_versions[head_name]['version']
        )

    if not skip_applied:
        applied_debian_head_versions = (
            repo.get_heads_and_versions(
                'applied/debian', namespace
            )
        )
        for head_name in sorted(applied_debian_head_versions):
            _, _, pretty_head_name = head_name.partition(
                '%s/' % namespace
            )
            logging.debug('Last applied %s version is %s',
                pretty_head_name,
                applied_debian_head_versions[head_name]['version']
            )

        applied_ubuntu_head_versions = (
            repo.get_heads_and_versions(
                'applied/ubuntu', namespace
            )
        )
        for head_name in sorted(applied_ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition(
                '%s/' % namespace
            )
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

    # now sets a global _PARENT_OVERRIDES
    parse_parentfile(parentfile, pkgname)

    only_debian, history_found = import_publishes(
        repo=repo,
        pkgname=pkgname,
        namespace=namespace,
        patches_applied=False,
        debian_head_versions=debian_head_versions,
        ubuntu_head_versions=ubuntu_head_versions,
        debian_sinfo=debian_sinfo,
        ubuntu_sinfo=ubuntu_sinfo,
        active_series_only=active_series_only,
        workdir=workdir,
        fixup_devel=fixup_devel,
        skip_orig=skip_orig,
        allow_applied_failures=allow_applied_failures,
    )

    if not history_found:
        logging.error("No publication history for '%s' in debian or ubuntu. "
                      "Wrong source package name?", pkgname)
        return 1

    if not skip_applied:
        import_publishes(
            repo=repo,
            pkgname=pkgname,
            namespace=namespace,
            patches_applied=True,
            debian_head_versions=applied_debian_head_versions,
            ubuntu_head_versions=applied_ubuntu_head_versions,
            debian_sinfo=debian_sinfo,
            ubuntu_sinfo=ubuntu_sinfo,
            active_series_only=active_series_only,
            workdir=workdir,
            fixup_devel=fixup_devel,
            skip_orig=skip_orig,
            allow_applied_failures=allow_applied_failures,
        )

    os.chdir(oldcwd)

    repo.garbage_collect()

    if no_push:
        logging.info('Not pushing to remote as specified')
    else:
        lp = launchpad_login_auth()
        repo_path = '~%s/ubuntu/+source/%s/+git/%s' % (
            owner,
            pkgname,
            pkgname,
        )
        lp_git_repo = lp.git_repositories.getByPath(path=repo_path)
        if reimport:
            if not lp_git_repo.canBeDeleted():
               logging.warning(
                   "There are linked MPs to the pkg repository, "
                   "which will be deleted:"
               )
               for mp in lp_git_repo.landing_candidates:
                   logging.warning(
                       "Adding comment to %s indicating reimport",
                       mp.web_link
                   )
                   mp.createComment(
                       content="%s has been reimported and this MP "
                           "must be manually resubmitted." %
                           pkgname,
                       subject="%s has been reimported" % pkgname,
                   )
                   # repo deletion will delete the MP, but hopefully
                   # the above comment will be sufficient to explain
                   # why
            lp_git_repo.lp_delete()

        repo.git_run([
            'push', '--atomic', 'pkg',
            'refs/heads/%s/*:refs/heads/*' % namespace,
            'refs/tags/%s/*:refs/tags/*' % namespace,
        ])
        # update our reference
        lp_git_repo = lp.git_repositories.getByPath(path=repo_path)
        for i in range(retries):
            try:
                if only_debian:
                    lp_git_repo.default_branch = 'refs/heads/debian/sid'
                else:
                    lp_git_repo.default_branch = 'refs/heads/ubuntu/devel'
                lp_git_repo.lp_save()
                break
            except (NotFound, PreconditionFailed) as e:
                time.sleep(retry_backoffs[i])
                lp_git_repo.lp_refresh()

    return 0


def get_changelog_for_commit(
    repo,
    tree_hash,
    publish_parent_commit,
    changelog_parent_commit,
):
    """Extract changes to debian/changelog in this publish

    LP: #1633114 -- favor the changelog parent's diff
    """
    raw_clog_entry = b''
    if changelog_parent_commit is not None:
        cmd = ['diff-tree', '-p', changelog_parent_commit,
               tree_hash, '--', 'debian/changelog']
        raw_clog_entry, _ = repo.git_run(cmd, decode=False)
    elif publish_parent_commit is not None:
        cmd = ['diff-tree', '-p', publish_parent_commit,
                tree_hash, '--', 'debian/changelog']
        raw_clog_entry, _ = repo.git_run(cmd, decode=False)

    changelog_entry = b''
    changelog_entry_found = False
    i = 0
    for line in raw_clog_entry.split(b'\n'):
        # skip the header lines
        if i < 4:
            i += 1
            continue
        if not line.startswith(b'+'):
            # in case there are stray changelog changes, just take
            # the first complete section of changelog additions
            if changelog_entry_found:
                break
            continue
        line = re.sub(b'^[+]', b'', line)
        if not line.startswith(b'  '):
            continue
        if not changelog_entry_found:
            changelog_entry = b'\n\nNew changelog entries:\n'
        changelog_entry += line + b'\n'
        changelog_entry_found = True
    return changelog_entry

def _commit_import(repo, spi, tree_hash, namespace,
    publish_parent_commit,
    changelog_parent_commit, upload_parent_commit,
    unapplied_parent_commit
):
    """Commit a tree object into the repository with the specified
    parents

    The importer algorithm works by 'staging' the import of a
    publication as a tree, then using that tree to determine the
    appropriate parents from the publishing history and
    debian/changelog.

    Arguments:
    spi - A SourcePackageInformation instance for this publish
    tree_hash - SHA1 from git-dsc-commit --tree-only of this publish
    publish_parent_commit = SHA1 of publishing parent
    changelog_parent_commit = SHA1 of changelog parent
    upload_parent_commit = SHA1 of upload parent
    unapplied_parent_commit = SHA1 of unapplied-patches import parent
    """
    tag = None

    if unapplied_parent_commit:
        import_type = 'patches-applied'
        target_head_name = spi.applied_head_name(namespace)
        if repo.get_applied_tag(spi.version, namespace) is None:
            # Not imported before
            tag = applied_tag(spi.version, namespace)
    else:
        import_type = 'patches-unapplied'
        target_head_name = spi.head_name(namespace)
        if repo.get_import_tag(spi.version, namespace) is None:
            # Not imported before
            tag = import_tag(spi.version, namespace)

    # Do not show importer/ namespace to user
    _, _, pretty_head_name = target_head_name.partition('%s/' % namespace)

    changelog_entry = get_changelog_for_commit(
        repo,
        tree_hash,
        publish_parent_commit,
        changelog_parent_commit
    )
    msg = (b'Import %s version %b to %b\n\nImported using git-ubuntu import.' %
           (import_type.encode(), spi.version.encode(), pretty_head_name.encode())
          )

    parents = []

    if publish_parent_commit is None and \
        changelog_parent_commit is None and \
        upload_parent_commit is None and \
        unapplied_parent_commit is None and \
        target_head_name in repo.local_branch_names:
        # No parents and not creating a new branch
        tag = orphan_tag(spi.version, namespace)
    else:
        msg += b'\n'

    if publish_parent_commit is not None:
        parents.append(publish_parent_commit)
        msg += b'\nPublish parent: %b' % publish_parent_commit.encode()
    if changelog_parent_commit is not None:
        parents.append(changelog_parent_commit)
        msg += b'\nChangelog parent: %b' % changelog_parent_commit.encode()
    if upload_parent_commit is not None:
        parents.append(upload_parent_commit)
        msg += b'\nUpload parent: %b' % upload_parent_commit.encode()
    if unapplied_parent_commit is not None:
        parents.append(unapplied_parent_commit)
        msg += b'\nUnapplied parent: %b' % unapplied_parent_commit.encode()

    msg += b'%b' % changelog_entry

    commit_hash = repo.commit_tree_hash(
        tree_hash,
        parents,
        msg,
        environment_spi=spi
    )

    repo.update_head_to_commit(target_head_name, commit_hash)

    logging.debug('Committed %s import of %s as %s in %s',
                 import_type, spi.version, commit_hash, pretty_head_name
                )

    if tag is not None:
        # should be annotated to use create_tag API
        logging.debug('Creating tag %s pointing to %s', tag, commit_hash)
        repo.git_run(['tag', '-a', '-m', 'git-ubuntu import v%s' % VERSION,
                      tag, commit_hash
                     ]
                    )

def commit_unapplied_patches_import(
    repo,
    spi,
    import_tree_hash,
    namespace,
    publish_parent_commit,
    changelog_parent_commit,
    upload_parent_commit,
):
    _commit_import(
        repo,
        spi,
        import_tree_hash,
        namespace,
        publish_parent_commit,
        changelog_parent_commit,
        upload_parent_commit,
        # unapplied trees do not have a distinct unapplied parent
        None,
    )

def commit_applied_patches_import(
    repo,
    spi,
    import_tree_hash,
    namespace,
    publish_parent_commit,
    changelog_parent_commit,
    unapplied_parent_commit
):
    _commit_import(
        repo,
        spi,
        import_tree_hash,
        namespace,
        publish_parent_commit,
        changelog_parent_commit,
        # uploads will be unapplied trees currently, so applied trees
        # can not have them as direct parents
        None,
        unapplied_parent_commit,
    )

def import_dsc(repo, dsc, namespace, version, dist):
    """Imports the dsc file to importer/{debian,ubuntu}/dsc

    Arguments:
    spi - A GitUbuntuSourcePackageInformation instance
    """

    # Add DSC file to the appropriate branch
    runq(['git', 'checkout', '%s/importer/%s/dsc' % (namespace, dist)], env=repo.env)
    # It is possible the same-named DSC is published multiple times
    # with different contents, e.g. on epoch bumps
    local_dir = os.path.join(repo.local_dir, version)
    os.makedirs(local_dir, exist_ok=True)
    shutil.copy(dsc.dsc_path, local_dir)
    repo.git_run(['add', repo.local_dir])
    try:
        # Anything to commit? (this will be 0 if, for instance, the
        # same dsc is being imported again)
        runq(['git', 'diff', '--exit-code', 'HEAD'], env=repo.env)
    except:
        repo.git_run(['commit', '-m', 'DSC file for %s' % version])

    repo.clean_repository_state()

def orig_imported(repo, orig_tarball_paths, namespace, dist):
    """Determines if a list of paths to tarballs have already been imported to @dist

    Assumes that the pristine-tar branch exists
    """
    try:
        return repo.verify_pristine_tar(
            orig_tarball_paths,
            dist,
            namespace,
        )
    except PristineTarError as e:
        raise GitUbuntuImportOrigError from e

def import_orig(repo, dsc, namespace, version, dist):
    """Imports the orig-tarball using gbp import-org --pristine-tar

    Arguments:
    repo - A GitUbuntuRepository object
    dsc - a GitUbuntuDsc object
    namespace - string namespace to search for tags, etc.
    version - the string package version
    dist - the string distribution, either 'ubuntu' or 'debian'
    """
    try:
        orig_tarball_path = dsc.orig_tarball_path
    except GitUbuntuDscError as e:
        raise GitUbuntuImportOrigError(
            'Unable to import orig tarball in DSC for version %s' % version
        ) from e

    if orig_tarball_path is None:
        # native packages only have a .tar.*
        native_re = re.compile(r'.*\.tar\.[^.]+$')
        for entry in dsc['Files']:
            if native_re.match(entry['name']):
                return
        raise GitUbuntuImportOrigError('No orig tarball in '
            'DSC for version %s.' % version
        )

    try:
        orig_component_paths = dsc.component_tarball_paths
    except GitUbuntuDscError as e:
        raise GitUbuntuImportOrigError(
            'Unable to import component tarballs in DSC for version '
            '%s' % version
        ) from e

    orig_paths = [orig_tarball_path] + list(orig_component_paths.values())
    if (not orig_tarball_path or
        orig_imported(repo, orig_paths, namespace, dist)
    ):
        return
    if not all(map(os.path.exists, orig_paths)):
        raise GitUbuntuImportOrigError('Unable to find tarball: '
            '%s' % [p for p in orig_paths if not os.path.exists(p)])

    try:
        with repo.pristine_tar_branches(dist, namespace):
            oldcwd = os.getcwd()
            # gbp does not support running from arbitrary git trees or
            # working directories
            # https://github.com/agx/git-buildpackage/pull/16
            os.chdir(repo.local_dir)

            ext = os.path.splitext(dsc.orig_tarball_path)[1]

            # make this non-fatal if upstream already exist as tagged?
            cmd = ['gbp', 'import-orig', '--no-merge',
                 '--upstream-branch', 'do-not-push',
                 '--pristine-tar', '--no-interactive',
                 '--no-symlink-orig',
                 '--upstream-tag=%s/upstream/%s/%%(version)s%s' %
                     (namespace, dist, ext)]
            cmd.extend(map(lambda x: '--component=%s' % x,
                list(orig_component_paths.keys()))
            )
            cmd.extend([orig_tarball_path,])
            run(cmd, env=repo.env)
    except CalledProcessError as e:
        raise GitUbuntuImportOrigError(
            'Unable to import tarballs: %s' % orig_paths
        ) from e
    finally:
        os.chdir(oldcwd)

        repo.clean_repository_state()

def import_patches_unapplied_tree(repo, dsc_pathname):
    """Imports the patches-unapplied source package and writes the
    corresponding working tree for a given srcpkg

    Arguments:
    dsc_pathname - A string path to a DSC file
    """

    import_tree_hash = dsc_to_tree_hash(repo, dsc_pathname)
    repo.clean_repository_state()

    return import_tree_hash

def import_patches_applied_tree(repo, dsc_pathname):
    """Imports the patches-applied source package and writes the
    corresponding working tree for a given srcpkg, patch by patch

    Arguments:
    dsc_pathname - A string path to a DSC file
    """
    oldcwd = os.getcwd()

    extract_dir = tempfile.mkdtemp()
    os.chdir(extract_dir)

    run(['dpkg-source', '-x',
         '--skip-patches',
         os.path.join(oldcwd, dsc_pathname)
        ]
       )

    extracted_dir = None
    for path in os.listdir(extract_dir):
        if os.path.isdir(path):
            extracted_dir = os.path.join(extract_dir, path)
            break
    if extracted_dir is None:
        logging.exception('No source extracted?')
        raise SourceExtractionException("Failed to find an extracted "
                                        "directory from dpkg-source -x")

    if os.path.isdir(os.path.join(extracted_dir, '.pc')):
        repo.git_run(
            ['--work-tree', extracted_dir, 'add', '-f', '-A']
        )
        repo.git_run(
            ['--work-tree', extracted_dir, 'rm', '-r', '-f', '.pc']
        )
        import_tree_hash, _ = repo.git_run(
            ['--work-tree', extracted_dir, 'write-tree']
        )
        yield (
            import_tree_hash,
            None,
            'Remove .pc directory from source package',
        )

    try:
        if not is_dir_3_0_quilt(extracted_dir):
            raise StopIteration()

        while True:
            try:
                os.chdir(extracted_dir)
                run(['quilt', 'push'], verbose_on_failure=False,)
                patch_name, _ = run(['quilt', 'top'])
                header, _  = run(['quilt', 'header'])
                patch_desc = None
                for regex in (r'Subject:\s*(.*?)$',
                              r'Description:\s*(.*?)$'
                             ):
                    try:
                        m = re.search(regex, header, re.MULTILINE)
                        patch_desc = m.group(1)
                    except AttributeError:
                        pass
                if patch_desc is None:
                    logging.debug('Unable to find Subject or Description '
                        'in %s' % patch_name
                    )
                repo.git_run([
                    '--work-tree',
                    extracted_dir,
                    'add',
                    '-f',
                    '-A',
                ])
                repo.git_run([
                    '--work-tree',
                    extracted_dir,
                    'reset',
                    'HEAD',
                    '--',
                    '.pc',
                ])
                import_tree_hash, _ = repo.git_run(
                    ['--work-tree', extracted_dir, 'write-tree']
                )

                yield (import_tree_hash, patch_name, patch_desc)
            except CalledProcessError as e:
                # quilt returns 2 when done pushing
                if e.returncode != 2:
                    raise
                raise StopIteration()
    finally:
        os.chdir(oldcwd)
        shutil.rmtree(extract_dir)
        repo.clean_repository_state()

_PARENT_OVERRIDES = None
def parse_parentfile(parentfile, pkgname):
    """Extract parent overrides from a file

    The parent overrides file specifies parent-child relationship(s),
    where the importer may not be able to determine them automatically.
    The format of the file is:
    <pkgname> <child version> <publish parent version> <changelog parent version>
    with one override per line.

    <child version> is the published version to which this override
    applies.

    The <publish parent version> is the prior version published in the
    same series/pocket, or the immediately preceding series/pocket, if
    this is the first publish in a series/pocket.

    The <changelog parent version> is the prior version in the
    child publish's debian/changelog.

    Keyword Arguments:
    parentfile -- Path to parent overrides file
    """
    global _PARENT_OVERRIDES
    if _PARENT_OVERRIDES:
        return
    _PARENT_OVERRIDES = dict()
    try:
        with open(parentfile) as f:
            for line in f:
                if line.startswith('#'):
                    continue
                m = re.match(
                    r'(?P<pkgname>\S*)\s*(?P<childversion>\S*)\s*(?P<parent1version>\S*)\s*(?P<parent2version>\S*)',
                    line
                    )
                if m is None:
                    continue
                if m.group('pkgname') != pkgname:
                    continue
                _PARENT_OVERRIDES[m.group('childversion')] = {
                    'publish_parent':m.group('parent1version'),
                    'changelog_parent':m.group('parent2version')
                    }
    except FileNotFoundError:
        pass

def override_parents(repo, spi, namespace):
    unapplied_publish_parent_commit = None
    unapplied_changelog_parent_commit = None
    applied_publish_parent_commit = None
    applied_changelog_parent_commit = None

    unapplied_publish_parent_tag = repo.get_import_tag(
        _PARENT_OVERRIDES[spi.version]['publish_parent'],
        namespace
    )
    applied_publish_parent_tag = repo.get_applied_tag(
        _PARENT_OVERRIDES[spi.version]['publish_parent'],
        namespace
    )
    if unapplied_publish_parent_tag is not None:
        # sanity check that version from d/changelog of the
        # tagged commit matches ours
        parent_publish_version, _ = \
            repo.get_changelog_versions_from_treeish(
                str(unapplied_publish_parent_tag.peel().id),
                                                    )
        if parent_publish_version != _PARENT_OVERRIDES[spi.version]['publish_parent']:
            logging.error('Found a tag corresponding to publish parent '
                'override version %s, but d/changelog version (%s) '
                'differs. Will orphan commit.',
                _PARENT_OVERRIDES[spi.version]['publish_parent'],
                parent_publish_version
            )
        else:
            unapplied_publish_parent_commit = str(unapplied_publish_parent_tag.peel().id)
            if applied_publish_parent_tag is not None:
                applied_publish_parent_commit = str(applied_publish_parent_tag.peel().id)
            logging.debug('Overriding publish parent (tag) to %s',
                repo.tag_to_pretty_name(unapplied_publish_parent_tag)
            )
    else:
        if _PARENT_OVERRIDES[spi.version]['publish_parent'] == '-':
            logging.debug('Not setting publish parent as '
                         'specified in override file.'
                        )
        else:
            raise ParentOverrideError(
                "Specified publish parent override (%s) for version (%s) "
                "not found in tags. Unable to proceed." % (
                    _PARENT_OVERRIDES[spi.version]['publish_parent'],
                    spi.version
                )
            )

    unapplied_changelog_parent_tag = repo.get_import_tag(
        _PARENT_OVERRIDES[spi.version]['changelog_parent'],
        namespace
    )
    applied_changelog_parent_tag = repo.get_applied_tag(
        _PARENT_OVERRIDES[spi.version]['changelog_parent'],
        namespace
    )
    if unapplied_changelog_parent_tag is not None:
        # sanity check that version from d/changelog of the
        # tagged commit matches ours
        parent_changelog_version, _ = repo.get_changelog_versions_from_treeish(
            str(unapplied_changelog_parent_tag.peel().id),
        )
        if parent_changelog_version != _PARENT_OVERRIDES[spi.version]['changelog_parent']:
            logging.error('Found a tag corresponding to '
                          'changelog parent override '
                          'version %s, but d/changelog '
                          'version (%s) differs. Will '
                          'orphan commit.' % (
                          _PARENT_OVERRIDES[spi.version]['changelog_parent'],
                          parent_changelog_version
                          )
                         )
        else:
            unapplied_changelog_parent_commit = str(unapplied_changelog_parent_tag.peel().id)
            if applied_changelog_parent_tag is not None:
                applied_changelog_parent_commit = str(applied_changelog_parent_tag.peel().id)
            logging.debug('Overriding changelog parent (tag) to %s',
                repo.tag_to_pretty_name(unapplied_changelog_parent_tag)
            )
    else:
        if _PARENT_OVERRIDES[spi.version]['changelog_parent'] == '-':
            logging.debug('Not setting changelog parent as specified '
                'in override file.'
            )
        else:
            raise ParentOverrideError(
                "Specified changelog parent override (%s) for version "
                "(%s) not found in tags. Unable to proceed." % (
                    _PARENT_OVERRIDES[spi.version]['changelog_parent'],
                    spi.version,
                )
            )
    return (
        unapplied_publish_parent_commit,
        unapplied_changelog_parent_commit,
        applied_publish_parent_commit,
        applied_changelog_parent_commit,
    )

def _update_devel_branches(
    repo,
    namespace,
    pkgname,
    ubuntu_sinfo,
    spi=None,
):
    if spi:
        # we do not maintain -devel pointers for debian
        if str(spi.distribution.name.lower()) != "ubuntu":
            return
        for devel_head in (
            '%s/ubuntu/%s-devel' % (namespace, spi.series.name.lower()),
            '%s/ubuntu/devel' % namespace
                          ):
            try:
                devel_head_hash = repo.head_to_commit(devel_head)
                devel_head_version, _ = repo.get_changelog_versions_from_treeish(devel_head_hash)
            except AttributeError:
                devel_head_version = None
            if version_compare(spi.version, devel_head_version) <= 0:
                return
            logging.debug("Updating %s to %s" % (devel_head,
                                                 spi.head_name(namespace)))
            repo.merge_commit_to_devel_head(
                namespace,
                devel_head,
                repo.head_to_commit(spi.head_name(namespace)),
                environment_spi=spi,
            )
    else:
        ubuntu_head_versions = repo.get_heads_and_versions(
            'ubuntu',
            namespace,
        )
        devel_hash = None
        devel_name = None
        for rel in ubuntu_sinfo.active_series_name_list:
            series_devel_hash = None
            series_devel_name = None
            series_devel_version = None
            # Find highest version publish in these pockets
            for suff in ("-proposed", "-updates", "-security", ""):
                name = "%s/ubuntu/%s%s" % (namespace, rel, suff)
                if name in ubuntu_head_versions and version_compare(
                    ubuntu_head_versions[name]['version'],
                    series_devel_version
                ) > 0:
                    series_devel_name = name
                    series_devel_version = ubuntu_head_versions[name]['version']
                    series_devel_hash = str(ubuntu_head_versions[name]['head'].peel().id)
            if series_devel_hash:
                if not devel_hash:
                    devel_hash = series_devel_hash
                    devel_name = series_devel_name
                logging.debug("Updating %s/ubuntu/%s-devel branch to '%s' (%s)",
                              namespace, rel, series_devel_name, series_devel_hash)
                repo.merge_commit_to_devel_head(namespace,
                    "%s/ubuntu/%s-devel" % (namespace, rel), series_devel_hash)
        if devel_hash is None:
            logging.warn("Package '%s' does not appear to have been published "
                         "in Ubuntu.  No %s/ubuntu/devel branch created.",
                         pkgname, namespace)
        else:
            logging.debug("Setting %s/ubuntu/devel branch to '%s' (%s)",
                          namespace, devel_name, devel_hash)
            repo.merge_commit_to_devel_head(
                namespace, "%s/ubuntu/devel" % namespace, devel_hash
            )

def update_devel_branches(
    repo,
    namespace,
    pkgname,
    ubuntu_sinfo,
    spi=None,
):
    _update_devel_branches(
        repo=repo,
        namespace=namespace,
        pkgname=pkgname,
        ubuntu_sinfo=ubuntu_sinfo,
        spi=spi,
    )

def update_applied_devel_branches(
    repo,
    namespace,
    pkgname,
    ubuntu_sinfo,
    spi=None,
):
    _update_devel_branches(
        repo=repo,
        namespace='%s/applied' % namespace,
        pkgname=pkgname,
        ubuntu_sinfo=ubuntu_sinfo,
        spi=spi,
    )

# imports a package based upon source package information
def import_unapplied_spi(repo, spi, namespace, skip_orig, ubuntu_sinfo):
    """Imports a source package from Launchpad into the git
    repository

    Arguments:
    spi - a SourcePackageInformation instance
    """
    pretty_head_name = spi.pretty_head_name

    logging.info('Importing patches-unapplied %s to %s',
        spi.version, pretty_head_name
    )
    unapplied_tip_head = repo.get_head_by_name(spi.head_name(namespace))

    spi.pull()

    repo.clean_repository_state()

    import_dsc(
        repo,
        GitUbuntuDsc(spi.dsc_pathname),
        namespace,
        str(spi.version),
        spi.distribution.name.lower(),
    )
    if not skip_orig:
        try:
            import_orig(
                repo,
                GitUbuntuDsc(spi.dsc_pathname),
                namespace,
                str(spi.version),
                spi.distribution.name.lower(),
            )
        except GitUbuntuImportOrigError as e:
            logging.warning(
                "Unable to pristine-tar import orig tarball for %s",
                str(spi.version),
            )

    unapplied_import_tree_hash = import_patches_unapplied_tree(
        repo,
        spi.dsc_pathname
    )
    logging.debug(
        "Imported patches-unapplied version %s as tree %s",
        spi.version,
        unapplied_import_tree_hash
    )

    import_tree_versions = repo.get_all_changelog_versions_from_treeish(
        unapplied_import_tree_hash
    )
    changelog_version = import_tree_versions[0]

    logging.debug(
        "Found changelog version %s in newly imported tree" %
        changelog_version
    )

    # sanity check on spph and d/changelog agreeing on the latest version
    if spi.version not in _PARENT_OVERRIDES:
        assert spi.version == changelog_version, (
            'source pkg version: {} != changelog version: {}'.format(
                spi.version, changelog_version))

    unapplied_tip_version = None
    # check if the version to import has already been imported to
    # this head
    if unapplied_tip_head is not None:
        if repo.treeishs_identical(
            unapplied_import_tree_hash, str(unapplied_tip_head.peel().id)
        ):
            logging.warn('%s is identical to %s',
                         pretty_head_name, spi.version
                        )
            return
        unapplied_tip_version, _ = repo.get_changelog_versions_from_treeish(
                             str(unapplied_tip_head.peel().id),
                                                                 )

    logging.debug('Tip version is %s', unapplied_tip_version)

    unapplied_publish_parent_commit = None
    unapplied_changelog_parent_commit = None
    upload_parent_commit = None
    unapplied_parent_commit = None

    if spi.version in _PARENT_OVERRIDES:
        logging.debug(
            '%s is specified in the parent override file.',
            spi.version
        )

        try:
            (
                unapplied_publish_parent_commit,
                unapplied_changelog_parent_commit,
                _,
                _
            ) = override_parents(repo, spi, namespace)
        except ParentOverrideError as e:
            logging.error("%s" % e)
            return 1
    else:
        # Get parent from publishing history (which is the last
        # published version in the corresponding series)
        try:
            unapplied_publish_parent_commit = str(unapplied_tip_head.peel().id)
        except AttributeError:
            try:
                unapplied_publish_parent_head = repo.get_head_by_name(spi.parent_head_name(namespace))
                unapplied_publish_parent_commit = str(unapplied_publish_parent_head.peel().id)
            except AttributeError:
                pass

        if version_compare(str(spi.version), unapplied_tip_version) <= 0:
            logging.warn('Version to import (%s) is not after %s tip (%s)',
                         spi.version, pretty_head_name, unapplied_tip_version
                        )

        # Walk changelog backwards until we find an imported version
        for version in import_tree_versions:
            unapplied_changelog_parent_tag = repo.get_import_tag(version, namespace)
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
                if (version not in _PARENT_OVERRIDES and
                    parent_changelog_version != version
                   ):
                    logging.error('Found a tag corresponding to '
                                  'parent version %s, but d/changelog '
                                  'version (%s) differs. Will '
                                  'orphan commit.' % (
                                  version,
                                  parent_changelog_version
                                  )
                                 )
                else:
                    unapplied_changelog_parent_commit = str(unapplied_changelog_parent_tag.peel().id)
                    logging.debug('Changelog parent (tag) is %s',
                        repo.tag_to_pretty_name(unapplied_changelog_parent_tag)
                                )
                break

    # If the two parents are tree-identical, then favor publication
    # history. This deals with copy-forwards between series and with
    # syncs.
    if repo.treeishs_identical(unapplied_publish_parent_commit, unapplied_changelog_parent_commit):
        unapplied_changelog_parent_commit = None

    # check if the version to import has already been uploaded to
    # this head -- we leverage the above code to perform a 'dry-run'
    # of the import tree, to obtain the (up to) two parents
    upload_tag = repo.get_upload_tag(spi.version, namespace)
    import_tag = repo.get_import_tag(spi.version, namespace)
    if upload_tag and not import_tag:
        if str(upload_tag.peel().tree.id) != unapplied_import_tree_hash:
            logging.warn('Found upload tag %s, '
                         'but the corresponding tree '
                         'does not match the published '
                         'version. Will import %s as '
                         'normal, ignoring the upload tag.',
                         repo.tag_to_pretty_name(upload_tag),
                         spi.version
                        )
        else:
            upload_parent_commit = str(upload_tag.peel().id)
            if unapplied_publish_parent_commit is not None:
                try:
                    repo.git_run(
                        [
                            'merge-base',
                            '--is-ancestor',
                            unapplied_publish_parent_commit,
                            upload_parent_commit,
                        ],
                        verbose_on_failure=False,
                    )
                    unapplied_publish_parent_commit = None
                except CalledProcessError as e:
                    if e.returncode != 1:
                        raise

            if unapplied_changelog_parent_commit is not None:
                try:
                    repo.git_run(
                        [
                            'merge-base',
                            '--is-ancestor',
                            unapplied_changelog_parent_commit,
                            upload_parent_commit,
                        ],
                        verbose_on_failure=False,
                    )
                    unapplied_changelog_parent_commit = None
                except CalledProcessError as e:
                    if e.returncode != 1:
                        raise

    commit_unapplied_patches_import(
        repo,
        spi,
        unapplied_import_tree_hash,
        namespace,
        unapplied_publish_parent_commit,
        unapplied_changelog_parent_commit,
        upload_parent_commit,
                                        )

    update_devel_branches(
        repo=repo,
        namespace=namespace,
        pkgname=spi.name,
        ubuntu_sinfo=ubuntu_sinfo,
        spi=spi,
    )

def import_applied_spi(
    repo,
    spi,
    namespace,
    ubuntu_sinfo,
    allow_applied_failures
):
    """Imports a source package from Launchpad into the git
    repository

    Arguments:
    spi - a SourcePackageInformation instance
    """
    pretty_head_name = spi.pretty_head_name

    logging.info('Importing patches-applied %s to %s' % (spi.version, pretty_head_name))
    applied_tip_head = repo.get_head_by_name(spi.applied_head_name(namespace))

    spi.pull()

    repo.clean_repository_state()

    unapplied_parent_tag = repo.get_import_tag(spi.version, namespace)
    unapplied_parent_commit = str(unapplied_parent_tag.peel().id)
    unapplied_import_tree_hash = str(unapplied_parent_tag.peel(pygit2.Tree).id)
    logging.debug('Found patches-unapplied version %s as commit %s',
                  str(spi.version), unapplied_parent_commit)

    import_tree_versions = repo.get_all_changelog_versions_from_treeish(
                               unapplied_import_tree_hash
                                                                       )
    changelog_version = import_tree_versions[0]

    applied_tip_version = None
    # check if the version to import has already been imported to
    # this head
    if applied_tip_head is not None:
        if repo.treeishs_identical(
                unapplied_import_tree_hash, str(applied_tip_head.peel().id)
            ):
            logging.warn('%s is identical to %s',
                         pretty_head_name, spi.version
                        )
            return
        applied_tip_version, _ = repo.get_changelog_versions_from_treeish(
                             str(applied_tip_head.peel().id),
                                                                 )

    logging.debug('Tip version is %s', applied_tip_version)

    applied_publish_parent_commit = None
    applied_changelog_parent_commit = None

    if spi.version in _PARENT_OVERRIDES:
        logging.debug('%s is specified in the parent override file.' %
                     spi.version
                    )

        (
            _,
            _,
            applied_publish_parent_commit,
            applied_changelog_parent_commit,
        ) = override_parents(
            repo,
            spi,
            namespace,
         )
    else:
        # Get parent from publishing history (which is the last
        # published version in the corresponding series)
        try:
            applied_publish_parent_commit = str(applied_tip_head.peel().id)
        except AttributeError:
            try:
                applied_publish_parent_head = repo.get_head_by_name(spi.applied_parent_head_name(namespace))
                applied_publish_parent_head_commit = str(applied_publish_parent_head.peel().id)
            except AttributeError:
                pass

        if version_compare(str(spi.version), applied_tip_version) <= 0:
            logging.warn('Version to import (%s) is not after %s tip (%s)',
                         spi.version, pretty_head_name, applied_tip_version
                        )

        # Walk changelog backwards until we find an imported version
        for version in import_tree_versions:
            applied_changelog_parent_tag = repo.get_applied_tag(version, namespace)
            if applied_changelog_parent_tag is not None:
                # sanity check that version from d/changelog of the
                # tagged parent matches ours
                parent_changelog_version, _ = \
                    repo.get_changelog_versions_from_treeish(
                        str(applied_changelog_parent_tag.peel(pygit2.Tree).id),
                                                            )
                # if the parent was imported via a parent override
                # itself, assume it is valid without checking its
                # tree's debian/changelog, as it wasn't used
                if (version not in _PARENT_OVERRIDES and
                    parent_changelog_version != version
                   ):
                    logging.error('Found a tag corresponding to '
                                  'parent version %s, but d/changelog '
                                  'version (%s) differs. Will '
                                  'orphan commit.' % (
                                  version,
                                  parent_changelog_version
                                  )
                                 )
                else:
                    applied_changelog_parent_commit = str(applied_changelog_parent_tag.peel().id)
                    logging.debug('Changelog parent (tag) is %s',
                        repo.tag_to_pretty_name(applied_changelog_parent_tag)
                                )
                break

    # If the two parents are tree-identical, then favor publication
    # history. This deals with copy-forwards between series and with
    # syncs.
    if repo.treeishs_identical(applied_publish_parent_commit, applied_changelog_parent_commit):
        applied_changelog_parent_commit = None

    # Assume no patches to apply
    applied_import_tree_hash = unapplied_import_tree_hash
    # get tree id from above commit
    try:
        for (
           applied_import_tree_hash,
           patch_name,
           patch_desc
        ) in import_patches_applied_tree(repo, spi.dsc_pathname):
            # special case for .pc removal
            if patch_name is None:
                msg = b'%b.' % (patch_desc.encode())
            else:
                if patch_desc is None:
                    patch_desc = (
                        "%s\n\nNo DEP3 Subject or Description header found" %
                         patch_name
                    )
                msg = b'%b\n\nGbp-Pq: %b.' % (
                    patch_desc.encode(),
                    patch_name.encode()
                )
            unapplied_parent_commit = repo.commit_tree_hash(
                applied_import_tree_hash,
                [unapplied_parent_commit],
                msg,
                spi
            )

            logging.debug(
                "Committed patch-application of %s as %s",
                patch_name, unapplied_parent_commit
            )
    except CalledProcessError as e:
        if allow_applied_failures:
            return
        raise

    commit_applied_patches_import(
        repo,
        spi,
        applied_import_tree_hash,
        namespace,
        applied_publish_parent_commit,
        applied_changelog_parent_commit,
        unapplied_parent_commit,
    )

    update_applied_devel_branches(
        repo=repo,
        pkgname=spi.name,
        namespace=namespace,
        ubuntu_sinfo=ubuntu_sinfo,
        spi=spi,
    )

def import_publishes(
    repo,
    pkgname,
    namespace,
    patches_applied,
    debian_head_versions,
    ubuntu_head_versions,
    debian_sinfo,
    ubuntu_sinfo,
    active_series_only,
    workdir,
    fixup_devel,
    skip_orig,
    allow_applied_failures,
):
    history_found = False
    only_debian = False
    srcpkg_information = None
    if patches_applied:
        _namespace = namespace
        namespace = '%s/applied' % namespace
        import_type = 'patches-applied'
        import_func =  functools.partial(
            import_applied_spi,
            allow_applied_failures=allow_applied_failures,
        )
    else:
        _namespace = namespace
        import_type = 'patches-unapplied'
        import_func =  functools.partial(
            import_unapplied_spi,
            skip_orig=skip_orig,
        )
    for distname, versions, dist_sinfo in (
            ("debian", debian_head_versions, debian_sinfo),
            ("ubuntu", ubuntu_head_versions, ubuntu_sinfo)):
        if active_series_only and distname == "debian":
            continue
        try:
            for srcpkg_information in dist_sinfo.launchpad_versions_published_after(
                versions,
                namespace,
                workdir=workdir,
                active_series_only=active_series_only
            ):
                history_found = True
                import_func(
                    repo=repo,
                    spi=srcpkg_information,
                    namespace=_namespace,
                    ubuntu_sinfo=ubuntu_sinfo,
                )
            # Do not push upstream
            if fixup_devel and distname == "ubuntu":
                update_devel_branches(
                    repo=repo,
                    namespace=namespace,
                    pkgname=pkgname,
                    ubuntu_sinfo=ubuntu_sinfo,
                    spi=None,
                )
        except NoPublicationHistoryException:
            logging.warning("No publication history found for %s in %s.",
                pkgname, distname
            )
            if distname == 'ubuntu':
                only_debian = True
        except Exception as e:
            if srcpkg_information is None:
                msg = 'Unable to import %s to %s' % (import_type, distname)
            else:
                msg = 'Unable to import %s %s to %s' % (import_type,
                     str(srcpkg_information.version), distname)
            if not patches_applied:
                raise GitUbuntuImportError(msg) from e
            else:
                logging.error(msg)
        else:
            history_found = True

    return (only_debian, history_found)


def parse_args(subparsers=None, base_subparsers=None):
    kwargs = dict(description='Update a launchpad git tree based upon '
                              'the state of the Ubuntu and Debian archives',
                  formatter_class=argparse.ArgumentDefaultsHelpFormatter
                 )
    if base_subparsers:
        kwargs['parents'] = base_subparsers
    if subparsers:
        parser = subparsers.add_parser('import', **kwargs)
        parser.set_defaults(func=cli_main)
    else:
        parser = argparse.ArgumentParser(**kwargs)
    parser.add_argument('package', type=str,
                        help='Which package to update in the git tree')
    parser.add_argument('-o', '--lp-owner', type=str,
                        help=argparse.SUPPRESS,
                        default='usd-import-team')
    parser.add_argument('-l', '--lp-user', type=str,
                        help=argparse.SUPPRESS)
    parser.add_argument('--dl-cache', type=str,
                        help=('Cache directory for downloads. Default is to '
                              'put downloads in <directory>/.git/%s' %
                              CACHE_PATH
                             ),
                        default=argparse.SUPPRESS)
    parser.add_argument('--no-fetch', action='store_true',
                        help='Do not fetch from the remote (DANGEROUS; '
                             'only useful for debugging); implies '
                             '--no-push')
    parser.add_argument('--no-push', action='store_true',
                        help='Do not push to the remote')
    parser.add_argument('--no-clean', action='store_true',
                        help='Do not clean the temporary directory')
    parser.add_argument('-d', '--directory', type=str,
                        help='Use git repository at specified location rather '
                             'than a temporary directory (implies --no-clean). '
                             'Will create the local repository if needed.',
                        default=argparse.SUPPRESS
                       )
    parser.add_argument('--fixup-devel', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument('--active-series-only', action='store_true',
                        help='Do an import of only active Ubuntu series '
                             'history, implies --no-push.')
    parser.add_argument('--skip-applied', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument('--skip-orig', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument('--reimport', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument(
        '--allow-applied-failures',
        action='store_true',
        help=argparse.SUPPRESS,
    )
    if not subparsers:
        return parser.parse_args()
    return 'import - %s' % kwargs['description']

def cli_main(args):
    no_clean = args.no_clean
    try:
        directory = args.directory
        no_clean = True
    except AttributeError:
        directory = None
    try:
        user = args.lp_user
    except AttributeError:
        user = None
    # --active-series-only/--no-fetch to a tmpdir/--skip-orig
    # implies --no-push
    no_push = (
        args.no_push or
        (args.no_fetch and not directory) or
        args.active_series_only or
        args.skip_orig
    )
    try:
        dl_cache = args.dl_cache
    except AttributeError:
        dl_cache = None

    return main(
        pkgname=args.package,
        owner=args.lp_owner,
        no_clean=no_clean,
        no_fetch=args.no_fetch,
        no_push=no_push,
        fixup_devel=args.fixup_devel,
        active_series_only=args.active_series_only,
        skip_orig=args.skip_orig,
        skip_applied=args.skip_applied,
        reimport=args.reimport,
        allow_applied_failures=args.allow_applied_failures,
        directory=directory,
        user=user,
        proto=args.proto,
        dl_cache=dl_cache,
        pullfile=args.pullfile,
        parentfile=args.parentfile,
        retries=args.retries,
        retry_backoffs=args.retry_backoffs,
    )
