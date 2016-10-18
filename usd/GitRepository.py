from enum import Enum, unique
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
    pkg = 'python3-ubuntutools'
    from ubuntutools.archive import DownloadError
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


class PatchException(Exception):
    pass


@unique
class ChangelogField(Enum):
    version = 1
    previous_version = 2
    maintainer = 3
    date = 4
    all_versions = 5


class USDGitRepository:
    def __init__(self, local_dir, remote_url):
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

    def push(self, remote_url):
        push_url = "git+ssh://%s@%s" % remote_url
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

    # returns a subprocess.run return value
    def parse_changelog_field_in_treeish(self, treeish, field, patch_overrides):
        # in each case:
	# parse_params is what is passed on to dpkg-parsechangelog
        # shell_cmd is a suitable shell sequence to pipe the changelog
        # through to achieve the same
        if field is ChangelogField.version:
            parse_params = '-n1 -SVersion'
            shell_cmd = 'grep -m1 \'^\S\' | sed \'s/.*(\(.*\)).*/\1/\''
        elif field is ChangelogField.previous_version:
            parse_params = '-n1 -o1 -SVersion'
            shell_cmd = 'grep -m1 \'^\S\' | tail -1 | sed \'s/.*(\(.*\)).*/\1/\''
        elif field is ChangelogField.maintainer:
            parse_params = '-SMaintainer'
            shell_cmd = 'grep -m1 \'^--\' | sed \'s/ -- \(.*\)  \(.*\)/\1/\''
        elif field is ChangelogField.date:
            parse_params = '-SDate'
            shell_cmd = 'grep -m1 \'^--\' | sed \'s/ -- \(.*\)  \(.*\)/\2/\''
        elif field is ChangelogField.all_versions:
            parse_params = '--format rfc822 -SVersion --all'
            shell_cmd = 'grep \'^\S\' | sed \'s/.*(\(.*\)).*/\1/\''
        else:
            raise Exception('Unknown changelog field %s' % field)

        try:
            cp = subprocess.run(
                'git show %s:debian/changelog | dpkg-parsechangelog -l- %s' % (treeish, parse_params),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
                check=True,
                shell=True,
                env=self._env)
        except subprocess.CalledProcessError:
            try:
                cp = subprocess.run(
                    'git show %s:debian/changelog | %s' % (treeish, shell_cmd),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    universal_newlines=True,
                    check=True,
                    shell=True,
                    env=self._env)
            except subprocess.CalledProcessError:
                try:
                    cp = self.run_command_in_patched_tree(treeish,
                                                          patch_overrides,
                                                          'dpkg-parsechangelog %s' % parse_params
                                                         )
                except:
                    raise Exception('Unable to parse changelog')

        return cp

    def get_changelog_versions_from_treeish(self, treeish, patch_overrides=list()):
        current_version = None
        last_version = None
        if treeish is not None:
            try:
                cp = self.parse_changelog_field_in_treeish(treeish, ChangelogField.version, patch_overrides)
                current_version = cp.stdout.strip()
                cp = self.parse_changelog_field_in_treeish(treeish, ChangelogField.previous_version, patch_overrides)
                last_version = cp.stdout.strip()
            except:
                logging.exception('Cannot get changelog versions')
                sys.exit(1)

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

    def treeishs_identical(self, treeish1, treeish2):
        if treeish1 is None or treeish2 is None:
            return False
        return len(self._local_repo.diff(self._local_repo.get(treeish1), self._local_repo.get(treeish2))) == 0

    def get_head_by_name(self, name):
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
    def git_dsc_commit_tag(version):
        # taken from http://dep.debian.net/deps/dep14/
        return str(version).replace('~', '_').replace(':', '%')

    @staticmethod
    def import_tag(version):
        return 'import/%s' % USDGitRepository.git_dsc_commit_tag(version)

    @staticmethod
    def upload_tag(version):
        return 'upload/%s' % USDGitRepository.git_dsc_commit_tag(version)

    @staticmethod
    def orphan_tag(version):
        return 'orphan/%s' % USDGitRepository.git_dsc_commit_tag(version)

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
            cp = self.parse_changelog_field_in_treeish(ref, ChangelogField.maintainer, patch_overrides)
            author = cp.stdout.strip()
            cp = self.parse_changelog_field_in_treeish(ref, ChangelogField.date, patch_overrides)
            date = cp.stdout.strip()
        except:
            logging.exception('Cannot get commit authorship for %s' % ref)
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
        i = 0
        for line in raw_changelog_entry.split('\n'):
            # skip the header lines
            if i < 4:
                i += 1
                continue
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
            cp = self.parse_changelog_field_in_treeish(treeish, ChangelogField.all_versions, patch_overrides)
        except:
            logging.exception('Cannot get all versions from changelog')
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
        tip_head = self.get_head_by_name(spi.head_name)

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
                 parent_head = self.get_head_by_name(spi.parent_head_name)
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
