import tempfile
import unittest

import pygit2
import pytest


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
        super().__init__(**kwargs)
        self.content = content

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        return repo.create_blob(self.content)


class ExecutableBlob(Blob):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_BLOB_EXECUTABLE


class Link(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_LINK

    def __init__(self, target):
        self.target = target

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        return repo.create_blob(self.target)


class Tree(NamedMixin, WriteMixin):
    GIT_TREE_ATTR = pygit2.GIT_FILEMODE_TREE

    def __init__(self, entries, **kwargs):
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


def replace_placeholders_maybe(top):
    """Recursively replace placerholders iff top is a Placeholder.

    Returns top"""

    # XXX is this function still needed?

    if isinstance(top, PlaceHolder):
        replace_placeholders(top)

    return top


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

    def testLinkTreeCreation(self):
        tree_ref = Tree({'foo': Link(b'bar')}).write(self.repo)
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


class TestPlaceHolder(unittest.TestCase):
    def testTwoBlobsOneTree(self):
        common_blob = Blob(b'qux', name='name')
        top = Tree({'foo': common_blob, 'bar': Placeholder('name')})
        assert top.entries['foo'] is not top.entries['bar']
        replace_placeholders(top)
        assert top.entries['foo'] is top.entries['bar']
