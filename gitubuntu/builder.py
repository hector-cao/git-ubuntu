import collections
import tempfile
import unittest

import pygit2
import pytest


# General notes

# Sometimes tests need to check an object hash matches something in a supplied
# builder repo tree. In this case, it seems redundant and messy to have to
# write that object again to get its hash. Perhaps objects should cache their
# hashes or something?


WrittenEntry = collections.namedtuple('WrittenEntry', ['id', 'obj'])


class NamedMixin:
    def __init__(self, name=None):
        self.name = name


class WriteMixin:
    def write(self, repo):
        for entry in self.write_yielding_all_entries(repo): pass
        return entry.id


class Blob(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_BLOB

    def __init__(self, content, **kwargs):
        super().__init__(**kwargs)
        self.content = content

    def write_yielding_all_entries(self, repo):
        yield WrittenEntry(repo.create_blob(self.content), self)


class ExecutableBlob(Blob):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_BLOB_EXECUTABLE


class Link(NamedMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_LINK


class Tree(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_TREE

    def __init__(self, entries, **kwargs):
        super().__init__(**kwargs)
        self.entries = entries

    def __getitem__(self, k):
        if k == self.name:
            return self

        for entry in self.entries.values():
            if entry.name == k:
                return entry
            elif isinstance(entry, type(self)):
                try:
                    return entry[k]
                except KeyError:
                    pass
        raise KeyError('Object named %r not found' % k)

    def write_yielding_all_entries(self, repo):
        tree_builder = repo.TreeBuilder()
        for name, entry in self.entries.items():
            for written_entry in entry.write_yielding_all_entries(repo):
                yield written_entry
            tree_builder.insert(
                name,  # name
                written_entry.id,  # oid
                entry.GIT_TREE_ATTR,  # attr
            )
        yield WrittenEntry(tree_builder.write(), self)


class Commit(NamedMixin, WriteMixin):
    def __init__(self, tree, **kwargs):
        super().__init__(**kwargs)
        self.tree = tree

    def write_yielding_all_entries(self, repo):
        for written_entry in self.tree.write_yielding_all_entries(repo):
            yield written_entry

        yield WrittenEntry(
            repo.create_commit(
                None,
                pygit2.Signature(name='Test Builder', email='test@example.com'),
                pygit2.Signature(name='Test Builder', email='test@example.com'),
                'Test commit',
                written_entry.id,
                [],
            ),
            self
        )

    def __getitem__(self, k):
        return self if self.name == k else self.tree[k]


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
