### XXX: can we reduce number of calls to dpkg-parsechangelog
### XXX: is any of this data in lp already?

from enum import Enum, unique
import copy
import functools
import logging
import os
import re
import shutil
from subprocess import CalledProcessError
import sys
import tempfile
import time
from usd.version import VERSION
from usd.run import run, runq, decode_binary
try:
    pkg = 'python3-debian'
    import debian
    pkg = 'python3-pygit2'
    import pygit2
except ImportError:
    logging.error('Is %s installed?', pkg)
    sys.exit(1)


def memoize(obj):
    cache = obj.cache = {}

    @functools.wraps(obj)
    def memoizer(*args, **kwargs):
        key = str(args) + str(kwargs)
        if key not in cache:
            cache[key] = obj(*args, **kwargs)
        else:
            logging.debug("Cache hit on %s %s = %s", str(args),
                          str(kwargs),
                          cache[key][:30].replace("\n", "\\n") + "..")
        return cache[key]
    return memoizer


class SourceExtractionException(Exception):
    """Trivial exception class for source-extracting errors"""
    pass


@unique
class ChangelogField(Enum):
    """Trivial enum for specifying fields to extract from
    debian/changelog
    """
    version = 1
    previous_version = 2
    maintainer = 3
    date = 4
    all_versions = 5


class USDGitRepository:
    """A class for interacting with an importer git repository

    This class attempts to put all objects it manipulates in an
    'lpusip/' namespace. It also uses tags in one of three namespaces:
    'import/' for successfully imported published versions (these are
    created by the importer); 'upload/' for uploaded version by Ubuntu
    developers (these are understood by the importer and are aliased by
    import/ tags when succesfully imported); and 'orphan/' for published
    versions for which no parents can be found (these are also created
    by the importer).
    """

    def __init__(self, local_dir, fetch_proto, parent_overrides_filename=None):
        if local_dir is None:
            self._local_dir = tempfile.mkdtemp()
        else:
            local_dir = os.path.abspath(local_dir)
            try:
                os.mkdir(local_dir)
            except FileExistsError:
                local_dir_list = os.listdir(local_dir)
                if local_dir_list and '.git' not in local_dir_list:
                    logging.error('Specified directory %s must either '
                                  'be empty or have been previously '
                                  'imported to.', local_dir)
                    sys.exit(1)
            self._local_dir = local_dir

        self._local_repo = pygit2.init_repository(self._local_dir)

        self._env = os.environ.copy()
        self._env['GIT_DIR'] = self._local_repo.path
        self._env['GIT_WORK_TREE'] = self._local_dir

        self.set_git_attributes()

        self.parent_overrides = None
        self.parentfile = parent_overrides_filename
        self.fetch_proto = fetch_proto

    def create_orphan_branch(self, branch_name, msg):
        if self.get_head_by_name(branch_name) is None:
            self.git_run(['checkout', '--orphan', branch_name])
            self.git_run(['commit', '--allow-empty', '-m', msg])
            self.git_run(['checkout', '--orphan', 'master'])

    def ensure_importer_branches_exist(self):
        self.create_orphan_branch('lpusip/importer/ubuntu/dsc', 'Initial DSC branch.')
        self.create_orphan_branch('lpusip/importer/debian/dsc', 'Initial DSC branch.')
        self.create_orphan_branch('do-not-push', 'Initial upstream branch.')
        self.create_orphan_branch('lpusip/importer/ubuntu/pristine-tar',
                                  'Initial Ubuntu pristine-tar branch.'
                                 )
        self.create_orphan_branch('lpusip/importer/debian/pristine-tar',
                                  'Initial Debian pristine-tar branch.'
                                 )

    def set_git_attributes(self):
        git_attr_path = os.path.join(self.local_repo.path,
                                     'info',
                                     'attributes'
                                    )
        try:
            # common-case: create an attributes file
            with open(git_attr_path, 'x') as f:
                f.write('* -ident\n')
                f.write('* -text\n')
        except FileExistsError:
            # next-most common-case: attributes file already exists and
            # contains our desired value
            try:
                runq(['grep', '-q', '* -ident', git_attr_path])
            except CalledProcessError:
                # least-common case: attributes file exists, but does
                # not contain our desired value
                try:
                    with open(git_attr_path, 'a') as f:
                        f.write('* -ident\n')
                except:
                    # failed all three cases to set our desired value in
                    # attributes file
                    logging.exception('Unable to set \'* -ident\' in %s' %
                                      git_attr_path
                                     )
                    sys.exit(1)
            try:
                runq(['grep', '-q', '* -text', git_attr_path])
            except CalledProcessError:
                # least-common case: attributes file exists, but does
                # not contain our desired value
                try:
                    with open(git_attr_path, 'a') as f:
                        f.write('* -text\n')
                except:
                    # failed all three cases to set our desired value in
                    # attributes file
                    logging.exception('Unable to set \'* -text\' in %s' %
                                      git_attr_path
                                     )
                    sys.exit(1)

    def add_and_fetch_remote(self, pkgname, repo_owner, remote_name, lp_user):
        remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                      (repo_owner, pkgname)
                     )
        fetch_url = '%s://%s' % (self.fetch_proto, remote_url)
        push_url = 'ssh://%s@%s' % (lp_user, remote_url)
        logging.info('Fetching %s into %s at %s' %
                     (fetch_url,
                      remote_name,
                      self._local_dir
                     )
                    )

        # Namespace change:
        # '' (remote)
        # remote_namespace/ (local)
        # fetch will mirror origin to remote_namespace, grabbing tags as needed
        # This should be a function in pygit2?
        # https://github.com/libgit2/pygit2/issues/671
        remote_exists = False
        for remote in self.local_repo.remotes:
            if remote.name == remote_name:
                remote_exists = True
                break
        if not remote_exists:
            self.local_repo.remotes.create(remote_name,
                                           fetch_url,
                                           '+refs/heads/*:refs/heads/%s/*' % remote_name
                                          )
            # grab unreachable tags (orphans)
            self.local_repo.remotes.add_fetch(remote_name,
               '+refs/tags/*:refs/tags/%s/*' % remote_name
                                             )
            self.git_run(['config',
                          'remote.%s.tagOpt' % remote_name,
                          '--no-tags'
                         ]
                        )
        try:
            # Does not seem to be working with https
            # self.local_repo.remotes[remote_name].fetch()
            self.git_run(['fetch', remote_name])
        except:
            logging.info('No objects found in remote %s', remote_url)

        self.local_repo.remotes.set_push_url(remote_name,
                                             push_url
                                            )
        # Namespace changes back:
        # remote_name/ (local)
        # '' (Launchpad)
        self.local_repo.remotes.add_push(remote_name,
            'refs/heads/%s/*:refs/heads/*'
        )
        self.local_repo.remotes.add_push(remote_name,
            'refs/tags/%s/*:refs/tags/*' % remote_name
        )

        self.remote_name = remote_name

    def add_and_fetch_lpusip(self, pkgname, lp_user):
        self.add_and_fetch_remote(pkgname, 'usd-import-team', 'lpusip', lp_user)

    @property
    def local_dir(self):
        """Base directory of this git repository (contains .git/)"""
        return self._local_dir

    @property
    def git_dir(self):
        """Same as cached object in the environment"""
        return self._local_repo.path

    @property
    def local_repo(self):
        """Reference to pygit2 Repository object"""
        return self._local_repo

    @property
    def remotes(self):
        return self._local_repo.remotes

    def status(self):
        return self._local_repo.status()

    def merge_base(self, *args):
        return self._local_repo.merge_base(*args)

    def diff(self, *args):
        return self._local_repo.diff(*args)

    def lookup_branch(self, *args):
        return self._local_repo.lookup_branch(*args)

    def get_commitish(self, commitish):
        return self._local_repo.revparse_single(commitish)

    def git_run(self, args):
        return run(['git'] + args, env=self._env)

    def garbage_collect(self):
        self.git_run(['gc'])

    def push(self, remote_name):
        logging.info('Pushing branches and tags')
        # libgit2 currently does not support pushing by wildcard
        # https://github.com/libgit2/libgit2/issues/1125
        #self._local_repo.remotes[remote_namespace].push(
        #    self._local_repo.remotes[remote_namespace].push_refspecs,
        #    pygit2.RemoteCallbacks(credentials=pygit2.credentials.KeypairFromAgent(user)
        #                          )
        #                                               )
        self.git_run(['push', remote_namespace])

    def push_lpusip(self):
        self.push(user, 'lpusip')

    @memoize
    def parse_changelog_field_in_treeish(self, treeish, field):
        """Parse debian/changelog for specified field, using
        dpkg-parsechangelog with fallback to shell munging

        dpkg-parsechangelog is preferentially used, however there have
        been multiple cases where historical changelogs have not been
        parseable. Fallback to a relatively dumb shell-based parsing for
        relevant fields in that case. If that also fails, as a last
        resort, see if any source patches are applicable.

        Arguments:
        treeish -- SHA1 of treeish
        field -- ChangelogField value corresponding to field to extract

        Returns:
        A subprocess.CompletedProcess instance as returned by
        subprocess.run
        """
        # in each case:
        # parse_params is what is passed on to dpkg-parsechangelog
        # shell_cmd is a suitable shell sequence to pipe the changelog
        # through to achieve the same if dpkg-parsechangelog fails
        if field is ChangelogField.version:
            parse_params = '-n1 -SVersion'
            shell_cmd = 'grep -m1 \'^\S\' | sed \'s/.*(\(.*\)).*/\\1/\''
        elif field is ChangelogField.previous_version:
            parse_params = '-n1 -o1 -SVersion'
            shell_cmd = 'grep -m1 \'^\S\' | tail -1 | sed \'s/.*(\(.*\)).*/\\1/\''
        elif field is ChangelogField.maintainer:
            parse_params = '-SMaintainer'
            shell_cmd = 'grep -m1 \'^ --\' | sed \'s/ -- \(.*\)  \(.*\)/\\1/\''
        elif field is ChangelogField.date:
            parse_params = '-SDate'
            shell_cmd = 'grep -m1 \'^ --\' | sed \'s/ -- \(.*\)  \(.*\)/\\2/\''
        elif field is ChangelogField.all_versions:
            parse_params = '--format rfc822 -SVersion --all'
            shell_cmd = 'grep \'^\S\' | sed \'s/.*(\(.*\)).*/\\1/\''
        else:
            raise Exception('Unknown changelog field %s' % field)

        try:
            cp = run(
                'git show %s:debian/changelog | dpkg-parsechangelog -l- %s' %
                (treeish, parse_params),
                shell=True, env=self._env)
        except CalledProcessError:
            try:
                cp = run('git show %s:debian/changelog | %s' % (treeish,
                                                                shell_cmd),
                         shell=True, env=self._env)
            except CalledProcessError:
                raise Exception('Unable to parse changelog')

        return decode_binary(cp.stdout).strip()

    def get_changelog_versions_from_treeish(self, treeish):
        """Extract current and prior versions from debian/changelog in a
        given treeish
        """
        current_version = None
        last_version = None
        if treeish is not None:
            try:
                current_version = self.parse_changelog_field_in_treeish(
                         treeish, ChangelogField.version
                                                                       )
                last_version = self.parse_changelog_field_in_treeish(
                         treeish, ChangelogField.previous_version
                                                                    )

            except:
                logging.exception('Cannot get changelog versions')
                sys.exit(1)

        return (current_version, last_version)

    def get_imported_heads_and_versions(self, head_prefix):
        """Extract the last version in debian/changelog of all
        'lpusip/debian/*' and 'lpusip/ubuntu/*' branches.
        """
        versions = dict()
        errors = False
        for head in self._local_repo.listall_branches():
            prefix = 'lpusip/%s' % head_prefix
            if not head.startswith(prefix):
                continue
            if 'ubuntu/devel' in head:
                continue
            versions[head] = dict()
            versions[head]['head'] = self._local_repo.lookup_branch(head)
            versions[head]['version'], _ = self.get_changelog_versions_from_treeish(
                                               str(versions[head]['head'].peel().id)
                                                                                   )
        return versions

    def treeishs_identical(self, treeish1, treeish2):
        if treeish1 is None or treeish2 is None:
            return False
        return len(self._local_repo.diff(
                       self._local_repo.get(treeish1),
                       self._local_repo.get(treeish2)
                                        )
                  ) == 0

    def get_head_by_name(self, name):
        try:
            return self._local_repo.lookup_branch(name)
        except TypeError:
            return None

    def get_tag_reference(self, tag):
        """Return the tag object if it exists in the repository"""
        try:
            return self._local_repo.lookup_reference('refs/tags/%s' % tag)
        except (KeyError, ValueError):
            return None

    @staticmethod
    def git_dep14_tag(version):
        """Munge a version string according to taken from
        http://dep.debian.net/deps/dep14/
        """
        version = str(version)
        version = version.replace('~', '_')
        version = version.replace(':', '%')
        version = version.replace('..', '.#.')
        if version.endswith('.'):
            version = version + '#'
        if version.endswith('.lock'):
            pre, _, _ = version.partition('.lock')
            version = pre + '.#lock'
        return version

    @staticmethod
    def lpusip_import_tag(version):
        return 'lpusip/import/%s' % USDGitRepository.git_dep14_tag(version)

    @staticmethod
    def lpusip_applied_tag(version):
        return 'lpusip/applied/%s' % USDGitRepository.git_dep14_tag(version)

    @staticmethod
    def lpusip_upload_tag(version):
        return 'lpusip/upload/%s' % USDGitRepository.git_dep14_tag(version)

    @staticmethod
    def lpusip_upstream_tag(version):
        return 'lpusip/upstream/%s' % USDGitRepository.git_dep14_tag(version)

    @staticmethod
    def lpusip_reconstruct_tag(version):
        return 'lpusip/reconstruct/%s' % USDGitRepository.git_dep14_tag(version)

    @staticmethod
    def lpusip_orphan_tag(version):
        return 'lpusip/orphan/%s' % USDGitRepository.git_dep14_tag(version)

    def get_import_tag(self, version):
        return self.get_tag_reference(self.lpusip_import_tag(version))

    def get_applied_tag(self, version):
        return self.get_tag_reference(self.lpusip_applied_tag(version))

    def get_upload_tag(self, version):
        return self.get_tag_reference(self.lpusip_upload_tag(version))

    def get_upstream_tag(self, version):
        return self.get_tag_reference(self.lpusip_upstream_tag(version))

    def nearest_applied_tag(self, commit_hash):
        try:
            return self.get_tag_reference(
                       self._local_repo.describe(
                           committish=self._local_repo.get(commit_hash),
                           describe_strategy=pygit2.GIT_DESCRIBE_TAGS,
                           pattern='lpusip/applied/*',
                           abbreviated_size=0
                                                )
                                         )
        except:
            return None

    def nearest_import_tag(self, commit_hash):
        try:
            return self.get_tag_reference(
                       self._local_repo.describe(
                           committish=self._local_repo.get(commit_hash),
                           describe_strategy=pygit2.GIT_DESCRIBE_TAGS,
                           pattern='lpusip/import/*',
                           abbreviated_size=0
                                                )
                                         )
        except:
            return None

    @staticmethod
    def tag_to_pretty_name(tag):
        _, _, pretty_name = tag.name.partition('refs/tags/')
        return pretty_name

    def get_commit_authorship(self, ref, spi):
        """Extract last debian/changelog entry's maintainer and date"""
        try:
            author = self.parse_changelog_field_in_treeish(
                ref, ChangelogField.maintainer
                                                          )
            date = self.parse_changelog_field_in_treeish(
                ref, ChangelogField.date
                                                        )
        except:
            logging.exception('Cannot get commit authorship for %s' % ref)
            sys.exit(1)

        m = re.match(r'(?P<name>.*)<(?P<email>.*)>', author)
        name = ''
        email = ''
        if m is None:
            logging.error('Cannot get commit authorship for %s' % ref)
            sys.exit(1)

        name = m.group('name')
        email = m.group('email')

        # fallback to Launchpad's information for the name
        # cannot do this for the email, as it require you are logged in
        if len(name) == 0:
            name = spi.spphr.package_creator.display_name

        if len(name) == 0 or len(email) == 0:
            logging.error('Cannot get commit authorship for %s' % ref)
            sys.exit(1)

        try:
            # check that is parseable by git-commit
            time.strptime(date, '%a, %d %b %Y %H:%M:%S %z')
        except ValueError:
            date = ''

        return (name, email, date)

    def get_commit_environment(self, ref, spi):
        """Return a hash suitable for passing as the environment to
        subprocess.* containing GIT_* variables that will force a commit
        to match values from debian/changelog.
        """
        author_name, author_email, author_date = self.get_commit_authorship(
                                                     ref,
                                                     spi
                                                                           )
        if len(author_date) == 0:
            logging.warn('Unable to parse changelog date entry.')
            if spi.date_published is None:
                logging.error('No LP source package publishing date '
                              'available. Unable to proceed.'
                             )
                sys.exit(1)
            else:
                logging.warn('Falling back to LP source package '
                             'publishing date.'
                            )
                author_date = str(spi.date_published)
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

    def create_tracking_branch(self, branch_name, upstream_name, force=False):
        try:
            return self._local_repo.create_branch(
                       branch_name,
                       self._local_repo.lookup_branch(upstream_name,
                                                      pygit2.GIT_BRANCH_LOCAL
                                                     ).peel(pygit2.Commit),
                       force
                                                 )
        except AttributeError:
            return self._local_repo.create_branch(
                       branch_name,
                       self._local_repo.lookup_branch(upstream_name,
                                                      pygit2.GIT_BRANCH_REMOTE
                                                     ).peel(pygit2.Commit),
                       force
                                                 )

    def checkout_commitish(self, commitish):
        # pygit2 checkout does not accept hashes
        # https://github.com/libgit2/pygit2/issues/412
        # self._local_repo.checkout_tree(self.get_commitish(commitish))
        self.git_run(['checkout', commitish])

    def update_head_to_commit(self, head_name, commit_hash):
        try:
            self._local_repo.lookup_branch(head_name).set_target(commit_hash)
        except AttributeError:
            self._local_repo.create_branch(head_name,
                                           self._local_repo.get(commit_hash)
                                          )

    def clean_repository_state(self):
        """Cleanup working tree"""
        runq(['git', 'checkout', '--orphan', 'master'],
             check=False, env=self._env)
        runq(['git', 'reset', '--hard'], env=self._env)
        runq(['git', 'clean', '-f', '-d'], env=self._env)

    def get_changelog_for_commit(self, tree_hash, publish_parent_commit, changelog_parent_commit):
        """Extract changes to debian/changelog in this publish

        LP: #1633114 -- favor the changelog parent's diff
        """
        raw_clog_entry = b''
        if changelog_parent_commit is not None:
            cmd = ['diff-tree', '-p', changelog_parent_commit,
                   tree_hash, '--', 'debian/changelog']
            raw_clog_entry = self.git_run(cmd).stdout
        elif publish_parent_commit is not None:
            cmd = ['diff-tree', '-p', publish_parent_commit,
                    tree_hash, '--', 'debian/changelog']
            raw_clog_entry = self.git_run(cmd).stdout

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
            target_head_name = spi.lpusip_applied_head_name
            if self.get_applied_tag(spi.version) is None:
                # Not imported before
                tag = self.lpusip_applied_tag(spi.version)
        else:
            import_type = 'patches-unapplied'
            target_head_name = spi.lpusip_head_name
            if self.get_import_tag(spi.version) is None:
                # Not imported before
                tag = self.lpusip_import_tag(spi.version)

        # Do not show importer/ namespace to user
        _, _, pretty_head_name = target_head_name.partition('lpusip/')

        changelog_entry = self.get_changelog_for_commit(
                              tree_hash,
                              publish_parent_commit,
                              changelog_parent_commit
                                                       )
        msg = (b'Import %s version %b to %b\n\nImported using usd-importer.' %
               (import_type.encode(), spi.version.encode(), pretty_head_name.encode())
              )
        commit_tree = ['git', 'commit-tree', tree_hash]

        if publish_parent_commit is None and \
            changelog_parent_commit is None and \
            upload_parent_commit is None and \
            unapplied_parent_commit is None and \
            target_head_name in self._local_repo.listall_branches():
            # No parents and not creating a new branch
            tag = self.lpusip_orphan_tag(spi.version)
        else:
            msg += b'\n'

        if publish_parent_commit is not None:
            commit_tree += ['-p', publish_parent_commit]
            msg += b'\nPublish parent: %b' % publish_parent_commit.encode()
        if changelog_parent_commit is not None:
            commit_tree += ['-p', changelog_parent_commit]
            msg += b'\nChangelog parent: %b' % changelog_parent_commit.encode()
        if upload_parent_commit is not None:
            commit_tree += ['-p', upload_parent_commit]
            msg += b'\nUpload parent: %b' % upload_parent_commit.encode()
        if unapplied_parent_commit is not None:
            commit_tree += ['-p', unapplied_parent_commit]
            msg += b'\nUnapplied parent: %b' % unapplied_parent_commit.encode()

        msg += b'%b' % changelog_entry

        commit_env = copy.copy(self._env)
        commit_env.update(self.get_commit_environment(tree_hash, spi))
        with tempfile.NamedTemporaryFile() as fp:
            fp.write(msg)
            fp.flush()
            commit_tree += ['-F', fp.name]
            cp = run(commit_tree, env=commit_env)

        commit_hash = decode_binary(cp.stdout).strip()

        self.update_head_to_commit(target_head_name, commit_hash)

        logging.info('Committed %s import of %s as %s in %s',
                     import_type, spi.version, commit_hash, pretty_head_name
                    )

        if tag is not None:
            # should be annotated to use create_tag API
            logging.info('Creating tag %s pointing to %s', tag, commit_hash)
            self.git_run(['tag', '-a', '-m', 'usd import v%s' % VERSION,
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

    @staticmethod
    def version_compare(a, b):
        if a is None:
            if b is None:
                return 0
            return -1
        if b is None:
            return 1
        return debian.debian_support.version_compare(a, b)

    def get_all_changelog_versions_from_treeish(self, treeish):
        try:
            lines = self.parse_changelog_field_in_treeish(
                     treeish, ChangelogField.all_versions
                                                         )
        except:
            logging.exception('Cannot get all versions from changelog')
            sys.exit(1)
        versions = list()
        for version in lines.splitlines():
            version = version.strip()
            if len(version) > 0:
                versions.append(version)
        return versions

    @staticmethod
    def dsc_branch_name(spi):
        return 'lpusip/importer/%s/dsc' % spi.distribution.name.lower()

    @staticmethod
    def pristine_tar_branch_name(spi):
        return 'lpusip/importer/%s/pristine-tar' % spi.distribution.name.lower()

    def import_dsc(self, spi):
        """Imports the dsc file to importer/{debian,ubuntu}/dsc

        Arguments:
        spi - A USDSourcePackageInformation instance
        """

        # Add DSC file to the appropriate branch
        runq(['git', 'checkout', self.dsc_branch_name(spi)], env=self._env)
        # It is possible the same-named DSC is published multiple times
        # with different contents, e.g. on epoch bumps
        local_dir = os.path.join(self.local_dir, str(spi.version))
        os.makedirs(local_dir, exist_ok=True)
        shutil.copy(spi.dsc_pathname,
                    local_dir)
        self.git_run(['add', self.local_dir])
        try:
            # Anything to commit? (this will be 0 if, for instance, the
            # same dsc is being imported again)
            runq(['git', 'diff', '--exit-code', 'HEAD'], env=self._env)
        except:
            self.git_run(['commit', '-m', 'DSC file for %s' % spi.version])

        self.clean_repository_state()

    def import_orig(self, spi):
        """Imports the orig-tarball using gbp import-org --pristine-tar

        Arguments:
        spi - A USDSourcePackageInformation instance
        """

        # adapted from ubuntutools.SourcePackage.verify_orig
        orig_tarball = None
        orig_re = re.compile(r'.*\.orig(-[^.]+)?\.tar\.[^.]+$')
        for entry in spi.dsc['Files']:
            if orig_re.match(entry['name']):
                if not orig_tarball:
                    orig_tarball = entry['name']
                else:
                    logging.exception('Multiple orig tarballs in DSC '
                                      'for version %s, currently '
                                      'unsupported',
                                      spi.version
                                     )
                    sys.exit(1)

        # gbp fails if the tag already exist
        if (orig_tarball and
            not self.get_upstream_tag(spi.upstream_version)
           ):
            # going to be deleted
            self.git_run(['checkout', 'do-not-push'])

            # update the branch name so that gbp is happy
            self.git_run(['branch', '-M',
                          self.pristine_tar_branch_name(spi),
                          'pristine-tar'
                         ]
                        )

            # gbp does not support running from arbitrary git trees or
            # working directories
            # https://github.com/agx/git-buildpackage/pull/16
            oldcwd = os.getcwd()
            os.chdir(self.local_dir)

            # make this non-fatal if upstream already exist as tagged?
            run(['gbp', 'import-orig',
                 '--no-merge',
                 '--upstream-branch', 'do-not-push',
                 '--pristine-tar',
                 '--no-interactive',
                 '--upstream-tag=lpusip/upstream/%(version)s',
                 os.path.join(spi.workdir, orig_tarball)
                ],
                env=self._env
               )

            os.chdir(oldcwd)

            # update the branch name so that the importer is happy
            self.git_run(['branch', '-M',
                          'pristine-tar',
                          self.pristine_tar_branch_name(spi),
                         ]
                        )

            self.clean_repository_state()

    def import_patches_unapplied_tree(self, spi):
        """Imports the patches-unapplied source package and writes the
        corresponding working tree for a given srcpkg

        Arguments:
        spi - A USDSourcePackageInformation instance
        """

        extract_dir = tempfile.mkdtemp()

        oldcwd = os.getcwd()
        os.chdir(extract_dir)

        run(['dpkg-source',
             '-x',
             '--skip-patches',
             os.path.join(oldcwd, spi.dsc_pathname),
            ]
           )

        extracted_dir = None
        for path in os.listdir(extract_dir):
            if os.path.isdir(path):
                extracted_dir = os.path.join(extract_dir, path)
                break
        if extracted_dir is None:
            logging.exception('No source extracted?')
            raise SourceExtractionException

        self.git_run(['--work-tree', extracted_dir, 'add', '-f', '-A'])
        cp = self.git_run(['--work-tree', extracted_dir, 'write-tree'])
        import_tree_hash = decode_binary(cp.stdout).strip()

        os.chdir(oldcwd)
        shutil.rmtree(extract_dir)
        self.clean_repository_state()

        return import_tree_hash

    def import_patches_applied_tree(self, spi):
        """Imports the patches-applied source package and writes the
        corresponding working tree for a given srcpkg, patch by patch

        Arguments:
        spi - A USDSourcePackageInformation instance
        """
        oldcwd = os.getcwd()

        extract_dir = tempfile.mkdtemp()
        os.chdir(extract_dir)

        run(['dpkg-source', '-x',
             '--skip-patches',
             os.path.join(oldcwd, spi.dsc_pathname)
            ]
           )

        extracted_dir = None
        for path in os.listdir(extract_dir):
            if os.path.isdir(path):
                extracted_dir = os.path.join(extract_dir, path)
                break
        if extracted_dir is None:
            logging.exception('No source extracted?')
            raise SourceExtractionException

        if os.path.isdir(os.path.join(extracted_dir, '.pc')):
            self.git_run(['--work-tree', extracted_dir, 'add', '-f', '-A'])
            self.git_run(['--work-tree', extracted_dir, 'rm', '.pc'])
            cp = self.git_run(['--work-tree', extracted_dir, 'write-tree'])
            import_tree_hash = decode_binary(cp.stdout).strip()
            yield (import_tree_hash, None, 'Remove .pc directory from source package')

        try:
            while True:
                try:
                    os.chdir(extracted_dir)
                    run(['quilt', 'push'])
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
                        logging.error('Unable to find Subject or Description in %s' % header)
                    self.git_run(['--work-tree', extracted_dir, 'add', '-f', '-A'])
                    self.git_run(['--work-tree', extracted_dir, 'reset', 'HEAD', '--', '.pc'])
                    cp = self.git_run(['--work-tree', extracted_dir, 'write-tree'])
                    import_tree_hash = decode_binary(cp.stdout).strip()

                    yield (import_tree_hash, patch_name, patch_desc)
                except CalledProcessError as e:
                    # quilt returns 2 when done pushing
                    if e.returncode != 2:
                        raise
                    raise StopIteration
        finally:
            os.chdir(oldcwd)
            shutil.rmtree(extract_dir)
            self.clean_repository_state()

    def parse_parentfile(self, pkgname):
        """Extract parent overrides from a file

        The parent overrides file specifies parent-child relationship(s),
        where the importer may not be able to determine them automatically.
        The format of the file is:
        <pkgname> <child version> <publish parent version> <changelog parent version>
        with one override per line.

        <pkgname> is the name of the source package to which this override
        applies.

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
            with open(self.parentfile) as f:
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
        self.parent_overrides = parent_overrides

    def override_parents(self, spi):
        unapplied_publish_parent_commit = None
        unapplied_changelog_parent_commit = None
        applied_publish_parent_commit = None
        applied_changelog_parent_commit = None

        unapplied_publish_parent_tag = self.get_import_tag(
             self.parent_overrides[spi.version]['publish_parent']
                                                          )
        applied_publish_parent_tag = self.get_applied_tag(
            self.parent_overrides[spi.version]['publish_parent']
                                                        )
        if unapplied_publish_parent_tag is not None:
            # sanity check that version from d/changelog of the
            # tagged commit matches ours
            parent_publish_version, _ = \
                self.get_changelog_versions_from_treeish(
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
                logging.info('Overriding publish parent (tag) to %s',
                             self.tag_to_pretty_name(unapplied_publish_parent_tag)
                            )
        else:
            if self.parent_overrides[spi.version]['publish_parent'] == '-':
                logging.info('Not setting publish parent as '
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

        unapplied_changelog_parent_tag = self.get_import_tag(
            self.parent_overrides[spi.version]['changelog_parent']
                                                            )
        applied_changelog_parent_tag = self.get_applied_tag(
            self.parent_overrides[spi.version]['changelog_parent']
                                                          )
        if unapplied_changelog_parent_tag is not None:
            # sanity check that version from d/changelog of the
            # tagged commit matches ours
            parent_changelog_version, _ = \
                self.get_changelog_versions_from_treeish(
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
                logging.info('Overriding changelog parent (tag) to %s',
                             self.tag_to_pretty_name(unapplied_changelog_parent_tag)
                            )
        else:
            if self.parent_overrides[spi.version]['changelog_parent'] == '-':
                logging.info('Not setting changelog parent as '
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

    # imports a package based upon source package information
    def import_spi(self, spi):
        """Imports a source package from Launchpad into the git
        repository

        Arguments:
        spi - a SourcePackageInformation instance
        """
        pretty_head_name = spi.pretty_head_name

        print('Importing %s to %s' % (spi.version, pretty_head_name))
        unapplied_tip_head = self.get_head_by_name(spi.lpusip_head_name)
        applied_tip_head = self.get_head_by_name(spi.lpusip_applied_head_name)

        spi.pull()

        self.clean_repository_state()

        self.import_dsc(spi)
        try:
            self.import_orig(spi)
        except:
            logging.error('Unable to import orig tarball for %s' %
                          spi.version
                         )
        unapplied_import_tree_hash = self.import_patches_unapplied_tree(spi)
        logging.info('Imported patches-unapplied version %s as tree %s',
                     spi.version, unapplied_import_tree_hash
                    )

        import_tree_versions = self.get_all_changelog_versions_from_treeish(
                                   unapplied_import_tree_hash
                                                                           )
        changelog_version = import_tree_versions[0]

        logging.info(
            'Found changelog version %s in newly imported tree' %
            changelog_version
                    )

        self.parse_parentfile(spi.name)

        # sanity check on spph and d/changelog agreeing on the latest version
        if spi.version not in self.parent_overrides:
            assert spi.version == changelog_version, (
                'source pkg version: {} != changelog version: {}'.format(
                    spi.version, changelog_version))

        unapplied_tip_version = None
        # check if the version to import has already been imported to
        # this head
        if unapplied_tip_head is not None:
            if self.treeishs_identical(
                    unapplied_import_tree_hash, str(unapplied_tip_head.peel().id)
                ):
                logging.warn('%s is identical to %s',
                             pretty_head_name, spi.version
                            )
                return
            unapplied_tip_version, _ = self.get_changelog_versions_from_treeish(
                                 str(unapplied_tip_head.peel().id),
                                                                     )

        logging.info('Tip version is %s', unapplied_tip_version)

        unapplied_publish_parent_commit = None
        unapplied_changelog_parent_commit = None
        upload_parent_commit = None
        applied_publish_parent_commit = None
        applied_changelog_parent_commit = None
        unapplied_parent_commit = None

        if spi.version in self.parent_overrides:
            logging.info('%s is specified in the parent override file.' %
                         spi.version
                        )

            (unapplied_publish_parent_commit,
             unapplied_changelog_parent_commit,
             applied_publish_parent_commit,
             applied_changelog_parent_commit) = self.override_parents(spi)
        else:
            # Get parent from publishing history (which is the last
            # published version in the corresponding series)
            try:
                unapplied_publish_parent_commit = str(unapplied_tip_head.peel().id)
            except AttributeError:
                try:
                    unapplied_publish_parent_head = self.get_head_by_name(spi.lpusip_parent_head_name)
                    unapplied_publish_parent_commit = str(unapplied_publish_parent_head.peel().id)
                except AttributeError:
                    pass
            finally:
                try:
                    unapplied_publish_parent_tag = self.nearest_import_tag(unapplied_publish_parent_commit)
                    logging.info('Publishing parent (tag) is %s',
                        self.tag_to_pretty_name(unapplied_publish_parent_tag)
                                )
                except AttributeError:
                    pass

            try:
                applied_publish_parent_commit = str(applied_tip_head.peel().id)
            except AttributeError:
                try:
                    applied_publish_parent_head = self.get_head_by_name(spi.lpusip_applied_parent_head_name)
                    applied_publish_parent_head_commit = str(applied_publish_parent_head.peel().id)
                except AttributeError:
                    pass

            if self.version_compare(str(spi.version), unapplied_tip_version) <= 0:
                logging.warn('Version to import (%s) is not after %s tip (%s)',
                             spi.version, pretty_head_name, unapplied_tip_version
                            )

            # Walk changelog backwards until we find an imported version
            for version in import_tree_versions:
                unapplied_changelog_parent_tag = self.get_import_tag(version)
                applied_changelog_parent_tag = self.get_applied_tag(version)
                if unapplied_changelog_parent_tag is not None:
                    # sanity check that version from d/changelog of the
                    # tagged parent matches ours
                    parent_changelog_version, _ = \
                        self.get_changelog_versions_from_treeish(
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
                        if applied_changelog_parent_tag:
                            applied_changelog_parent_commit = str(applied_changelog_parent_tag.peel().id)
                        logging.info('Changelog parent (tag) is %s',
                            self.tag_to_pretty_name(unapplied_changelog_parent_tag)
                                    )
                    break

        # If the two parents are tree-identical, then favor publication
        # history. This deals with copy-forwards between series and with
        # syncs.
        if self.treeishs_identical(unapplied_publish_parent_commit, unapplied_changelog_parent_commit):
            unapplied_changelog_parent_commit = None
        if self.treeishs_identical(applied_publish_parent_commit, applied_changelog_parent_commit):
            applied_changelog_parent_commit = None

        # check if the version to import has already been uploaded to
        # this head -- we leverage the above code to perform a 'dry-run'
        # of the import tree, to obtain the (up to) two parents
        upload_tag = self.get_upload_tag(spi.version)
        import_tag = self.get_import_tag(spi.version)
        if upload_tag and not import_tag:
            if str(upload_tag.peel().tree.id) != unapplied_import_tree_hash:
                logging.warn('Found upload tag %s, '
                             'but the corresponding tree '
                             'does not match the published '
                             'version. Will import %s as '
                             'normal, ignoring the upload tag.',
                             self.tag_to_pretty_name(upload_tag),
                             spi.version
                            )
            else:
                upload_parent_commit = str(upload_tag.peel().id)
                if unapplied_publish_parent_commit is not None:
                    try:
                        self.git_run(['merge-base', '--is-ancestor',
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
                        self.git_run(['merge-base', '--is-ancestor',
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

        # Could also obtain this from the above
        unapplied_parent_commit = str(self.get_import_tag(spi.version).peel().id)
        # Assume no patches to apply
        applied_import_tree_hash = unapplied_import_tree_hash
        for (applied_import_tree_hash, patch_name, patch_desc) in self.import_patches_applied_tree(spi):
            # special case for .pc removal
            if patch_name is None:
                msg = b'%b.' % (patch_desc.encode())
            else:
                if patch_desc is None:
                    patch_desc = '%s\n\nNo DEP3 Subject or Description header found' % patch_name
                msg = b'%b\n\nGbp-Pq: %b.' % (patch_desc.encode(), patch_name.encode())
            commit_tree = ['git', 'commit-tree', applied_import_tree_hash,
                           '-p', unapplied_parent_commit
                          ]

            commit_env = copy.copy(self._env)
            commit_env.update(
                self.get_commit_environment(applied_import_tree_hash, spi)
                             )
            with tempfile.NamedTemporaryFile() as fp:
                fp.write(msg)
                fp.flush()
                commit_tree += ['-F', fp.name]
                cp = run(commit_tree, env=commit_env)

            unapplied_parent_commit = decode_binary(cp.stdout).strip()

            logging.info('Committed patch-application of %s as %s',
                         patch_name, unapplied_parent_commit
                        )

        self.commit_applied_patches_import(
            spi,
            applied_import_tree_hash,
            applied_publish_parent_commit,
            applied_changelog_parent_commit,
            unapplied_parent_commit
                                          )
