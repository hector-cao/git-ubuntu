import binascii
import functools
import tempfile
import unittest

import pygit2
import pytest

import gitubuntu.importer
from gitubuntu.test_fixtures import (
    repo,
    pygit2_repo,
)

# Only for tests; can move to repo_builder_test when the move is done
import gitubuntu.git_repository
from gitubuntu.source_builder import Source


"""Build test git repositories as data structures

Represent a git repository as a data structure, nesting using Tree objects as
required. Name objects in a flat namespace using the name keyword object to
these constructors.

Use a SourceTree object to get something that behaves like a Tree but is
actually the exact source of a full, unpacked source package described using
source_builder.Source. As source_builder.Source is slow, however, using a Tree
directly is preferred when the behaviour under test does not need a complete
source tree.

Reference the same object with a Placeholder giving the name of the target to
its constructor. This allows a build in a single data structure instead of
having to use multiple statements to grab references to other parts of the same
structure.

Write any object (including any children as necessary) using the write method,
which takes a single pygit2.Repository parameter. This returns the pygit2.Oid
of the top level written object.

Objects must be treated as immutable. The result of mutating an object after it has been constructed is undefined.
"""


__all__ = [
    'Blob',
    'Commit',
    'ExecutableBlob',
    'SourceTree',
    'Symlink',
    'Placeholder',
    'Tree',
]

# General notes

# Sometimes tests need to check an object hash matches something in a supplied
# builder repo tree. In this case, it seems redundant and messy to have to
# write that object again to get its hash. Perhaps objects should cache their
# hashes or something?


class NamedMixin:
    def __init__(self, name=None):
        self.name = name


class WriteMixin:
    def write(self, repo, record=None):
        record = record or dict()
        try:
            return record[self]
        except KeyError:
            record[self] = self._obj_to_oid(repo, record)
            return record[self]


class Placeholder:
    def __init__(self, target_name):
        self.target_name = target_name

    def walk(self, parent=None):
        yield parent, self


class Blob(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_BLOB

    def __init__(self, content, **kwargs):
        """Construct a Blob

        @param content: a bytes object of the desired blob contents
        """
        super().__init__(**kwargs)
        self.content = content

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        return repo.create_blob(self.content)


class ExecutableBlob(Blob):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_BLOB_EXECUTABLE


class Symlink(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_LINK

    def __init__(self, target, **kwargs):
        """Construct a symlink

        @param target: a bytes object containing the target

        target is not interpreted; it is exactly equivalent to the first
        parameter to ln(1).
        """
        super().__init__(**kwargs)
        self.target = target

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        return repo.create_blob(self.target)


class Tree(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_TREE

    def __init__(self, entries, **kwargs):
        """Construct a tree

        A tree is equivalent to a directory and contains zero or more entries

        @param entries: a dictionary whose values are other objects from this
                        module
        """
        super().__init__(**kwargs)
        self.entries = entries

    def __getitem__(self, k):
        if k == self.name:
            return self

        # XXX inefficient
        for entry in self.entries.values():
            if isinstance(entry, Placeholder):
                # As an exception, Placeholders don't have names so cannot be
                # located using this method.
                continue
            if entry.name == k:
                return entry
            elif isinstance(entry, type(self)):
                try:
                    return entry[k]
                except KeyError:
                    pass
        raise KeyError('Object named %r not found' % k)

    def replace(self, old, new):
        # XXX inefficient
        for name, entry in self.entries.items():
            if entry is old:
                self.entries[name] = new
                return
        raise KeyError("Cannot find %r in entries" % old)

    def walk(self, parent=None):
        for entry in self.entries.values():
            yield from entry.walk(parent=self)
        yield parent, self

    def _obj_to_oid(self, repo, record):
        tree_builder = repo.TreeBuilder()
        for name, entry in self.entries.items():
            tree_builder.insert(
                name,  # name
                entry.write(repo, record=record),  # oid
                entry.GIT_TREE_ATTR,  # attr
            )
        return tree_builder.write()


class SourceTree(NamedMixin, WriteMixin):
    def __init__(self, source, **kwargs):
        """Construct a git tree representation of a source_builder.Source

        :param source_tree.SourceBuilder source: the source whose git tree this
            object will represent
        """
        super().__init__(**kwargs)
        self.source = source

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        with self.source as dsc_path:
            oid_str = gitubuntu.importer.dsc_to_tree_hash(repo, dsc_path)
        return pygit2.Oid(binascii.unhexlify(oid_str))


class Commit(NamedMixin, WriteMixin):
    def __init__(self, tree, **kwargs):
        super().__init__(**kwargs)
        self.tree = tree

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record=None):
        return repo.create_commit(
            None,
            pygit2.Signature(name='Test Builder', email='test@example.com'),
            pygit2.Signature(name='Test Builder', email='test@example.com'),
            'Test commit',
            self.tree.write(repo),
            [],
        )

    def __getitem__(self, k):
        return self if self.name == k else self.tree[k]


def replace_placeholders(top):
    for parent, obj in top.walk():
        if isinstance(obj, Placeholder):
            parent.replace(obj, top[obj.target_name])


class TestObjectCreation(unittest.TestCase):
    def setUp(self):
        self.git_dir = tempfile.TemporaryDirectory()
        self.repo = pygit2.init_repository(self.git_dir.name)

    def tearDown(self):
        self.repo = None
        self.git_dir.cleanup()

    def testBlobCreation(self):
        ref = Blob(b'foo').write(self.repo)
        assert self.repo.get(ref).data == b'foo'

    def testExecutableBlobTreeCreation(self):
        tree_ref = Tree({'foo': ExecutableBlob(b'bar')}).write(self.repo)
        tree_entry = self.repo.get(tree_ref)['foo']
        assert self.repo.get(tree_entry.id).data == b'bar'
        assert tree_entry.filemode == pygit2.GIT_FILEMODE_BLOB_EXECUTABLE

    def testSymlinkTreeCreation(self):
        tree_ref = Tree({'foo': Symlink(b'bar')}).write(self.repo)
        tree_entry = self.repo.get(tree_ref)['foo']
        assert tree_entry.filemode == pygit2.GIT_FILEMODE_LINK

    def testCommitCreation(self):
        tree = Tree({'foo': Blob(b'bar')})
        tree_ref = tree.write(self.repo)
        commit_ref = Commit(tree).write(self.repo)
        commit = self.repo.get(commit_ref)
        assert commit.tree_id == tree_ref

    def testNameSearch(self):
        inner_tree = Tree({'foo': Blob(b'bar', name='blob')}, name='inner')
        outer_tree = Tree({'baz': inner_tree}, name='outer')
        commit = Commit(outer_tree, name='commit')
        assert commit['commit'] is commit
        assert commit['inner'] is inner_tree
        assert commit['outer'] is outer_tree
        assert isinstance(commit['blob'], Blob)
        with pytest.raises(KeyError):
            commit['absent']


def test_source_tree(pygit2_repo):
    commit_str = Commit(SourceTree(Source())).write(pygit2_repo)
    commit = pygit2_repo.get(commit_str)
    assert gitubuntu.git_repository.follow_symlinks_to_blob(
        repo=pygit2_repo,
        treeish_object=commit,
        path='debian/changelog',
    )


@pytest.mark.parametrize('cls', [
    functools.partial(Blob, b'qux'),
    functools.partial(ExecutableBlob, b'qux'),
    functools.partial(Symlink, 'target'),
    functools.partial(Tree, {}),
])
def test_placeholder(cls):
    common_blob = cls(name='name')
    top = Tree({'foo': common_blob, 'bar': Placeholder('name')})
    assert top.entries['foo'] is not top.entries['bar']
    replace_placeholders(top)
    assert top.entries['foo'] is top.entries['bar']
