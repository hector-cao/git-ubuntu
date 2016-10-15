#!/usr/bin/env python3

# Requirements from Barcelon sprint with Ubuntu Server Team:
# Run with "importer-command <package>"
# Needs access to:
# 	Launchpad git push to ~ubuntu-server-dev.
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
import itertools
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
try:
    pkg = 'python3-debian'
    import debian
    pkg = 'python3-pygit2'
    import pygit2
    pkg = 'python3-launchpadlib'
    from launchpadlib.launchpad import Launchpad
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import UbuntuSourcePackage, DebianSourcePackage, DownloadError
    pkg = 'python3-pkg-resources'
    import pkg_resources
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)

class USDGitRepository:
    def __init__(self, pkgname, local_dir, remote_url, owner, user):
        if local_dir is None:
            self._local_dir = tempfile.mkdtemp()
        else:
            local_dir = os.path.abspath(local_dir)
            try:
                os.mkdir(local_dir)
            except FileExistsError:
                local_dir_list = os.listdir(local_dir)
                if local_dir_list and ('git' not in local_dir_list or
                                       'gitwd' not in local_dir_list):
                    logging.error('Specified directory %s must either '
                                  'be empty or have been previously '
                                  'imported to.', local_dir)
                    sys.exit(1)
            self._local_dir = local_dir

        fetch_url = "git://%s" % (remote_url)

        logging.info('Cloning %s at %s', fetch_url, self._local_dir)

        local_repo_dir = '%s/git' % self._local_dir
        local_repo_wdir = '%s/gitwd' % self._local_dir
        try:
            os.mkdir(local_repo_dir)
            os.mkdir(local_repo_wdir)
        except FileExistsError:
            pass

        self._local_repo = pygit2.init_repository(local_repo_dir,
                                   flags=pygit2.GIT_REPOSITORY_INIT_NO_DOTGIT_DIR,
                                   workdir_path=local_repo_wdir
                                  )

        self._env = os.environ.copy()
        self._env['GIT_DIR'] = self._local_repo.path
        self._env['GIT_WORK_TREE'] = self._local_repo.workdir

        self._remote_name = '%s-%s' % (owner, pkgname)

        # namespaces
        # user
        # origin
        # importer
        # git fetch will mirror origin to importer
        try:
            subprocess.run(['git', 'fetch', '-q', fetch_url, '+refs/heads/*:refs/heads/importer/*'],
                           check=True,
                           env=self._env
                          )
        except subprocess.CalledProcessError:
            logging.warning('No objects found in remote %s', fetch_url)

    @property
    def local_dir(self):
        return self._local_dir

    @property
    def local_repo(self):
        return self._local_repo

    def garbage_collect(self):
        subprocess.run(['git', 'gc'], env=self._env)

    def push(self, remote_url, user):
        push_url = "git+ssh://%s@%s" % (user, remote_url)
        logging.info('Pushing branches')
        subprocess.run(['git', 'push', '-q', push_url, 'refs/heads/importer/*:refs/heads/*'],
                       env=self._env
                      )
        logging.info('Pushing upload tags')
        subprocess.run(['git', 'push', '-q', push_url, 'refs/tags/upload/*:refs/tags/upload/*'],
                       env=self._env
                      )
        logging.info('Pushing import tags')
        subprocess.run(['git', 'push', '-q', push_url, 'refs/tags/import/*:refs/tags/import/*'],
                       env=self._env
                      )

    def get_changelog_versions_from_treeish(self, ref, patch_overrides=list()):
        current_version = None
        last_version = None
        if ref is not None:
            try:
                cp = subprocess.run(
                    'git show %s:debian/changelog | dpkg-parsechangelog -l- -n1 -SVersion' % ref,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    shell=True,
                    env=self._env)
                current_version = cp.stdout.strip()
                cp = subprocess.run(
                    'git show %s:debian/changelog | dpkg-parsechangelog -l- -n1 -o1 -SVersion' % ref,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    shell=True,
                    env=self._env)
                last_version = cp.stdout.strip()
            except subprocess.CalledProcessError:
                try:
                    cp = subprocess.run(
                        'git show %s:debian/changelog | grep -m1 \'^\S\' | sed \'s/.*(\(.*\)).*/\1/\'' % ref,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        universal_newlines=True,
                        check=True,
                        shell=True,
                        env=self._env)
                    current_version = cp.stdout.strip()
                    cp = subprocess.run(
                        'git show %s:debian/changelog | grep -m1 \'^\S\' | tail -1 | sed \'s/.*(\(.*\)).*/\1/\'' % ref,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        universal_newlines=True,
                        check=True,
                        shell=True,
                        env=self._env)
                    last_version = cp.stdout.strip()
                except subprocess.CalledProcessError:
                    try:
                        cp = self.run_command_in_patched_tree(ref,
                                                              patch_overrides,
                                                              'dpkg-parsechangelog -n1 -SVersion'
                                                             )
                        current_version = cp.stdout.strip()
                        cp = self.run_command_in_patched_tree(ref,
                                                              patch_overrides,
                                                              'dpkg-parsechangelog -n1 -o1 -SVersion'
                                                             )
                        last_version = cp.stdout.strip()
                    except:
                        logging.exception('Cannot get changelog versions')

        return (current_version, last_version)

    def get_imported_heads_and_versions(self, head_prefix=None):
        versions = dict()
        for head in self._local_repo.listall_branches():
            prefix = 'importer'
            if head_prefix is not None:
                prefix = '%s/%s' % (prefix, head_prefix)
            if not head.startswith(prefix):
                continue
            versions[head] = dict()
            versions[head]['head'] = self._local_repo.lookup_branch(head)
            import_tag = self.tag_exists(self.nearest_import_tag(str(versions[head]['head'].peel().id)))
            versions[head]['version'], _ = self.get_changelog_versions_from_treeish(str(import_tag.peel().id))
        return versions

    def treeishs_identical(self, ref1, ref2):
        if ref1 is None or ref2 is None:
            return False
        return len(self._local_repo.diff(self._local_repo.get(ref1), self._local_repo.get(ref2))) == 0

    def get_head(self, name):
        if name in self._local_repo.listall_branches():
            return self._local_repo.lookup_branch(name)
        return None

    def get_importer_head(self, name):
        name = 'importer/%s' % name
        if name in self._local_repo.listall_branches():
            return self._local_repo.lookup_branch(name)
        return None

    def tag_exists(self, tag):
        try:
            return self._local_repo.lookup_reference('refs/tags/%s' % tag)
        except (KeyError, ValueError):
            return None

    @staticmethod
    def tag_commit_hash_equals(tag, ref):
        return str(self.tag_exists(tag).peel().id) == str(self._local_repo.lookup_reference(ref).peel().id)

    @staticmethod
    def import_tag(version):
        return 'import/%s' % git_dsc_commit_tag(version)

    @staticmethod
    def upload_tag(version):
        return 'upload/%s' % git_dsc_commit_tag(version)

    @staticmethod
    def orphan_tag(version):
        return 'orphan/%s' % git_dsc_commit_tag(version)

    def get_import_tag(self, version):
        return self.tag_exists(self.import_tag(version))

    def get_upload_tag(self, version):
        return self.tag_exists(self.upload_tag(version))

    def nearest_import_tag(self, commit):
        return self._local_repo.describe(
                   committish=self._local_repo.get(commit),
                   describe_strategy=pygit2.GIT_DESCRIBE_TAGS,
                   pattern='import/*',
                   abbreviated_size=0
                                        )

    def get_commit_authorship(self, ref, patch_overrides):
        try:
            cp = subprocess.run(
                'git show %s:debian/changelog | dpkg-parsechangelog -l- -SMaintainer' % ref,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
                check=True,
                shell=True,
                env=self._env)
            author = cp.stdout.strip()
            cp = subprocess.run(
                'git show %s:debian/changelog | dpkg-parsechangelog -l- -SDate' % ref,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
                check=True,
                shell=True,
                env=self._env)
            date = cp.stdout.strip()
        except subprocess.CalledProcessError:
            try:
                cp = subprocess.run(
                    'git show %s:debian/changelog | grep -m1 \'^--\' | sed \'s/ -- \(.*\)  .*/\1/\'' % ref,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    shell=True,
                    env=self._env)
                author = cp.stdout.strip()
                cp = subprocess.run(
                    'git show %s:debian/changelog | grep -m1 \'^--\' | sed \'s/ -- \(.*\)  \(.*\)/\2/\'' % ref,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    shell=True,
                    env=self._env)
                date = cp.stdout.strip()
            except subprocess.CalledProcessError:
                try:
                    cp = self.run_command_in_patched_tree(ref,
                                                          patch_overrides,
                                                          'dpkg-parsechangelog -SMaintainer'
                                                         )
                    author = cp.stdout.strip()
                    cp = self.run_command_in_patched_tree(ref,
                                                          patch_overrides,
                                                          'dpkg-parsechangelog -SMaintainer'
                                                         )
                    date = cp.stdout.strip()
                except:
                    logging.error('Cannot get commit authorship for %s' % ref)
                    sys.exit(1)

        m = re.match(r'(?P<name>.*) <(?P<email>.*)>', author)
        return (m.group('name'), m.group('email'), date)

    def get_commit_environment(self, ref, spi, patch_overrides):
        author_name, author_email, author_date = self.get_commit_authorship(ref, patch_overrides)
        if spi.date_published is None:
            # XXX: is this a good fallback?
            committer_date = author_date
        else:
            # this matters more with versions being present in multiple
            # trees
            committer_date = str(spi.date_published)
        return {'GIT_AUTHOR_NAME':author_name,
                'GIT_AUTHOR_EMAIL':author_email,
                'GIT_AUTHOR_DATE':author_date,
                'GIT_COMMITTER_NAME':'usd-importer',
                'GIT_COMMITTER_EMAIL':'ubuntu-server@lists.ubuntu.com',
                'GIT_COMMITTER_DATE':committer_date}

    def update_importer_head_to_commit(self, head_name, commit_hash):
        head_name = 'importer/%s' % head_name
        if head_name not in self._local_repo.listall_branches():
            # first commit in this series
            self._local_repo.create_branch(head_name, self._local_repo.get(commit_hash))
        else:
            self._local_repo.lookup_branch(head_name).set_target(commit_hash)

    def update_head_to_commit(self, head_name, commit_hash):
        if head_name not in self._local_repo.listall_branches():
            # first commit in this series
            self._local_repo.create_branch(head_name, self._local_repo.get(commit_hash))
        else:
            self._local_repo.lookup_branch(head_name).set_target(commit_hash)

    def clean_repository_state(self):
        # in case a local patch was applied as a fixup, reset the
        # working tree
        subprocess.run(
             ['git', 'checkout', '--orphan', 'master'],
             stdout=subprocess.DEVNULL,
             stderr=subprocess.DEVNULL,
             check=True,
             env=self._env)
        subprocess.run(
             ['git', 'reset', '--hard'],
             stdout=subprocess.DEVNULL,
             stderr=subprocess.DEVNULL,
             check=True,
             env=self._env)
        subprocess.run(
             ['git', 'clean', '-f', '-d'],
             stdout=subprocess.DEVNULL,
             stderr=subprocess.DEVNULL,
             check=True,
             env=self._env)

    def commit_import(self, publish_parent_commit, changelog_parent_commit, tree_hash, spi, patch_overrides):
        tag = None

        _, _, pretty_head_name = spi.head_name.partition('importer/')

        if publish_parent_commit is None and \
            changelog_parent_commit is None and \
            spi.head_name in self._local_repo.listall_branches():
            tag = self.orphan_tag(spi.version)
        elif self.get_import_tag(spi.version) is None:
            tag = self.import_tag(spi.version)
        raw_changelog_entry = ''
        if changelog_parent_commit is not None:
            cp = subprocess.run(
                        ['git', 'diff-tree', '-p', changelog_parent_commit, tree_hash, '--', 'debian/changelog'],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        universal_newlines=True,
                        check=True,
                        env=self._env
                        )
            raw_changelog_entry = cp.stdout.strip()
        elif publish_parent_commit is not None:
            cp = subprocess.run(
                        ['git', 'diff-tree', '-p', publish_parent_commit, tree_hash, '--', 'debian/changelog'],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        universal_newlines=True,
                        check=True,
                        env=self._env
                        )
            raw_changelog_entry = cp.stdout.strip()
        changelog_entry = ''
        changelog_prefix = ''
        newest_entry_found = False
        for line in raw_changelog_entry.split('\n'):
            if not line.startswith('+'):
                # in case there are stray changelog changes, just take
                # the first complete section of changelog additions
                if newest_entry_found:
                    break
                continue
            newest_entry_found = True
            line = re.sub('^[+]', '', line)
            if not line.startswith('  '):
                continue
            changelog_entry += '%s\n' % line
        if len(changelog_entry) > 0:
            changelog_prefix = '\n\nNew changelog entries:\n'
        commit_tree = ['git', 'commit-tree', tree_hash, '-m', 'Import version %s to %s\n\nImported using usd-importer.%s%s' % (spi.version, pretty_head_name, changelog_prefix, changelog_entry)]
        if publish_parent_commit is not None:
            commit_tree += ['-p', publish_parent_commit]
        if changelog_parent_commit is not None:
            commit_tree += ['-p', changelog_parent_commit]
        commit_env = self._env
        commit_env.update(self.get_commit_environment(tree_hash, spi, patch_overrides))
        cp = subprocess.run(
                    commit_tree,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    env=commit_env
                    )
        commit_hash = cp.stdout.strip()
        self.update_head_to_commit(spi.head_name, commit_hash)

        logging.info('Committed import of %s as %s in %s',
                     spi.version, commit_hash, pretty_head_name
                    )

        if tag is not None:
            # should be annotated to use create_tag API
            logging.info('Creating tag %s pointing to %s', tag, commit_hash)
            subprocess.run(
                    ['git', 'tag', tag, commit_hash],
                    check=True,
                    env=self._env)

    @staticmethod
    def version_compare(a, b):
        if a is None:
            if b is None:
                return 0
            return -1
        if b is None:
            return 1
        return debian.debian_support.version_compare(a, b)

    def get_versions_from_changelog(self, treeish, patch_overrides):
        try:
            cp = subprocess.run(
                'git show %s:debian/changelog | dpkg-parsechangelog -l- --format rfc822 -SVersion --all' % treeish,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
                check=True,
                shell=True,
                env=self._env
                )
        except subprocess.CalledProcessError:
            try:
                cp = subprocess.run(
                     'git show %s:debian/changelog | grep \'^\S\' | sed \'s/.*(\(.*\)).*/\1/\'' % treeish,
                     stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL,
                     universal_newlines=True,
                     check=True,
                     shell=True,
                     env=self._env
                     )
            except subprocess.CalledProcessError:
                try:
                    cp = self.run_command_in_patched_tree(treeish,
                                                          patch_overrides,
                                                          'dpkg-parsechangelog --format rfc822 -SVersion --all'
                                                         )
                except:
                    logging.error(
                        'Unable to parse %s:debian/changelog' %
                        treeish
                        )
                    sys.exit(1)
        versions = list()
        for version in cp.stdout.splitlines():
            version = version.strip()
            if len(version) > 0:
                versions.append(version)
        return versions

    def version_is_tagged(self, version):
        # cache if this version already been imported?
        tag = self.get_import_tag(version)
        return tag is not None

    # returns the result of the command
    def run_command_in_patched_tree(self, treeish, patch_overrides, cmd):
        # given a command, setup a working tree starting at treeish
        # apply the patch to the local tree, but don't commit it
        work_dir = tempfile.mkdtemp()
        self._local_repo.checkout_tree(self._local_repo.get(treeish),
                                       directory=work_dir)

        oldcwd = os.getcwd()
        os.chdir(work_dir)

        logging.debug('Running "%s" in %s against treeish %s' %
              (cmd,
               work_dir,
               treeish
              )
             )

        # extract version from treeish's debian/changelog manually, in
        # case the changelog is wholly unparseable
        with open('debian/changelog', 'r') as changelog:
            first_line = changelog.readline()
            m = re.match(
                    r'.*\((?P<version>\S*)\).*',
                    first_line
                    )
            if m is None:
                raise PatchException('What to do if changelog is this bad?')
            version = m.group('version')

        # examine patch_overrides for applicable patches
        patch_found = False
        for patch_override in patch_overrides:
            # - indicates open endpoint. not sure it makes sense for
            # end, but doesn't hurt, technically
            if ((patch_override['start_version'] == '-' or
                 self.version_compare(str(version),
                             patch_override['start_version']) >= 0) and
                (patch_override['end_version'] == '-' or
                 self.version_compare(str(version),
                             patch_override['end_version']) < 0)
               ):
                # first try the path as given, if it fails, try relative
                # to the path the overrides file lives in
                try:
                    with open(patch_override['patchpath']) as f:
                        subprocess.run(
                             'patch -p1 < %s' % f.name,
                             check=True,
                             shell=True,
                             env=self._env
                             )
                    patch_found = True
                except FileNotFoundError:
                    logging.error('Unable to find patch file %s' % patch_override['patch'])
                    raise PatchException
        if not patch_found:
            raise PatchException

        # Run command in resulting tree and return result
        cp = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            universal_newlines=True,
            check=True,
            shell=True,
            env=self._env
            )

        os.chdir(oldcwd)
        shutil.rmtree(work_dir)

        return cp

    # imports a package based upon source package information
    def import_spi(self, spi, parent_overrides, patch_overrides):
        srcpkg = spi.archive_srcpkg
        _, _, pretty_head_name = spi.head_name.partition('importer/')

        print('Importing %s to %s' % (spi.version, pretty_head_name))
        tip_head = self.get_head(spi.head_name)

        for i in range(3):
            try:
                srcpkg.pull()
            except DownloadError as e:
                print("Failed to pull down source (attempt %d/3)" % (i+1))
                if i >= 2:
                    raise e

        self.clean_repository_state()

        # relies on this API being present, handle error if not?
        cp = subprocess.run(
             ['git', 'dsc-commit', '--tree-only', srcpkg.dsc_pathname],
             stdout=subprocess.PIPE,
             stderr=subprocess.DEVNULL,
             universal_newlines=True,
             check=True,
             env=self._env)
        import_tree_hash = cp.stdout.strip()
        logging.info('Imported version %s as tree %s',
                     spi.version, import_tree_hash
                    )

        oldcwd = os.getcwd()

        changelog_version, previous_changelog_version = \
            self.get_changelog_versions_from_treeish(import_tree_hash,
                                                     patch_overrides,
                                                    )

        logging.info(
            'Found changelog version %s, previous version %s '
            'in newly imported tree' %
            (changelog_version, previous_changelog_version)
            )

        # sanity check on spph and d/changelog agreeing on the latest version
        assert spi.version == changelog_version, (
            'source pkg version: {} != changelog version: {}'.format(
                spi.version, changelog_version))

        tip_version = None
        # check if the version to import has already been imported to
        # this head
        if tip_head is not None:
            if self.treeishs_identical(
                    import_tree_hash, str(tip_head.peel().id)
                ):
                logging.warn('%s is identical to %s',
                             pretty_head_name, spi.version
                            )
                return
            tip_version, _ = self.get_changelog_versions_from_treeish(str(tip_head.peel().id), patch_overrides)

        logging.info('Tip version is %s', tip_version)

        publish_parent_commit = None
        changelog_parent_commit = None

        if spi.version in parent_overrides:
            logging.info('%s is specified in the parent override file.' %
                         spi.version
                        )

            if self.version_is_tagged(parent_overrides[spi.version]['publish_parent']):
                # sanity check that version from d/changelog of the
                # tagged commit matches ours
                publish_parent_tag = self.get_import_tag(
                    parent_overrides[spi.version]['publish_parent']
                    )
                parent_publish_version, _ = \
                    self.get_changelog_versions_from_treeish(str(publish_parent_tag.peel().id), patch_overrides)
                if parent_publish_version != parent_overrides[spi.version]['publish_parent']:
                    logging.error('Found a tag corresponding to '
                                  'version %s, but d/changelog '
                                  'version (%s) differs. Will '
                                  'orphan commit.' % (
                                  spi.version,
                                  parent_publish_version
                                  )
                                 )
                else:
                    publish_parent_commit = str(publish_parent_tag.peel().id)
                    logging.info('Overriding publish parent (tag) to %s', publish_parent_tag.name)
            else:
                if parent_overrides[spi.version]['publish_parent'] == '-':
                    logging.info('Not setting publish parent as '
                                 'specified in override file.'
                                )
                else:
                    logging.error('Specified publish parent override '
                                  '(%s) for version (%s) not found in tags. '
                                  'Unable to proceed.' % (
                                   parent_overrides[spi.version]['publish_parent'],
                                   spi.version
                                   )
                                  )
                    sys.exit(1)

            if self.version_is_tagged(parent_overrides[spi.version]['changelog_parent']):
                # sanity check that version from d/changelog of the
                # tagged commit matches ours
                changelog_parent_tag = self.get_import_tag(
                    parent_overrides[spi.version]['changelog_parent']
                    )
                parent_changelog_version, _ = \
                    self.get_changelog_versions_from_treeish(str(changelog_parent_tag.peel().id), patch_overrides)
                if parent_changelog_version != parent_overrides[spi.version]['changelog_parent']:
                    logging.error('Found a tag corresponding to '
                                  'version %s, but d/changelog '
                                  'version (%s) differs. Will '
                                  'orphan commit.' % (
                                  spi.version,
                                  parent_changelog_version
                                  )
                                 )
                else:
                    changelog_parent_commit = str(changelog_parent_tag.peel().id)
                    logging.info('Overriding changelog parent (tag) to %s', changelog_parent_tag.name)
            else:
                if parent_overrides[spi.version]['changelog_parent'] == '-':
                    logging.info('Not setting changelog parent as '
                                 'specified in override file.'
                                )
                else:
                    logging.error('Specified changelog parent override '
                                  '(%s) for version (%s) not found in tags. '
                                  'Unable to proceed.' % (
                                   parent_overrides[spi.version]['changelog_parent'],
                                   spi.version
                                   )
                                  )
                    sys.exit(1)
        else:
            # Get parent from publishing history (which is the last
            # published version in the corresponding series)
            if tip_head is None:
                 parent_head = self.get_head(spi.parent_head_name)
                 if parent_head is not None:
                     logging.info('Publishing parent (tag) is %s',
                         self.nearest_import_tag(str(parent_head.peel().id))
                         )
                     publish_parent_commit = str(parent_head.peel().id)
            else:
                 logging.info('Publishing parent (tag) is %s',
                     self.nearest_import_tag(str(tip_head.peel().id)))
                 publish_parent_commit = str(tip_head.peel().id)

            if self.version_compare(str(srcpkg.version), tip_version) <= 0:
                logging.warn('Version to import (%s) is before %s tip (%s)',
                              spi.version, pretty_head_name, tip_version
                             )

            # Walk changelog backwards until we find an imported version
            import_tree_versions = self.get_versions_from_changelog(import_tree_hash,
                                                                    patch_overrides,
                                                                   )
            for version in import_tree_versions:
                if self.version_is_tagged(version):
                    changelog_parent_tag = self.get_import_tag(version)
                    # sanity check that version from d/changelog of the
                    # tagged parent matches ours
                    parent_changelog_version, _ = \
                        self.get_changelog_versions_from_treeish(str(changelog_parent_tag.peel(pygit2.Tree).id), patch_overrides)
                    if parent_changelog_version != version:
                        logging.error('Found a tag corresponding to '
                                      'version %s, but d/changelog '
                                      'version (%s) differs. Will '
                                      'orphan commit.' % (
                                      version,
                                      parent_changelog_version
                                      )
                                     )
                    else:
                        changelog_parent_commit = str(changelog_parent_tag.peel().id)
                        logging.info('Changelog parent (tag) is %s', self.nearest_import_tag(str(changelog_parent_tag.peel().id)))
                    break

        # If the two parents are tree-identical, then favor publication
        # history. This deals with copy-forwards between series and with
        # syncs.
        if self.treeishs_identical(publish_parent_commit, changelog_parent_commit):
            changelog_parent_commit = None

        # check if the version to import has already been uploaded to
        # this head -- we leverage the above code to perform a 'dry-run'
        # of the import tree, to obtain the (up to) two parents
        upload_tag = self.tag_exists(self.upload_tag(spi.version))
        import_tag = self.tag_exists(self.import_tag(spi.version))
        if upload_tag and not import_tag:
            if str(upload_tag.peel().tree.id) != import_tree_hash:
                logging.warn('Found upload tag %s, '
                             'but the corresponding tree '
                             'does not match the published '
                             'version. Will import %s as '
                             'normal, ignoring the upload tag.',
                             upload_tag, spi.version
                            )
                sys.exit(1)
            else:
                if publish_parent_commit is not None:
                    try:
                        subprocess.run(
                             ['git', 'merge-base', '--is-ancestor', publish_parent_commit, str(upload_tag.peel().id)],
                             stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL,
                             universal_newlines=True,
                             check=True,
                             env=self._env)
                        print('publish parent is ancestor of upload tag')
                        publish_parent_commit = None
                    except subprocess.CalledProcessError as e:
                        if e.returncode != 1:
                            raise

                if changelog_parent_commit is not None:
                    try:
                        subprocess.run(
                             ['git', 'merge-base', '--is-ancestor', changelog_parent_commit, str(upload_tag.peel().id)],
                             stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL,
                             universal_newlines=True,
                             check=True,
                             env=self._env)
                        print('changelog parent is ancestor of upload tag')
                        changelog_parent_commit = None
                    except subprocess.CalledProcessError as e:
                        if e.returncode != 1:
                            raise

                # if both are none, then we know the parenting is already good, tag, move head
                if publish_parent_commit is None:
                    if changelog_parent_commit is None:
                        commit_hash = str(upload_tag.peel().id)

                        self.update_head_to_commit(spi.head_name, commit_hash)

                        logging.info('Committed import of %s as %s in %s',
                                     spi.version, str(upload_tag.peel().id), pretty_head_name
                                    )

                        # should be annotated to use create_tag API
                        tag = self.import_tag(spi.version)
                        logging.info('Creating tag %s pointing to %s', tag, commit_hash)
                        subprocess.run(
                                ['git', 'tag', self.import_tag(spi.version), commit_hash],
                                check=True,
                                env=self._env)
                        return
                    # if only one is good
                    else:
                        publish_parent_commit = changelog_parent_commit
                        changelog_parent_commit = str(upload_tag.peel().id)
                else:
                    if changelog_parent_commit is None:
                        changelog_parent_commit = str(upload_tag.peel().id)

        self.commit_import(
            publish_parent_commit,
            changelog_parent_commit,
            import_tree_hash,
            spi,
            patch_overrides
            )


class USDSourcePackageInformation:
    def __init__(self, spphr):
        self._spphr = spphr
        self._pkgname = self.spphr.source_package_name
        self._version = self.spphr.source_package_version

        if self.distribution.name.lower() == 'ubuntu':
            func = UbuntuSourcePackage
        else:
            func = DebianSourcePackage

        self._archive_srcpkg = func(package=self._pkgname,
                                    version=self._version,
                                    quiet=True)

    @property
    def spphr(self):
        return self._spphr

    @property
    def version(self):
        return self._version

    @property
    def name(self):
        return self._pkgname

    @property
    def archive_srcpkg(self):
        return self._archive_srcpkg

    @property
    def series(self):
        return self._spphr.distro_series

    @property
    def parent_series(self):
        return self._spphr.distro_series.previous_series

    @property
    def distribution(self):
        return self._spphr.distro_series.distribution

    @property
    def date_published(self):
        return self._spphr.date_published

    @property
    def pocket(self):
        return self._spphr.pocket

    @property
    def head_name(self):
        if self._spphr.pocket.lower() == 'release':
            head_name = 'importer/%s/%s' % (
            self.distribution.name.lower(),
            self.series.name.lower(),
            )
        else:
            head_name = 'importer/%s/%s-%s' % (
            self.distribution.name.lower(),
            self.series.name.lower(),
            self.pocket.lower()
            )
        return head_name

    @property
    def parent_head_name(self):
        if self.parent_series == None:
            return None
        if self.pocket.lower() == 'release':
            # release pockets descend from prior series
            head_name = 'importer/%s/%s' % (
            self.distribution.name.lower(),
            self.parent_series.name.lower()
            )
        else:
            # non-release pockets descend from release
            head_name = 'importer/%s/%s' % (
            self.distribution.name.lower(),
            self.series.name.lower()
            )
        return head_name

class NoPublicationHistoryException(Exception):
    pass

class PatchException(Exception):
    pass

# An abstraction of an information source about source packages
class USDSourceInformation:
    launchpad = Launchpad.login_anonymously('usd-importer', 'production', version='devel')
    def __init__(self, dist_name, pkgname):
        self.dist = self.launchpad.distributions[dist_name]
        self.pkgname = pkgname

    @staticmethod
    def _head_version_is_equal(head_versions, spi):
        try:
            if (head_versions[spi.head_name]['version'] == spi.version and
                (spi.date_published is None or
                 int(spi.date_published.timestamp()) == head_versions[spi.head_name]['head'].peel().commit_time)
                ):
                 return True
            return False
        except KeyError:
            return False

    @property
    def current_series_name(self):
        return self.dist.current_series.name

    def launchpad_versions_published_after(self, head_versions):
        args = {
                'exact_match':True,
                'source_name':self.pkgname,
                'order_by_date':True,
               }

        # we have the date of the commit too, so we can double-check
        # that it matches
        # iterate from the newest to oldest publish
        # if published version is != corresponding head's version
        #     save off publish
        # once we see the first version matching exactly a head, we
        # assume that all prior versions have been imported/uploaded and
        # so we start the following loop from there
        # this favors (performance-wise) updating an existing tree, but
        # that's the expected use-case.

        # do not do a sanity check on versions less than the head
        # versions, as there are cases (clamav 0.91.2-3ubuntu2.2~feisty1
        # in feisty-backports of a 'next' version being prior in the
        # ordering)
        spph = self.dist.main_archive.getPublishedSources(**args)
        # Sanity check that the passed in srcpkg name has a publication
        # history
        if len(spph) == 0:
            raise NoPublicationHistoryException
        if len(head_versions) > 0:
            _spph = list()
            for spphr in spph:
                spi = USDSourcePackageInformation(spphr)
                if self._head_version_is_equal(head_versions, spi):
                    break
                _spph.append(spphr)
            spph = _spph
        spph_iter = reversed(spph)

        seen_versions = list()
        for srcpkg in spph_iter:
            # skip carried forward versions between series/pocket
            if (
                srcpkg.source_package_version,
                srcpkg.distro_series,
                srcpkg.pocket,
                srcpkg.date_published
               ) \
                 in seen_versions:
                continue
            seen_versions.append(
                (
                srcpkg.source_package_version,
                srcpkg.distro_series,
                srcpkg.pocket,
                srcpkg.date_published
                )
               )
            yield USDSourcePackageInformation(srcpkg)
        raise StopIteration

def parse_args():
    parser = argparse.ArgumentParser(
        description='Update a launchpad git tree based upon the state of the '
                    'Ubuntu and Debian archives',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('package', type=str,
                        help='Which package to update in the git tree')
    parser.add_argument('-o', '--lp-owner', type=str,
                        help='Which launchpad user\'s tree to update',
                        default='ubuntu-server-dev')
    parser.add_argument('-l', '--lp-user', type=str,
                        help='Specify the Launchpad user to use',
                        default=getpass.getuser())
    parser.add_argument('--no-push', action='store_true',
                        help='Do not push to the remote')
    parser.add_argument('--no-clean', action='store_true',
                        help='Do not clean the temporary directory')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Increase verbosity')
    parser.add_argument('-d', '--directory', type=str,
                        help='Use git repository at specified location rather '
                             'than a temporary directory (implies --no-clean). '
                             'Will create the local repository if needed.')
    parser.add_argument('-P', '--parentfile', type=str,
                        help='File specifying parent-child relationship '
                             'overrides as: '
                             '<pkgname> <child version> <parent1 version> <parent2 version> '
                             'with one override per line. If not specified, '
                             'will search for a file named parent_overrides.txt '
                             'in the script\'s package.',
                             default=pkg_resources.resource_filename(
                                 'usd',
                                 'parent_overrides.txt'
                                                                    )
                       )
    parser.add_argument('-T', '--patchfile', type=str,
                        help='File specifying patch(es) to apply to '
                             'certain versions to fix parse errors: '
                             '<distribution>/<pkgname> <inclusive start version> <exclusive end version> <path to patch> '
                             'with one patch per line. \'-\' indicates '
                             'no limit. If not specified, '
                             'will search for a file named patch_overrides.txt '
                             'in the script\'s package.',
                             default=pkg_resources.resource_filename(
                                 'usd',
                                 'patch_overrides.txt'
                                                                    )
                       )
    return parser.parse_args()

def srcpkg_version_compare(x, y):
    return debian.debian_support.version_compare(x.source_package_version, y.source_package_version)

def git_dsc_commit_tag(version):
    # taken from http://dep.debian.net/deps/dep14/
    return str(version).replace('~', '_').replace(':', '%')

def cleanup(no_clean, local_dir):
    if not no_clean:
        shutil.rmtree(local_dir)
    else:
        print('Leaving %s as directed' % local_dir)

def parse_parentfile(pkgname, parentfile):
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
                if m.group('pkgname') != pkgname:
                    continue
                parent_overrides[m.group('childversion')] = {
                    'publish_parent':m.group('parent1version'),
                    'changelog_parent':m.group('parent2version')
                    }
    except FileNotFoundError:
        pass
    return parent_overrides

def parse_patchfile(pkgname, patchfile):
    patch_overrides = list()
    try:
        with open(patchfile) as f:
            for line in f:
                if line.startswith('#'):
                    continue
                m = re.match(
                    r'(?P<distribution>\S*)/(?P<pkgname>\S*)\s*(?P<startversion>\S*)\s*(?P<endversion>\S*)\s*(?P<patch>\S*)',
                    line
                    )
                if m is None:
                    continue
                if m.group('pkgname') != pkgname:
                    continue
                patch = m.group('patch')
                patchpath = patch
                if not os.path.isfile(patch):
                    patchpath = os.path.join(os.path.dirname(patchfile), patch)
                patch_overrides.append({
                    'distribution':m.group('distribution'),
                    'start_version':m.group('startversion'),
                    'end_version':m.group('endversion'),
                    'patch':m.group('patch'),
                    'patchpath':patchpath
                    })
    except FileNotFoundError:
        pass
    return patch_overrides

def main():
    args = parse_args()
    pkgname = args.package
    owner = args.lp_owner
    user = args.lp_user
    no_clean = args.no_clean
    if args.directory is not None:
        no_clean = True
    no_push = args.no_push

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG)

    parent_overrides = parse_parentfile(pkgname,
                                        os.path.abspath(args.parentfile)
                                       )
    patch_overrides = parse_patchfile(pkgname,
                                      os.path.abspath(args.patchfile)
                                     )

    remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                  (owner, pkgname))

    local_repo = USDGitRepository(pkgname,
                                  args.directory,
                                  remote_url,
                                  owner,
                                  user)

    atexit.register(cleanup, no_clean, local_repo.local_dir)

    debian_source_information = USDSourceInformation('debian', pkgname)
    ubuntu_source_information = USDSourceInformation('ubuntu', pkgname)

    debian_head_versions = local_repo.get_imported_heads_and_versions('debian')
    for head_name in sorted(debian_head_versions):
        _, _, pretty_head_name = head_name.partition('importer/')
        logging.info('Last imported %s version is %s',
            pretty_head_name,
            debian_head_versions[head_name]['version']
            )

    ubuntu_head_versions = local_repo.get_imported_heads_and_versions('ubuntu')
    for head_name in sorted(ubuntu_head_versions):
        _, _, pretty_head_name = head_name.partition('importer/')
        logging.info('Last imported %s version is %s',
            pretty_head_name,
            ubuntu_head_versions[head_name]['version']
            )

    oldcwd = os.getcwd()
    os.chdir(local_repo.local_dir)

    history_found = []
    for distname, versions, dist_sinfo in (
            ("debian", debian_head_versions, debian_source_information),
            ("ubuntu", ubuntu_head_versions, ubuntu_source_information)):
        try:
            for srcpkg_information in \
                    dist_sinfo.launchpad_versions_published_after(versions):
                local_repo.import_spi(srcpkg_information, parent_overrides,
                                      [x for x in patch_overrides if x['distribution'] == distname]
                                     )
            history_found.append(distname)
        except NoPublicationHistoryException:
            logging.warning("No publication history found for %s in %s. ",
                            pkgname, distname)

    if len(history_found) == 0:
        logging.error("No publication history for '%s' in debian or ubuntu."
                      "  Wrong source package name?", pkgname)
        sys.exit(1)

    devel_series = ubuntu_source_information.current_series_name
    devel_head = local_repo.get_importer_head('ubuntu/%s-proposed' % devel_series)
    if devel_head is None:
        devel_head = local_repo.get_importer_head('ubuntu/%s' % devel_series)
    local_repo.update_importer_head_to_commit("ubuntu/devel",
                                     str(devel_head.peel().id))

    os.chdir(oldcwd)

    local_repo.garbage_collect()

    if no_push:
        print('Not pushing to remote as specified')
    else:
        local_repo.push(remote_url, user)
