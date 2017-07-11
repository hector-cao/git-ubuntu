### XXX: can we reduce number of calls to dpkg-parsechangelog
### XXX: is any of this data in lp already?

import collections
from copy import copy
from enum import Enum, unique
import functools
import itertools
import logging
import os
import re
import shutil
import stat
from subprocess import CalledProcessError
import sys
import tempfile
import time
from gitubuntu.run import run, runq, decode_binary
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


class GitUbuntuChangelogError(Exception):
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
    distribution = 6
    srcpkg = 7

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

def import_tag(version, namespace):
    return '%s/import/%s' % (namespace, git_dep14_tag(version))

def applied_tag(version, namespace):
    return '%s/applied/%s' % (namespace, git_dep14_tag(version))

def upload_tag(version, namespace):
    return '%s/upload/%s' % (namespace, git_dep14_tag(version))

def upstream_tag(version, namespace):
    return '%s/upstream/%s' % (namespace, git_dep14_tag(version))

def orphan_tag(version, namespace):
    return '%s/orphan/%s' % (namespace, git_dep14_tag(version))

class GitUbuntuRepository:
    """A class for interacting with an importer git repository

    This class attempts to put all objects it manipulates in an
    'importer/' namespace. It also uses tags in one of three namespaces:
    'import/' for successfully imported published versions (these are
    created by the importer); 'upload/' for uploaded version by Ubuntu
    developers (these are understood by the importer and are aliased by
    import/ tags when succesfully imported); and 'orphan/' for published
    versions for which no parents can be found (these are also created
    by the importer).
    """

    def __init__(self, local_dir, lp_user=None, fetch_proto=None):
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

        logging.info('Using git repository at %s' % self._local_dir)

        self._local_repo = pygit2.init_repository(self._local_dir)

        self._env = os.environ.copy()
        self._env['GIT_DIR'] = self._local_repo.path
        self._env['GIT_WORK_TREE'] = self._local_dir

        self.set_git_attributes()

        if lp_user:
            self._lp_user = lp_user
        else:
            try:
                cp = self.git_run(['config', 'gitubuntu.lpuser'],
                                  quiet=True)
                self._lp_user = decode_binary(cp.stdout).strip()
            except CalledProcessError:
                logging.error("Unable to determine Launchpad user")
                sys.exit(1)

        self._fetch_proto = fetch_proto

    def create_orphan_branch(self, branch_name, msg):
        if self.get_head_by_name(branch_name) is None:
            self.git_run(['checkout', '--orphan', branch_name])
            self.git_run(['commit', '--allow-empty', '-m', msg])
            self.git_run(['checkout', '--orphan', 'master'])

    def ensure_importer_branches_exist(self, prefix):
        self.create_orphan_branch('%s/importer/ubuntu/dsc' % prefix, 'Initial DSC branch.')
        self.create_orphan_branch('%s/importer/debian/dsc' % prefix, 'Initial DSC branch.')
        self.create_orphan_branch('do-not-push', 'Initial upstream branch.')
        self.create_orphan_branch('%s/importer/ubuntu/pristine-tar' % prefix,
                                  'Initial Ubuntu pristine-tar branch.'
                                 )
        self.create_orphan_branch('%s/importer/debian/pristine-tar' % prefix,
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
                f.write('* -eol\n')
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
            try:
                runq(['grep', '-q', '* -eol', git_attr_path])
            except CalledProcessError:
                # least-common case: attributes file exists, but does
                # not contain our desired value
                try:
                    with open(git_attr_path, 'a') as f:
                        f.write('* -eol\n')
                except:
                    # failed all three cases to set our desired value in
                    # attributes file
                    logging.exception('Unable to set \'* -eol\' in %s' %
                                      git_attr_path
                                     )
                    sys.exit(1)

    def remote_exists(self, remote_name):
        # https://github.com/libgit2/pygit2/issues/671
        return any(remote.name == remote_name for remote in self.remotes)

    def _add_remote(self, remote_name, remote_url):
        if not self._fetch_proto:
            raise Exception('Cannot fetch using an object without a protocol')
        fetch_url = '%s://%s' % (self._fetch_proto, remote_url)

        logging.debug('Adding %s as remote %s', fetch_url, remote_name)

        if not self.remote_exists(remote_name):
            self.local_repo.remotes.create(remote_name, fetch_url,
                'refs/heads/*:refs/remotes/%s/*' % remote_name)
            # grab unreachable tags (orphans)
            self.local_repo.remotes.add_fetch(remote_name,
                'refs/tags/*:refs/tags/%s/*' % remote_name)
            self.local_repo.remotes.set_push_url(remote_name,
                'ssh://%s@%s' % (self.lp_user, remote_url))
            self.git_run(['config',
                          'remote.%s.tagOpt' % remote_name,
                          '--no-tags'
                         ]
                        )

    def add_remote(self, pkgname, repo_owner, remote_name):
        if not self._fetch_proto:
            raise Exception('Cannot fetch using an object without a protocol')
        remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                      (repo_owner, pkgname))

        self._add_remote(remote_name, remote_url)

    def add_base_remotes(self, pkgname, repo_owner='usd-import-team'):
        self.add_remote(pkgname, repo_owner, 'pkg')

    def add_lpuser_remote(self, pkgname):
        if not self._fetch_proto:
            raise Exception('Cannot add a fetch using an object without a protocol')
        remote_url = ('git.launchpad.net/~%s/ubuntu/+source/%s' %
                      (self.lp_user, pkgname))

        self._add_remote(remote_name=self.lp_user, remote_url=remote_url)
        # XXX: want a remote alias of 'lpme' -> self.lp_user
        # self.git_run(['config', 'url.%s.insteadof' % self.lp_user, 'lpme'])

    def _fetch_remote(self, remote_name, must_exist):
        try:
            # Does not seem to be working with https
            # self.local_repo.remotes[remote_name].fetch()
            logging.debug('Fetching remote %s' % remote_name)
            self.git_run(['fetch', remote_name], quiet=not must_exist)
        except CalledProcessError:
            if must_exist:
                logging.error('No objects found in remote %s', remote_name)
                sys.exit(1)
            else:
                logging.debug('No objects found in remote %s', remote_name)

    def fetch_remote(self, remote_name, must_exist):
        self._fetch_remote(remote_name=remote_name,
                           must_exist=must_exist)

    def fetch_base_remotes(self, must_exist):
        self.fetch_remote(remote_name='pkg', must_exist=must_exist)

    def fetch_remote_refspecs(self, remote_name, refspecs, must_exist):
        try:
            # Does not seem to be working with https
            # self.local_repo.remotes[remote_name].fetch()
            for refspec in refspecs:
                logging.debug('Fetching refspec %s from remote %s' %
                             (refspec, remote_name))
                self.git_run(['fetch', remote_name, refspec],
                             quiet=not must_exist)
        except CalledProcessError:
            logging.debug('No objects found in remote %s', remote_name)
            if must_exist:
                raise

    def fetch_lpuser_remote(self, must_exist=False):
        if not self._fetch_proto:
            raise Exception('Cannot fetch using an object without a protocol')
        self._fetch_remote(remote_name=self.lp_user,
                           must_exist=must_exist)


    def copy_base_references(self, namespace):
        for ref in self.references:
            for (target_refs, source_refs) in [
                ('refs/heads/%s/' % namespace, 'refs/remotes/pkg/'),]:
                if ref.name.startswith(source_refs):
                    self._local_repo.create_reference(
                        '%s/%s' % (target_refs, ref.name[len(source_refs):]),
                        ref.peel().id)

    def delete_branches_in_namespace(self, namespace):
        _local_branches = copy(self.local_branches)
        for head in self.local_branches:
            if head.branch_name.startswith(namespace):
                head.delete()

    def delete_tags_in_namespace(self, namespace):
        _tags = copy(self.tags)
        for ref in self.tags:
            if ref.name.startswith('refs/tags/%s' % namespace):
                ref.delete()

    @property
    def env(self):
        return self._env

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
    def head_is_detached(self):
        return self._local_repo.head_is_detached

    @property
    def head_is_unborn(self):
        return self._local_repo.head_is_unborn

    @property
    def head(self):
        return self._local_repo.head

    @property
    def remotes(self):
        return self._local_repo.remotes

    def _references(self, prefix=''):
        return [self._local_repo.lookup_reference(r) for r in
                self._local_repo.listall_references() if
                r.startswith(prefix)]

    def references_with_prefix(self, prefix):
        return self._references(prefix)

    @property
    def references(self):
        return self._references()

    @property
    def tags(self):
        return self._references('refs/tags')

    def _branches(self,
                  branch_type=pygit2.GIT_BRANCH_LOCAL | pygit2.GIT_BRANCH_REMOTE):
        branches = []
        if branch_type & pygit2.GIT_BRANCH_LOCAL:
            branches.extend([self._local_repo.lookup_branch(b) for b in
                self._local_repo.listall_branches(pygit2.GIT_BRANCH_LOCAL)])
        if branch_type & pygit2.GIT_BRANCH_REMOTE:
            branches.extend([self._local_repo.lookup_branch(b, pygit2.GIT_BRANCH_REMOTE) for b in
                self._local_repo.listall_branches(pygit2.GIT_BRANCH_REMOTE)])
        return branches

    @property
    def branches(self):
        return self._branches()

    @property
    def branch_names(self):
        return [b.branch_name for b in self.branches]

    @property
    def local_branches(self):
        return self._branches(pygit2.GIT_BRANCH_LOCAL)

    @property
    def local_branch_names(self):
        return [b.branch_name for b in self.local_branches]

    @property
    def remote_branches(self):
        return self._branches(pygit2.GIT_BRANCH_REMOTE)

    @property
    def remote_branch_names(self):
        return [b.branch_name for b in self.remote_branches]

    @property
    def lp_user(self):
        return self._lp_user

    def status(self):
        return self._local_repo.status()

    def merge_base(self, *args):
        return self._local_repo.merge_base(*args)

    def lookup_branch(self, *args):
        return self._local_repo.lookup_branch(*args)

    def get_commitish(self, commitish):
        return self._local_repo.revparse_single(commitish)

    def head_to_commit(self, head_name):
        return str(self.get_head_by_name(head_name).peel().id)

    def get_short_hash(self, hash):
        """Return an unambiguous but abbreviated form of a commit hash

        Note that the hash may still become ambiguous in the future.
        """
        return self.git_run(['rev-parse', '--short', hash]).stdout.decode().strip()

    def git_run(self, args, env=None, **kwargs):
        # Explicitly take a copy of self._env so the following update doesn't
        # accidentally update the main instance _env dictionary in-place
        combined_env = dict(self._env)
        if env is not None:
            combined_env.update(env)
        return run(['git'] + args, env=combined_env, **kwargs)

    def garbage_collect(self):
        self.git_run(['gc'])

    def extract_file_from_treeish(self, treeish, filename, outfile=None):
        """extract a file from @treeish to a local file

        Arguments:
        treeish - SHA1 of treeish
        filename - file to extract from @treeish
        outfile - name of file to copy @filename contents to, will be overwritten.
                  If None, will be a NamedTemporaryFile.
        """
        if outfile is None:
            outfile = tempfile.NamedTemporaryFile(mode='w+')
        else:
            outfile = open(outfile, mode='w+')

        changelog_file = '%s:debian/changelog' % treeish

        cat_changelog_cmd = (
            "echo %s | "
            "git cat-file --batch --follow-symlinks | "
            "sed -n '1{/^[^ ]* blob/!{p;q1}};2,$p'"
            % changelog_file
        )

        try:
            cp = run(cat_changelog_cmd, shell=True, env=self._env,
                     stdout=outfile)
        except CalledProcessError:
            raise GitUbuntuChangelogError('Unable to extract file')

        outfile.seek(0)
        if '%s missing' % changelog_file in outfile.read():
            raise GitUbuntuChangelogError('debian/changelog not found in '
                                          '%s' % treeish)

        outfile.flush()
        return outfile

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
        elif field is ChangelogField.distribution:
            parse_params = '-SDistribution'
            shell_cmd = 'grep -m1 \'^\S\' | sed \'s/.*\ .*\ \(.*\);.*/\\1/\''
        elif field is ChangelogField.srcpkg:
            parse_params = '-SSource'
            shell_cmd = 'grep -m1 \'^\S\' | sed \'s/\(.*\)\ .*\ .*;.*/\\1/\''
        else:
            raise GitUbuntuChangelogError('Unknown changelog field %s' % field)

        # We cannot use "git show" since it does not follow symlinks (LP:
        # #1661092). Instead, use "git cat-file --batch --follow-symlinks" and
        # parse the batch output (first line) to ensure that we get a blob
        # rather than a symlink following failure. If we don't get a blob, then
        # print what we got and exit 1.
        changelog_file = '%s:debian/changelog' % treeish
        cat_changelog_cmd = (
            "echo %s | "
            "git cat-file --batch --follow-symlinks | "
            "sed -n '1{/^[^ ]* blob/!{p;q1}};2,$p'"
            % changelog_file
        )

        try:
            cp = run(
                '%s | dpkg-parsechangelog -l- %s' %
                (cat_changelog_cmd, parse_params),
                shell=True, env=self._env, quiet=True)
        except CalledProcessError:
            try:
                cp = run(
                    '%s | %s' % (cat_changelog_cmd, shell_cmd),
                    shell=True, env=self._env, quiet=True)
            except CalledProcessError:
                raise GitUbuntuChangelogError('Unable to parse changelog')

        out = decode_binary(cp.stdout).strip()

        if '%s missing' % changelog_file in out:
            raise GitUbuntuChangelogError('debian/changelog not found in '
                                          '%s' % treeish)

        return out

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
                raise GitUbuntuChangelogError('Cannot get changelog versions')

        return (current_version, last_version)

    def get_changelog_distribution_from_treeish(self, treeish):
        """Extract targetted distribution from debian/changelog in a
        given treeish
        """
        distribution = None
        if treeish is not None:
            try:
                distribution = self.parse_changelog_field_in_treeish(
                         treeish, ChangelogField.distribution
                                                                    )
            except:
                raise GitUbuntuChangelogError(
                    'Cannot get changelog distribution'
                )

        return distribution

    def get_changelog_srcpkg_from_treeish(self, treeish):
        """Extract srcpkg from debian/changelog in a given treeish
        """
        srcpkg = None
        if treeish is not None:
            try:
                srcpkg = self.parse_changelog_field_in_treeish(
                         treeish, ChangelogField.srcpkg
                                                                    )
            except:
                raise GitUbuntuChangelogError(
                    'Cannot get changelog source package name'
                )

        return srcpkg

    def get_heads_and_versions(self, head_prefix, namespace):
        """Extract the last version in debian/changelog of all
        '<namespace>/<head_prefix>/debian/*' and
        '<namespace>/<head_prefix>/ubuntu/*' branches.
        """
        versions = dict()
        errors = False
        for head in self.local_branches:
            prefix = '%s/%s' % (namespace, head_prefix)
            if not head.branch_name.startswith(prefix):
                continue
            if 'ubuntu/devel' in head.branch_name:
                continue
            versions[head.branch_name] = dict()
            versions[head.branch_name]['head'] = head
            versions[head.branch_name]['version'], _ = (
                self.get_changelog_versions_from_treeish(str(head.peel().id))
            )

        return versions

    def treeishs_identical(self, treeish1, treeish2):
        if treeish1 is None or treeish2 is None:
            return False
        _treeish1 = self._local_repo.get(treeish1).peel(pygit2.Tree).id
        _treeish2 = self._local_repo.get(treeish2).peel(pygit2.Tree).id
        return _treeish1 == _treeish2

    def get_head_by_name(self, name):
        try:
            return self._local_repo.lookup_branch(name)
        except TypeError:
            return None

    def lookup_reference(self, reference):
        """Return a pygit2.Reference object

        Raises KeyError if the reference cannot be found.
        """
        return self._local_repo.lookup_reference(reference)

    def get_tag_reference(self, tag):
        """Return the tag object if it exists in the repository"""
        try:
            return self._local_repo.lookup_reference('refs/tags/%s' %
                                                     tag)
        except (KeyError, ValueError):
            return None

    def get_import_tag(self, version, namespace):
        return self.get_tag_reference(import_tag(version, namespace))

    def get_applied_tag(self, version, namespace):
        return self.get_tag_reference(applied_tag(version, namespace))

    def get_upload_tag(self, version, namespace):
        return self.get_tag_reference(upload_tag(version, namespace))

    def get_upstream_tag(self, version, namespace):
        return self.get_tag_reference(upstream_tag(version, namespace))

    def nearest_remote_branches(self, commit_hash, prefix, max_commits=100):
        '''Return the set of remote branches nearest to @commit_hash

        This is the set of remote branch names that are currently on a found
        commit where the found commit is the closest ancestor to the given
        commit that has a remote branch pointing it.

        If not such commit is found, an empty set is returned

        Only consider remote branches that start with @prefix

        Stop searching beyond the @max_commits'-th ancestor. Usually this method
        is only used as a heuristic that generally will never need to go too far
        back in history, and this avoids searching all the way back to the root
        commit, which may be a long way.
        '''

        # 1) cache all prefixed branch names by commit
        remote_heads_by_commit = collections.defaultdict(set)
        for b in self.remote_branches:
            if b.branch_name.startswith(prefix):
                remote_heads_by_commit[b.peel().id].add(b.branch_name)

        # 2) walk from commit_hash backwards until a cached commit is found
        commits = self._local_repo.walk(
            self.get_commitish(commit_hash).id,
            pygit2.GIT_SORT_TOPOLOGICAL,
        )
        for commit in itertools.islice(commits, max_commits):
            if commit.id not in remote_heads_by_commit:
                continue  # avoid creating a bunch of empty sets

            if remote_heads_by_commit[commit.id]:
                return remote_heads_by_commit[commit.id]

            # in the currently impossible (but permitted in this state) case
            # that the dictionary returned an empty set, we loop around again
            # which is what we want.

        return set()

    def nearest_applied_tag(self, commit_hash, namespace):
        try:
            return self.get_tag_reference(
                       self._local_repo.describe(
                           committish=self._local_repo.get(commit_hash),
                           describe_strategy=pygit2.GIT_DESCRIBE_TAGS,
                           pattern='%s/applied/*' % namespace,
                           abbreviated_size=0
                                                ),
                                         )
        except:
            return None

    def nearest_import_tag(self, commit_hash, namespace):
        try:
            return self.get_tag_reference(
                       self._local_repo.describe(
                           committish=self._local_repo.get(commit_hash),
                           describe_strategy=pygit2.GIT_DESCRIBE_TAGS,
                           pattern='%s/import/*' % namespace,
                           abbreviated_size=0
                                                ),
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
        if len(name) == 0 and spi:
            name = spi.spphr.package_creator.display_name

        if len(name) == 0 or len(email) == 0:
            logging.error('Cannot get commit authorship for %s' % ref)
            sys.exit(1)

        try:
            # check that is parseable by git-commit
            time.strptime(date, '%a, %d %b %Y %H:%M:%S %z')
        except ValueError:
            try:
                # date_published can be None
                if spi and spi.date_published:
                    date = str(spi.date_published)
            except:
                logging.error('No LP source package publishing date '
                              'available. Unable to proceed.'
                             )
                sys.exit(1)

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
        # committer date is the published date if present
        # if it is not, fall back to the authorship date
        if spi and spi.date_published:
            committer_date = str(spi.date_published)
        else:
            # XXX: is this a good fallback?
            committer_date = author_date

        return {'GIT_AUTHOR_NAME':author_name,
                'GIT_AUTHOR_EMAIL':author_email,
                'GIT_AUTHOR_DATE':author_date,
                'GIT_COMMITTER_NAME':'usd-importer',
                'GIT_COMMITTER_EMAIL':'ubuntu-server@lists.ubuntu.com',
                'GIT_COMMITTER_DATE':committer_date}

    def create_tracking_branch(self, branch_name, upstream_name, force=False):
        return self._local_repo.create_branch(
            branch_name,
            self._local_repo.lookup_branch(
                upstream_name,
                pygit2.GIT_BRANCH_REMOTE
            ).peel(pygit2.Commit),
            force
        )

    def checkout_commitish(self, commitish):
        # pygit2 checkout does not accept hashes
        # https://github.com/libgit2/pygit2/issues/412
        # self._local_repo.checkout_tree(self.get_commitish(commitish))
        self.git_run(['checkout', commitish])

    # given a branch name and a commit hash will create a merge of the
    # branch's HEAD and the commit hash and then move the branch HEAD to
    # that merge commit (used for the -devel branches)
    def merge_commit_to_devel_head(self, namespace, head_name, commit_hash,
                                   environment_spi=None):
        try:
            commit_obj = self._local_repo.get(commit_hash)
        except:
            logging.error('%s is not a defined object in this '
                          'git repository. Cannot merge to %s' %
                          (commit_hash, head_name))
            sys.exit(1)
        try:
            parents = []
            old_head_hash = str(self._local_repo.lookup_branch(head_name).peel().id)
            parents.append(old_head_hash)
            parents.append(commit_hash)

            old_devel_version, _ = self.get_changelog_versions_from_treeish(old_head_hash)
            new_devel_version, _ = self.get_changelog_versions_from_treeish(commit_hash)

            # We want the commit hashes to be reproducible, regardless
            # of the namespace we are in for the importer run
            pretty_head_name = head_name[len(namespace)+1:]
            msg = b'Update %b from %b to %b\n\n' % (
                pretty_head_name.encode(), old_devel_version.encode(),
                new_devel_version.encode())
            msg += b'Prior %b commit: %b\n' % (
                pretty_head_name.encode(), old_head_hash.encode())
            msg += b'New %b commit: %b\n' % (
                pretty_head_name.encode(), commit_hash.encode())

            new_commit_hash = self.commit_tree_hash(str(commit_obj.tree_id),
                                                    parents,
                                                    msg,
                                                    environment_spi)
            self._local_repo.lookup_branch(head_name).set_target(new_commit_hash)
        except AttributeError:
            self._local_repo.create_branch(head_name,
                                           self._local_repo.get(commit_hash)
                                          )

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

    def annotated_tag(self, tag_name, commitish, force, msg=None):
        try:
            args = ['tag', '-a', tag_name, commitish]
            if force:
                args += ['-f']
            if msg is not None:
                args += ['-m', msg]
            self.git_run(args, stdin=None, stdout=None, stderr=None)
            version, _ = self.get_changelog_versions_from_treeish(commitish)
            logging.info('Created annotated tag %s for version %s' % (tag_name, version))
        except:
            logging.error('Unable to tag %s. Does it already exist (pass -f)?' %
                          tag_name
                         )
            raise

    def tag(self, tag_name, commitish, force):
        try:
            args = ['tag', tag_name, commitish]
            if force:
                args += ['-f']
            self.git_run(args)
            version, _ = self.get_changelog_versions_from_treeish(commitish)
            logging.info('Created tag %s for version %s' % (tag_name, version))
        except:
            logging.error('Unable to tag %s. Does it already exist (pass -f)?' %
                          tag_name
                         )
            raise

    def commit_tree_hash(self, tree_hash, parents, log_message,
                         environment_spi=None):
        commit_tree = ['git', 'commit-tree', tree_hash]

        for parent in parents:
            commit_tree.extend(['-p', parent])

        commit_env = dict(self.env)  # take a copy for modification
        commit_env.update(
            self.get_commit_environment(tree_hash, environment_spi)
        )
        with tempfile.NamedTemporaryFile() as fp:
            fp.write(log_message)
            fp.flush()
            commit_tree += ['-F', fp.name]
            try:
                 cp = run(commit_tree, env=commit_env)
            except CalledProcessError:
                 _, t = tempfile.mkstemp()
                 shutil.copy(fp.name, t)
                 logging.exception("Unable to commit tree, saved"
                                   "temp commit message as %s", t)
                 sys.exit(1)

        return decode_binary(cp.stdout).strip()

    @classmethod
    def _create_replacement_tree_builder(cls, repo, treeish, sub_path):
        '''Create a replacement TreeBuilder

        Create a TreeBuilder based on an existing repository, top-level
        tree-ish and path inside that tree.

        A sub_path of '' is taken to mean a request for a replacement
        TreeBuilder for the top level tree.

        Returns a TreeBuilder object pre-populated with the previous contents.
        If the path did not previously exist in the tree-ish, then return an
        empty TreeBuilder instead.
        '''

        tree = treeish.peel(pygit2.GIT_OBJ_TREE)

        # Short path: sub_path == '' means want root
        if not sub_path:
            return repo.TreeBuilder(tree)

        try:
            tree_entry = tree[sub_path]
        except KeyError:
            # sub_path does not exist in tree, so return an empty TreeBuilder
            tree_builder = repo.TreeBuilder()
        else:
            # The tree entry must itself be a tree
            assert tree_entry.filemode == pygit2.GIT_FILEMODE_TREE
            sub_tree = repo.get(tree_entry.id).peel(pygit2.GIT_OBJ_TREE)
            tree_builder = repo.TreeBuilder(sub_tree)

        return tree_builder

    @classmethod
    def _add_missing_tree_dirs(cls, repo, top_path, top_tree, _sub_path=''):
        """
        Recursively add empty directories to a tree object

        Find empty directories under top_path and make sure that empty tree
        objects exist for them. If this means that the tree object must change,
        then a replacement tree object is created accordingly.

        repo: pygit2.Repository object
        top_path: path to the extracted contents of the tree
        top_tree: tree object
        _sub_path (internal): relative path for where we are for recursive call

        Returns None if oid unchanged, or oid if it changed.
        """

        # full path to our _sub_path, including top_path
        full_path = os.path.join(top_path, _sub_path)

        dir_list = os.listdir(full_path)
        if not dir_list:
            # directory is empty, so this is always the empty tree object
            return repo.TreeBuilder().write()

        # tree_builder is None if we don't need one yet, or is the replacement
        # for the tree object for this recursive call
        tree_builder = None
        for entry in dir_list:
            entry_path = os.path.join(full_path, entry)
            # We cannot use os.path.isdir() here as we don't want to recurse
            # down symlinks to directories.
            if stat.S_ISDIR(os.lstat(entry_path).st_mode):
                # this is a directory, so recurse down
                entry_oid = cls._add_missing_tree_dirs(
                    repo=repo,
                    top_path=top_path,
                    top_tree=top_tree,
                    _sub_path=os.path.join(_sub_path, entry),
                )
                if entry_oid:
                    # The recursive call reported a change to the tree, so we
                    # must adopt it in what we return to propogate the change
                    # upwards.
                    if tree_builder is None:
                        # There is no replacement in progress for this
                        # recursive call's tree object, so start one.
                        tree_builder = cls._create_replacement_tree_builder(
                            repo=repo,
                            treeish=top_tree,
                            sub_path=_sub_path,
                        )
                    # If the entry previous existed, remove it.
                    if tree_builder.get(entry):
                        tree_builder.remove(entry)
                    # Add the replacement tree entry
                    tree_builder.insert(           # (takes no kwargs)
                        entry,                     # name
                        entry_oid,                 # oid
                        pygit2.GIT_FILEMODE_TREE,  # attr
                    )

        if tree_builder is None:
            return None  # no changes
        else:
            return tree_builder.write()  # create replacement tree object

    def dir_to_tree(self, path):
        # git expects the index file to not exist (in order to create a fresh
        # one), so create a temporary directory to put it in so we have a name
        # we can use safely.
        with tempfile.TemporaryDirectory() as index_dir:
            index_path = os.path.join(index_dir, 'index')
            index_env = {'GIT_INDEX_FILE': index_path}
            git_dir = os.path.join(path, '.git')
            if os.path.exists(git_dir):
                logging.warning('.git directory found in source '
                    'package. Will remove it.')
                shutil.rmtree(git_dir)
            self.git_run(
                ['--work-tree', path, 'add', '-f', '-A'],
                env=index_env,
            )
            cp = self.git_run(
                ['--work-tree', path, 'write-tree'],
                env=index_env,
            )
        tree_hash_str = decode_binary(cp.stdout).strip()
        tree = self._local_repo.get(tree_hash_str)

        # Add any empty directories that git did not import. Workaround for LP:
        # #1687057.
        replacement_oid = self._add_missing_tree_dirs(
            repo=self._local_repo,
            top_path=path,
            top_tree=tree,
        )
        if replacement_oid:
            # Empty directories had to be added
            return str(replacement_oid)  # return the replacement instead
        else:
            # No empty directories were added
            return tree_hash_str         # no replacement was needed
