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
import getpass
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
import tempfile
import time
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
)
from gitubuntu.run import decode_binary, run, runq
from gitubuntu.source_information import GitUbuntuSourceInformation, NoPublicationHistoryException, SourceExtractionException, launchpad_login_auth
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
        run(['dpkg-source',
             '-x',
             '--skip-patches',
             dsc_path,
             extracted_dir,  # this is <temp_dir>/x
            ]
           )

        if not os.path.exists(extracted_dir):
            logging.exception('No source extracted?')
            raise SourceExtractionException(
                "Failed to find an extracted directory from "
                "dpkg-source -x"
            )

        return repo.dir_to_tree(extracted_dir)


class GitUbuntuImport:
    def __init__(self):
        self.parent_overrides = None

    def parse_args(self, subparsers=None, base_subparsers=None):
        kwargs = dict(description='Update a launchpad git tree based upon '
                                  'the state of the Ubuntu and Debian archives',
                      formatter_class=argparse.ArgumentDefaultsHelpFormatter
                     )
        if base_subparsers:
            kwargs['parents'] = base_subparsers
        if subparsers:
            parser = subparsers.add_parser('import', **kwargs)
            parser.set_defaults(func=self.main)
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
        if not subparsers:
            return parser.parse_args()
        return 'import - %s' % kwargs['description']

    def cleanup(self, no_clean, local_dir):
        """Recursively remove local_dir if no_clean is not True"""
        if not no_clean:
            shutil.rmtree(local_dir)
        else:
            logging.info('Leaving %s as directed' % local_dir)

    def get_changelog_for_commit(self, tree_hash, publish_parent_commit, changelog_parent_commit):
        """Extract changes to debian/changelog in this publish

        LP: #1633114 -- favor the changelog parent's diff
        """
        raw_clog_entry = b''
        if changelog_parent_commit is not None:
            cmd = ['diff-tree', '-p', changelog_parent_commit,
                   tree_hash, '--', 'debian/changelog']
            raw_clog_entry = self.local_repo.git_run(cmd).stdout
        elif publish_parent_commit is not None:
            cmd = ['diff-tree', '-p', publish_parent_commit,
                    tree_hash, '--', 'debian/changelog']
            raw_clog_entry = self.local_repo.git_run(cmd).stdout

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

    def _commit_import(self, spi, tree_hash, publish_parent_commit, changelog_parent_commit, upload_parent_commit, unapplied_parent_commit):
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
            target_head_name = spi.applied_head_name(self.namespace)
            if self.local_repo.get_applied_tag(spi.version, self.namespace) is None:
                # Not imported before
                tag = applied_tag(spi.version, self.namespace)
        else:
            import_type = 'patches-unapplied'
            target_head_name = spi.head_name(self.namespace)
            if self.local_repo.get_import_tag(spi.version, self.namespace) is None:
                # Not imported before
                tag = import_tag(spi.version, self.namespace)

        # Do not show importer/ namespace to user
        _, _, pretty_head_name = target_head_name.partition('%s/' % self.namespace)

        changelog_entry = self.get_changelog_for_commit(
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
            target_head_name in self.local_repo.local_branch_names:
            # No parents and not creating a new branch
            tag = orphan_tag(spi.version, self.namespace)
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

        commit_hash = self.local_repo.commit_tree_hash(
            tree_hash,
            parents,
            msg,
            environment_spi=spi
        )

        self.local_repo.update_head_to_commit(target_head_name, commit_hash)

        logging.debug('Committed %s import of %s as %s in %s',
                     import_type, spi.version, commit_hash, pretty_head_name
                    )

        if tag is not None:
            # should be annotated to use create_tag API
            logging.debug('Creating tag %s pointing to %s', tag, commit_hash)
            self.local_repo.git_run(['tag', '-a', '-m', 'git-ubuntu import v%s' % VERSION,
                          tag, commit_hash
                         ]
                        )

    def commit_unapplied_patches_import(self, spi, import_tree_hash, publish_parent_commit, changelog_parent_commit, upload_parent_commit):
        self._commit_import(
            spi,
            import_tree_hash,
            publish_parent_commit,
            changelog_parent_commit,
            upload_parent_commit,
            # unapplied trees do not have a distinct unapplied parent
            None
                          )

    def commit_applied_patches_import(self, spi, import_tree_hash, publish_parent_commit, changelog_parent_commit, unapplied_parent_commit):
        self._commit_import(
           spi,
           import_tree_hash,
           publish_parent_commit,
           changelog_parent_commit,
           # uploads will be unapplied trees currently, so applied trees
           # can not have them as direct parents
           None,
           unapplied_parent_commit
                           )

    def import_dsc(self, dsc, version, dist):
        """Imports the dsc file to importer/{debian,ubuntu}/dsc

        Arguments:
        spi - A GitUbuntuSourcePackageInformation instance
        """

        # Add DSC file to the appropriate branch
        runq(['git', 'checkout', '%s/importer/%s/dsc' % (self.namespace, dist)], env=self.local_repo.env)
        # It is possible the same-named DSC is published multiple times
        # with different contents, e.g. on epoch bumps
        local_dir = os.path.join(self.local_repo.local_dir, version)
        os.makedirs(local_dir, exist_ok=True)
        shutil.copy(dsc.dsc_path,
                    local_dir)
        self.local_repo.git_run(['add', self.local_repo.local_dir])
        try:
            # Anything to commit? (this will be 0 if, for instance, the
            # same dsc is being imported again)
            runq(['git', 'diff', '--exit-code', 'HEAD'], env=self.local_repo.env)
        except:
            self.local_repo.git_run(['commit', '-m', 'DSC file for %s' % version])

        self.local_repo.clean_repository_state()

    def orig_imported(self, orig_tarball_paths, dist):
        """Determines if a list of paths to tarballs have already been imported to @dist

        Assumes that the pristine-tar branch exists
        """
        try:
            return self.local_repo.verify_pristine_tar(
                orig_tarball_paths,
                dist,
                self.namespace
            )
        except PristineTarError as e:
            raise GitUbuntuImportOrigError from e

    def import_orig(self, dsc, version, dist):
        """Imports the orig-tarball using gbp import-org --pristine-tar

        Arguments:
        dsc - A GitUbuntuRepository object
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
                'DSC for version %s.' % version)

        try:
            orig_component_paths = dsc.component_tarball_paths
        except GitUbuntuDscError as e:
            raise GitUbuntuImportOrigError(
                'Unable to import component tarballs in DSC for version '
                '%s' % version
            ) from e

        orig_paths = [orig_tarball_path] + list(orig_component_paths.values())
        if (not orig_tarball_path or
            self.orig_imported(orig_paths, dist)):
            return
        if not all(map(os.path.exists, orig_paths)):
            raise GitUbuntuImportOrigError(
                'Unable to find tarball: %s' %
                [p for p in orig_paths if not os.path.exists(p)]
            )

        try:
            with self.local_repo.pristine_tar_branches(dist, self.namespace):
                oldcwd = os.getcwd()
                # gbp does not support running from arbitrary git trees or
                # working directories
                # https://github.com/agx/git-buildpackage/pull/16
                os.chdir(self.local_repo.local_dir)

                ext = os.path.splitext(dsc.orig_tarball_path)[1]

                # make this non-fatal if upstream already exist as tagged?
                cmd = ['gbp', 'import-orig', '--no-merge',
                     '--upstream-branch', 'do-not-push',
                     '--pristine-tar', '--no-interactive',
                     '--no-symlink-orig',
                     '--upstream-tag=%s/upstream/%s/%%(version)s%s' %
                         (self.namespace, dist, ext)]
                cmd.extend(map(lambda x: '--component=%s' % x,
                    list(orig_component_paths.keys()))
                )
                cmd.extend([orig_tarball_path,])
                run(cmd, env=self.local_repo.env)
        except CalledProcessError as e:
            raise GitUbuntuImportOrigError(
                'Unable to import tarballs: %s' % orig_paths
            ) from e
        finally:
            os.chdir(oldcwd)

            self.local_repo.clean_repository_state()

    def import_patches_unapplied_tree(self, dsc_pathname):
        """Imports the patches-unapplied source package and writes the
        corresponding working tree for a given srcpkg

        Arguments:
        dsc_pathname - A string path to a DSC file
        """

        import_tree_hash = dsc_to_tree_hash(self.local_repo, dsc_pathname)
        self.local_repo.clean_repository_state()

        return import_tree_hash

    def import_patches_applied_tree(self, dsc_pathname):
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
            self.local_repo.git_run(
                ['--work-tree', extracted_dir, 'add', '-f', '-A']
            )
            self.local_repo.git_run(
                ['--work-tree', extracted_dir, 'rm', '-r', '-f', '.pc']
            )
            cp = self.local_repo.git_run(
                ['--work-tree', extracted_dir, 'write-tree']
            )
            import_tree_hash = decode_binary(cp.stdout).strip()
            yield (
                import_tree_hash,
                None,
                'Remove .pc directory from source package',
            )

        try:
            try:
                cp = run(['dpkg-source', '--print-format', extracted_dir])
                fmt = decode_binary(cp.stdout).strip()
                if '3.0 (quilt)' not in fmt:
                    raise StopIteration()
            except CalledProcessError as e:
                try:
                    with open('debian/source/format', 'r') as f:
                        for line in f:
                             if re.match(r'3.0 (.*)', line):
                                 break
                        else:
                             raise StopIteration()
                # `man dpkg-source` indicates no d/s/format implies 1.0
                except OSError:
                    raise StopIteration()

            while True:
                try:
                    os.chdir(extracted_dir)
                    run(['quilt', 'push'], rcs=[2])
                    cp = run(['quilt', 'top'])
                    patch_name = decode_binary(cp.stdout).strip()
                    cp = run(['quilt', 'header'])
                    header = decode_binary(cp.stdout).strip()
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
                        logging.debug('Unable to find Subject or Description in %s' % patch_name)
                    self.local_repo.git_run(['--work-tree', extracted_dir, 'add', '-f', '-A'])
                    self.local_repo.git_run(['--work-tree', extracted_dir, 'reset', 'HEAD', '--', '.pc'])
                    cp = self.local_repo.git_run(['--work-tree', extracted_dir, 'write-tree'])
                    import_tree_hash = decode_binary(cp.stdout).strip()

                    yield (import_tree_hash, patch_name, patch_desc)
                except CalledProcessError as e:
                    # quilt returns 2 when done pushing
                    if e.returncode != 2:
                        raise
                    raise StopIteration()
        finally:
            os.chdir(oldcwd)
            shutil.rmtree(extract_dir)
            self.local_repo.clean_repository_state()

    def parse_parentfile(self, parentfile):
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
        if self.parent_overrides:
            return
        parent_overrides = dict()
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
                    if m.group('pkgname') != self.pkgname:
                        continue
                    parent_overrides[m.group('childversion')] = {
                        'publish_parent':m.group('parent1version'),
                        'changelog_parent':m.group('parent2version')
                        }
        except FileNotFoundError:
            pass
        self.parent_overrides = parent_overrides

    def override_parents(self, spi):
        unapplied_publish_parent_commit = None
        unapplied_changelog_parent_commit = None
        applied_publish_parent_commit = None
        applied_changelog_parent_commit = None

        unapplied_publish_parent_tag = self.local_repo.get_import_tag(
             self.parent_overrides[spi.version]['publish_parent'],
             self.namespace)
        applied_publish_parent_tag = self.local_repo.get_applied_tag(
            self.parent_overrides[spi.version]['publish_parent'],
            self.namespace)
        if unapplied_publish_parent_tag is not None:
            # sanity check that version from d/changelog of the
            # tagged commit matches ours
            parent_publish_version, _ = \
                self.local_repo.get_changelog_versions_from_treeish(
                    str(unapplied_publish_parent_tag.peel().id),
                                                        )
            if parent_publish_version != self.parent_overrides[spi.version]['publish_parent']:
                logging.error('Found a tag corresponding to '
                              'publish parent override '
                              'version %s, but d/changelog '
                              'version (%s) differs. Will '
                              'orphan commit.' % (
                              self.parent_overrides[spi.version]['publish_parent'],
                              parent_publish_version
                              )
                             )
            else:
                unapplied_publish_parent_commit = str(unapplied_publish_parent_tag.peel().id)
                if applied_publish_parent_tag is not None:
                    applied_publish_parent_commit = str(applied_publish_parent_tag.peel().id)
                logging.debug('Overriding publish parent (tag) to %s',
                             self.local_repo.tag_to_pretty_name(unapplied_publish_parent_tag)
                            )
        else:
            if self.parent_overrides[spi.version]['publish_parent'] == '-':
                logging.debug('Not setting publish parent as '
                             'specified in override file.'
                            )
            else:
                logging.error('Specified publish parent override '
                              '(%s) for version (%s) not found in tags. '
                              'Unable to proceed.' % (
                               self.parent_overrides[spi.version]['publish_parent'],
                               spi.version
                               )
                              )
                sys.exit(1)

        unapplied_changelog_parent_tag = self.local_repo.get_import_tag(
            self.parent_overrides[spi.version]['changelog_parent'],
            self.namespace)
        applied_changelog_parent_tag = self.local_repo.get_applied_tag(
            self.parent_overrides[spi.version]['changelog_parent'],
            self.namespace)
        if unapplied_changelog_parent_tag is not None:
            # sanity check that version from d/changelog of the
            # tagged commit matches ours
            parent_changelog_version, _ = \
                self.local_repo.get_changelog_versions_from_treeish(
                    str(unapplied_changelog_parent_tag.peel().id),
                                                        )
            if parent_changelog_version != self.parent_overrides[spi.version]['changelog_parent']:
                logging.error('Found a tag corresponding to '
                              'changelog parent override '
                              'version %s, but d/changelog '
                              'version (%s) differs. Will '
                              'orphan commit.' % (
                              self.parent_overrides[spi.version]['changelog_parent'],
                              parent_changelog_version
                              )
                             )
            else:
                unapplied_changelog_parent_commit = str(unapplied_changelog_parent_tag.peel().id)
                if applied_changelog_parent_tag is not None:
                    applied_changelog_parent_commit = str(applied_changelog_parent_tag.peel().id)
                logging.debug('Overriding changelog parent (tag) to %s',
                             self.local_repo.tag_to_pretty_name(unapplied_changelog_parent_tag)
                            )
        else:
            if self.parent_overrides[spi.version]['changelog_parent'] == '-':
                logging.debug('Not setting changelog parent as '
                             'specified in override file.'
                            )
            else:
                logging.error('Specified changelog parent override '
                              '(%s) for version (%s) not found in tags. '
                              'Unable to proceed.' % (
                               self.parent_overrides[spi.version]['changelog_parent'],
                               spi.version
                               )
                              )
                sys.exit(1)
        return (unapplied_publish_parent_commit,
                unapplied_changelog_parent_commit,
                applied_publish_parent_commit,
                applied_changelog_parent_commit)

    def _update_devel_branches(self, namespace, spi=None):
        if spi:
            # we do not maintain -devel pointers for debian
            if str(spi.distribution.name.lower()) != "ubuntu":
                return
            for devel_head in (
                '%s/ubuntu/%s-devel' % (namespace, spi.series.name.lower()),
                '%s/ubuntu/devel' % namespace
                              ):
                try:
                    devel_head_hash = self.local_repo.head_to_commit(devel_head)
                    devel_head_version, _ = self.local_repo.get_changelog_versions_from_treeish(devel_head_hash)
                except AttributeError:
                    devel_head_version = None
                if version_compare(spi.version, devel_head_version) <= 0:
                    return
                logging.debug("Updating %s to %s" % (devel_head,
                                                     spi.head_name(namespace)))
                self.local_repo.merge_commit_to_devel_head(
                    namespace, devel_head,
                    self.local_repo.head_to_commit(spi.head_name(namespace)),
                    environment_spi=spi)
        else:
            ubuntu_head_versions = self.local_repo.get_heads_and_versions(
                'ubuntu', namespace
            )
            devel_hash = None
            devel_name = None
            for rel in self.ubuntu_sinfo.active_series_name_list:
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
                    self.local_repo.merge_commit_to_devel_head(namespace,
                        "%s/ubuntu/%s-devel" % (namespace, rel), series_devel_hash)
            if devel_hash is None:
                logging.warn("Package '%s' does not appear to have been published "
                             "in Ubuntu.  No %s/ubuntu/devel branch created.",
                             self.pkgname, namespace)
            else:
                logging.debug("Setting %s/ubuntu/devel branch to '%s' (%s)",
                              namespace, devel_name, devel_hash)
                self.local_repo.merge_commit_to_devel_head(
                    namespace, "%s/ubuntu/devel" % namespace, devel_hash
                )

    def update_devel_branches(self, spi=None):
        self._update_devel_branches(self.namespace, spi)

    def update_applied_devel_branches(self, spi=None):
        self._update_devel_branches('%s/applied' % self.namespace, spi)

    # imports a package based upon source package information
    def import_unapplied_spi(self, spi):
        """Imports a source package from Launchpad into the git
        repository

        Arguments:
        spi - a SourcePackageInformation instance
        """
        pretty_head_name = spi.pretty_head_name

        logging.info('Importing patches-unapplied %s to %s' %
                     (spi.version, pretty_head_name))
        unapplied_tip_head = self.local_repo.get_head_by_name(spi.head_name(self.namespace))

        spi.pull()

        self.local_repo.clean_repository_state()

        self.import_dsc(
            GitUbuntuDsc(spi.dsc_pathname),
            str(spi.version),
            spi.distribution.name.lower()
        )
        if not self.skip_orig:
            self.import_orig(
                GitUbuntuDsc(spi.dsc_pathname),
                version = str(spi.version),
                dist = spi.distribution.name.lower(),
            )

        unapplied_import_tree_hash = self.import_patches_unapplied_tree(spi.dsc_pathname)
        logging.debug('Imported patches-unapplied version %s as tree %s',
                     spi.version, unapplied_import_tree_hash
                    )

        import_tree_versions = self.local_repo.get_all_changelog_versions_from_treeish(
                                   unapplied_import_tree_hash
                                                                           )
        changelog_version = import_tree_versions[0]

        logging.debug(
            'Found changelog version %s in newly imported tree' %
            changelog_version
                    )

        # sanity check on spph and d/changelog agreeing on the latest version
        if spi.version not in self.parent_overrides:
            assert spi.version == changelog_version, (
                'source pkg version: {} != changelog version: {}'.format(
                    spi.version, changelog_version))

        unapplied_tip_version = None
        # check if the version to import has already been imported to
        # this head
        if unapplied_tip_head is not None:
            if self.local_repo.treeishs_identical(
                    unapplied_import_tree_hash, str(unapplied_tip_head.peel().id)
                ):
                logging.warn('%s is identical to %s',
                             pretty_head_name, spi.version
                            )
                return
            unapplied_tip_version, _ = self.local_repo.get_changelog_versions_from_treeish(
                                 str(unapplied_tip_head.peel().id),
                                                                     )

        logging.debug('Tip version is %s', unapplied_tip_version)

        unapplied_publish_parent_commit = None
        unapplied_changelog_parent_commit = None
        upload_parent_commit = None
        unapplied_parent_commit = None

        if spi.version in self.parent_overrides:
            logging.debug('%s is specified in the parent override file.' %
                         spi.version
                        )

            (unapplied_publish_parent_commit,
             unapplied_changelog_parent_commit,
             _, _) = self.override_parents(spi)
        else:
            # Get parent from publishing history (which is the last
            # published version in the corresponding series)
            try:
                unapplied_publish_parent_commit = str(unapplied_tip_head.peel().id)
            except AttributeError:
                try:
                    unapplied_publish_parent_head = self.local_repo.get_head_by_name(spi.parent_head_name(self.namespace))
                    unapplied_publish_parent_commit = str(unapplied_publish_parent_head.peel().id)
                except AttributeError:
                    pass
            finally:
                try:
                    unapplied_publish_parent_tag = self.local_repo.nearest_import_tag(unapplied_publish_parent_commit, self.namespace)
                    logging.debug('Publishing parent (tag) is %s',
                        self.local_repo.tag_to_pretty_name(unapplied_publish_parent_tag)
                                )
                except AttributeError:
                    pass

            if version_compare(str(spi.version), unapplied_tip_version) <= 0:
                logging.warn('Version to import (%s) is not after %s tip (%s)',
                             spi.version, pretty_head_name, unapplied_tip_version
                            )

            # Walk changelog backwards until we find an imported version
            for version in import_tree_versions:
                unapplied_changelog_parent_tag = self.local_repo.get_import_tag(version, self.namespace)
                if unapplied_changelog_parent_tag is not None:
                    # sanity check that version from d/changelog of the
                    # tagged parent matches ours
                    parent_changelog_version, _ = \
                        self.local_repo.get_changelog_versions_from_treeish(
                            str(unapplied_changelog_parent_tag.peel(pygit2.Tree).id),
                                                                )
                    # if the parent was imported via a parent override
                    # itself, assume it is valid without checking its
                    # tree's debian/changelog, as it wasn't used
                    if (version not in self.parent_overrides and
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
                            self.local_repo.tag_to_pretty_name(unapplied_changelog_parent_tag)
                                    )
                    break

        # If the two parents are tree-identical, then favor publication
        # history. This deals with copy-forwards between series and with
        # syncs.
        if self.local_repo.treeishs_identical(unapplied_publish_parent_commit, unapplied_changelog_parent_commit):
            unapplied_changelog_parent_commit = None

        # check if the version to import has already been uploaded to
        # this head -- we leverage the above code to perform a 'dry-run'
        # of the import tree, to obtain the (up to) two parents
        upload_tag = self.local_repo.get_upload_tag(spi.version, self.namespace)
        import_tag = self.local_repo.get_import_tag(spi.version, self.namespace)
        if upload_tag and not import_tag:
            if str(upload_tag.peel().tree.id) != unapplied_import_tree_hash:
                logging.warn('Found upload tag %s, '
                             'but the corresponding tree '
                             'does not match the published '
                             'version. Will import %s as '
                             'normal, ignoring the upload tag.',
                             self.local_repo.tag_to_pretty_name(upload_tag),
                             spi.version
                            )
            else:
                upload_parent_commit = str(upload_tag.peel().id)
                if unapplied_publish_parent_commit is not None:
                    try:
                        self.local_repo.git_run(['merge-base', '--is-ancestor',
                                      unapplied_publish_parent_commit,
                                      upload_parent_commit
                                     ]
                                    )
                        unapplied_publish_parent_commit = None
                    except CalledProcessError as e:
                        if e.returncode != 1:
                            raise

                if unapplied_changelog_parent_commit is not None:
                    try:
                        self.local_repo.git_run(['merge-base', '--is-ancestor',
                                      unapplied_changelog_parent_commit,
                                      upload_parent_commit
                                     ]
                                    )
                        unapplied_changelog_parent_commit = None
                    except CalledProcessError as e:
                        if e.returncode != 1:
                            raise

        self.commit_unapplied_patches_import(
            spi,
            unapplied_import_tree_hash,
            unapplied_publish_parent_commit,
            unapplied_changelog_parent_commit,
            upload_parent_commit,
                                            )

        self.update_devel_branches(spi)

    def import_applied_spi(self, spi):
        """Imports a source package from Launchpad into the git
        repository

        Arguments:
        spi - a SourcePackageInformation instance
        """
        pretty_head_name = spi.pretty_head_name

        logging.info('Importing patches-applied %s to %s' % (spi.version, pretty_head_name))
        applied_tip_head = self.local_repo.get_head_by_name(spi.applied_head_name(self.namespace))

        spi.pull()

        self.local_repo.clean_repository_state()

        unapplied_parent_tag = self.local_repo.get_import_tag(spi.version, self.namespace)
        unapplied_parent_commit = str(unapplied_parent_tag.peel().id)
        unapplied_import_tree_hash = str(unapplied_parent_tag.peel(pygit2.Tree).id)
        logging.debug('Found patches-unapplied version %s as commit %s',
                      str(spi.version), unapplied_parent_commit)

        import_tree_versions = self.local_repo.get_all_changelog_versions_from_treeish(
                                   unapplied_import_tree_hash
                                                                           )
        changelog_version = import_tree_versions[0]

        applied_tip_version = None
        # check if the version to import has already been imported to
        # this head
        if applied_tip_head is not None:
            if self.local_repo.treeishs_identical(
                    unapplied_import_tree_hash, str(applied_tip_head.peel().id)
                ):
                logging.warn('%s is identical to %s',
                             pretty_head_name, spi.version
                            )
                return
            applied_tip_version, _ = self.local_repo.get_changelog_versions_from_treeish(
                                 str(applied_tip_head.peel().id),
                                                                     )

        logging.debug('Tip version is %s', applied_tip_version)

        applied_publish_parent_commit = None
        applied_changelog_parent_commit = None

        if spi.version in self.parent_overrides:
            logging.debug('%s is specified in the parent override file.' %
                         spi.version
                        )

            (_, _,
             applied_publish_parent_commit,
             applied_changelog_parent_commit) = self.override_parents(spi)
        else:
            # Get parent from publishing history (which is the last
            # published version in the corresponding series)
            try:
                applied_publish_parent_commit = str(applied_tip_head.peel().id)
            except AttributeError:
                try:
                    applied_publish_parent_head = self.local_repo.get_head_by_name(spi.applied_parent_head_name(self.namespace))
                    applied_publish_parent_head_commit = str(applied_publish_parent_head.peel().id)
                except AttributeError:
                    pass

            if version_compare(str(spi.version), applied_tip_version) <= 0:
                logging.warn('Version to import (%s) is not after %s tip (%s)',
                             spi.version, pretty_head_name, applied_tip_version
                            )

            # Walk changelog backwards until we find an imported version
            for version in import_tree_versions:
                applied_changelog_parent_tag = self.local_repo.get_applied_tag(version, self.namespace)
                if applied_changelog_parent_tag is not None:
                    # sanity check that version from d/changelog of the
                    # tagged parent matches ours
                    parent_changelog_version, _ = \
                        self.local_repo.get_changelog_versions_from_treeish(
                            str(applied_changelog_parent_tag.peel(pygit2.Tree).id),
                                                                )
                    # if the parent was imported via a parent override
                    # itself, assume it is valid without checking its
                    # tree's debian/changelog, as it wasn't used
                    if (version not in self.parent_overrides and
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
                            self.local_repo.tag_to_pretty_name(applied_changelog_parent_tag)
                                    )
                    break

        # If the two parents are tree-identical, then favor publication
        # history. This deals with copy-forwards between series and with
        # syncs.
        if self.local_repo.treeishs_identical(applied_publish_parent_commit, applied_changelog_parent_commit):
            applied_changelog_parent_commit = None

        # Assume no patches to apply
        applied_import_tree_hash = unapplied_import_tree_hash
        # get tree id from above commit
        for (applied_import_tree_hash, patch_name, patch_desc) in self.import_patches_applied_tree(spi.dsc_pathname):
            # special case for .pc removal
            if patch_name is None:
                msg = b'%b.' % (patch_desc.encode())
            else:
                if patch_desc is None:
                    patch_desc = '%s\n\nNo DEP3 Subject or Description header found' % patch_name
                msg = b'%b\n\nGbp-Pq: %b.' % (patch_desc.encode(), patch_name.encode())
            unapplied_parent_commit = self.local_repo.commit_tree_hash(
                applied_import_tree_hash,
                [unapplied_parent_commit],
                msg,
                spi)

            logging.debug('Committed patch-application of %s as %s',
                         patch_name, unapplied_parent_commit
                        )

        self.commit_applied_patches_import(
            spi,
            applied_import_tree_hash,
            applied_publish_parent_commit,
            applied_changelog_parent_commit,
            unapplied_parent_commit
                                          )

        self.update_applied_devel_branches(spi)

    def import_publishes(self, patches_applied,
                         debian_head_versions, ubuntu_head_versions):
        history_found = False
        only_debian = False
        srcpkg_information = None
        if patches_applied:
            namespace = '%s/applied' % self.namespace
            import_type = 'patches-applied'
            import_func =  self.import_applied_spi
        else:
            namespace = self.namespace
            import_type = 'patches-unapplied'
            import_func =  self.import_unapplied_spi
        for distname, versions, dist_sinfo in (
                ("debian", debian_head_versions, self.debian_sinfo),
                ("ubuntu", ubuntu_head_versions, self.ubuntu_sinfo)):
            if self.active_series_only and distname == "debian":
                continue
            try:
                for srcpkg_information in dist_sinfo.launchpad_versions_published_after(
                    versions,
                    namespace,
                    workdir=self.workdir,
                    active_series_only=self.active_series_only
                ):
                    history_found = True
                    import_func(srcpkg_information)
                # Do not push upstream
                if self.fixup_devel and distname == "ubuntu":
                    self.update_devel_branches(spi=None)
            except NoPublicationHistoryException:
                logging.warning("No publication history found for %s in %s. ",
                                self.pkgname, distname)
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

    def main(self, args):
        self.pkgname = args.package
        owner = args.lp_owner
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
        self.fixup_devel = args.fixup_devel
        self.active_series_only = args.active_series_only
        self.skip_orig = args.skip_orig

        if owner == 'usd-import-team':
            self.namespace = 'importer'
        else:
            self.namespace = owner

        logging.info('Ubuntu Server Team importer v%s' % VERSION)

        self.local_repo = GitUbuntuRepository(directory, user, args.proto)
        if not directory:
            logging.info('Using git repository at %s', self.local_repo.local_dir)

        atexit.register(self.cleanup, no_clean, self.local_repo.local_dir)

        self.local_repo.add_base_remotes(self.pkgname, repo_owner=owner)
        if not args.no_fetch and not args.reimport:
            try:
                self.local_repo.fetch_base_remotes()
            except GitUbuntuRepositoryFetchError:
                pass

        if not args.no_fetch:
            self.local_repo.delete_branches_in_namespace(self.namespace)
            self.local_repo.delete_tags_in_namespace(self.namespace)
            self.local_repo.copy_base_references(self.namespace)

        if not args.no_fetch and not args.reimport:
            try:
                self.local_repo.fetch_remote_refspecs('pkg',
                    refspecs=['refs/tags/*:refs/tags/%s/*' % self.namespace],
                )
            except GitUbuntuRepositoryFetchError:
                pass

        if args.reimport:
            if args.no_fetch:
                logging.warning(
                    "--reimport specified with --no-fetch. Upload "
                    "tags would not be incorporated into the new import "
                    "and would be lost forever. This is not currently "
                    "supported and --no-fetch will be ignored for upload "
                    "tags."
                )
            try:
                self.local_repo.fetch_remote_refspecs('pkg',
                    refspecs=['refs/tags/upload/*:refs/tags/%s/upload/*' % self.namespace],
                )
            except GitUbuntuRepositoryFetchError:
                pass

        self.local_repo.ensure_importer_branches_exist(self.namespace)

        self.debian_sinfo = GitUbuntuSourceInformation('debian',
            self.pkgname, os.path.abspath(args.pullfile),
            args.retries, args.retry_backoffs)

        self.ubuntu_sinfo = GitUbuntuSourceInformation('ubuntu',
            self.pkgname, os.path.abspath(args.pullfile),
            args.retries, args.retry_backoffs)

        debian_head_versions = (
            self.local_repo.get_heads_and_versions('debian', self.namespace)
        )
        for head_name in sorted(debian_head_versions):
            _, _, pretty_head_name = head_name.partition('%s/' % self.namespace)
            logging.debug('Last imported %s version is %s',
                pretty_head_name,
                debian_head_versions[head_name]['version']
            )

        ubuntu_head_versions = (
            self.local_repo.get_heads_and_versions('ubuntu', self.namespace)
        )
        for head_name in sorted(ubuntu_head_versions):
            _, _, pretty_head_name = head_name.partition('%s/' % self.namespace)
            logging.debug('Last imported %s version is %s',
                pretty_head_name,
                ubuntu_head_versions[head_name]['version']
                )

        if not args.skip_applied:
            applied_debian_head_versions = (
                self.local_repo.get_heads_and_versions(
                    'applied/debian', self.namespace
                )
            )
            for head_name in sorted(applied_debian_head_versions):
                _, _, pretty_head_name = head_name.partition(
                    '%s/' % self.namespace
                )
                logging.debug('Last applied %s version is %s',
                    pretty_head_name,
                    applied_debian_head_versions[head_name]['version']
                )

            applied_ubuntu_head_versions = (
                self.local_repo.get_heads_and_versions(
                    'applied/ubuntu', self.namespace
                )
            )
            for head_name in sorted(applied_ubuntu_head_versions):
                _, _, pretty_head_name = head_name.partition(
                    '%s/' % self.namespace
                )
                logging.debug('Last applied %s version is %s',
                    pretty_head_name,
                    applied_ubuntu_head_versions[head_name]['version']
                )

        oldcwd = os.getcwd()
        os.chdir(self.local_repo.local_dir)

        if dl_cache is None:
            self.workdir = os.path.join(self.local_repo.git_dir, CACHE_PATH)
        else:
            self.workdir = dl_cache

        os.makedirs(self.workdir, exist_ok=True)

        self.parse_parentfile(args.parentfile)

        only_debian, history_found = self.import_publishes(
            patches_applied=False,
            debian_head_versions=debian_head_versions,
            ubuntu_head_versions=ubuntu_head_versions)

        if not history_found:
            logging.error("No publication history for '%s' in debian or ubuntu."
                          "  Wrong source package name?", self.pkgname)
            sys.exit(1)

        if not args.skip_applied:
            self.import_publishes(patches_applied=True,
                debian_head_versions=applied_debian_head_versions,
                ubuntu_head_versions=applied_ubuntu_head_versions)

        os.chdir(oldcwd)

        self.local_repo.garbage_collect()

        if no_push:
            logging.info('Not pushing to remote as specified')
        else:
            lp = launchpad_login_auth()
            repo_path = '~%s/ubuntu/+source/%s/+git/%s' % (
                owner,
                self.pkgname,
                self.pkgname,
            )
            lp_git_repo = lp.git_repositories.getByPath(path=repo_path)
            if args.reimport:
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
                               self.pkgname,
                           subject="%s has been reimported" % self.pkgname,
                       )
                       # repo deletion will delete the MP, but hopefully
                       # the above comment will be sufficient to explain
                       # why
                lp_git_repo.lp_delete()

            self.local_repo.git_run([
                'push', '--atomic', 'pkg',
                'refs/heads/%s/*:refs/heads/*' % self.namespace,
                'refs/tags/%s/*:refs/tags/*' % self.namespace,
            ])
            # update our reference
            lp_git_repo = lp.git_repositories.getByPath(path=repo_path)
            for i in range(args.retries):
                try:
                    if only_debian:
                        lp_git_repo.default_branch = 'refs/heads/debian/sid'
                    else:
                        lp_git_repo.default_branch = 'refs/heads/ubuntu/devel'
                    lp_git_repo.lp_save()
                    break
                except (NotFound, PreconditionFailed) as e:
                    time.sleep(args.retry_backoffs[i])
                    lp_git_repo.lp_refresh()
