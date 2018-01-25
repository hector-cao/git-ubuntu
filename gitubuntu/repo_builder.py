import functools
import tempfile
import unittest

import pygit2
import pytest


"""Build test git repositories as data structures

Represent a git repository as a data structure, nesting using Tree objects as
required. Name objects in a flat namespace using the name keyword object to
these constructors.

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
    'Symlink',
    'Placeholder',
    'Tree',
]

# General notes

# Sometimes tests need to check an object hash matches something in a supplied
# builder repo tree. In this case, it seems redundant and messy to have to
# write that object again to get its hash. Perhaps objects should cache their
# hashes or something?


DEFAULT_SIGNATURE = pygit2.Signature(
    name='Test Builder',
    email='test@example.com',
    time=0,  # don't default to current time for hash reproducibility
)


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


class Commit(NamedMixin, WriteMixin):
    def __init__(self, tree, parents=None, message=None, **kwargs):
        super().__init__(**kwargs)
        self.tree = tree
        self.parents = parents or []
        self.message = 'Test commit' if message is None else message

    def _obj_to_oid(self, repo, record=None):
        return repo.create_commit(
            None,
            DEFAULT_SIGNATURE,
            DEFAULT_SIGNATURE,
            self.message,
            self.tree.write(repo),
            [parent.write(repo, record=record) for parent in self.parents],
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

    def testCommitMessage(self):
        ref = Commit(Tree({}), message='foo').write(self.repo)
        commit = self.repo.get(ref)
        assert commit.message == 'foo'

    def testCommitParents(self):
        tree = Tree({})
        top = Commit(tree, message='top')
        top_ref = top.write(self.repo)
        child_a = Commit(tree, parents=[top], message='child_a')
        child_a_ref = child_a.write(self.repo)
        child_b = Commit(tree, parents=[top], message='child_b')
        child_b_ref = child_b.write(self.repo)
        merge = Commit(tree, parents=[child_a, child_b], message='merge')
        merge_ref = merge.write(self.repo)

        merge_commit = self.repo.get(merge_ref)
        assert merge_commit.parent_ids == [child_a_ref, child_b_ref]

        child_a_commit = self.repo.get(child_a_ref)
        assert child_a_commit.parent_ids == [top_ref]

        top_commit = self.repo.get(top_ref)
        assert top_commit.parent_ids == []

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
