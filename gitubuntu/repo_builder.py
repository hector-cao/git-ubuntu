import binascii
import copy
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

Use a Commit object to represent a git commit (constructed with a Tree object
to represent the git tree contained within it), and a Repo object to
contain and create multiple commits as needed, including ones that reference
each other using Placeholder objects.

Write any object (including any children as necessary) using the write method,
which takes a single pygit2.Repository parameter. This returns the pygit2.Oid
of the top level written object.

Objects must be treated as immutable. The result of mutating an object after it has been constructed is undefined.
"""


__all__ = [
    'Blob',
    'Commit',
    'Repo',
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


DEFAULT_SIGNATURE = pygit2.Signature(
    name='Test Builder',
    email='test@example.com',
    time=0,  # don't default to current time for hash reproducibility
    offset=0,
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
    def __init__(self, source, patches_applied=False, **kwargs):
        """Construct a git tree representation of a source_builder.Source

        :param source_tree.SourceBuilder source: the source whose git tree this
            object will represent
        :param patches_applied bool: whether patches should be applied
            in this source tree
        """
        super().__init__(**kwargs)
        self.source = source
        self.patches_applied = patches_applied

    def walk(self, parent=None):
        yield parent, self

    def _obj_to_oid(self, repo, record):
        with self.source as dsc_path:
            oid_str = gitubuntu.importer.dsc_to_tree_hash(
                repo,
                dsc_path,
                self.patches_applied,
            )
        return pygit2.Oid(binascii.unhexlify(oid_str))


class Commit(NamedMixin, WriteMixin):
    def __init__(self, tree=None, parents=None, message=None, **kwargs):
        """Construct a Commit object

        :param Tree tree: the tree contained by the commit. If None, an empty
            tree is used.
        :param list(Commit) parents: the commit objects that are the parents of
            this commit. The list may be empty if the commit is to have no
            parent.
        :param str message: the commit message.
        :param **kwargs: other parameters supplied to superclasses.
        """
        super().__init__(**kwargs)
        self.tree = tree or Tree({})
        self.parents = parents or []
        self.message = 'Test commit' if message is None else message

    def replace(self, old, new):
        for i, parent in enumerate(self.parents):
            if parent is old:
                self.parents[i] = new
                return
        raise KeyError("Cannot find %r in parents" % old)

    def walk(self, parent=None):
        for commit_parent in self.parents:
            yield from commit_parent.walk(parent=self)
        yield from self.tree.walk(parent=self)
        yield parent, self

    def _obj_to_oid(self, repo, record=None):
        return repo.create_commit(
            None,
            DEFAULT_SIGNATURE,
            DEFAULT_SIGNATURE,
            self.message,
            self.tree.write(repo),
            [parent.write(repo, record=record) for parent in self.parents],
        )


class Repo:
    """Represent a graph of commits

    We keep the commits as a list, but understand that they may relate to each
    other using parenting relationships.

    We keep the branches and tags as dictionaries of str names to either
    Commit objects or placeholder strings.

    This is affectively a commit container that exists for the
    convenience of writing them to a git repository at once.
    """
    def __init__(self, commit_list, branches=None, tags=None):
        """Construct a Repo instance

        :param list(Commit) commit_list: the commits this Repo should
            contain. These may be related to each other with parenting
            relationships, but do not have to be.
        :param dict(str: Commit or Placeholder) branches: the branches
            this Repo should contain. A branch has a name and a target
            to point to. The target can be a Commit object or
            Placeholder object.
        :param dict(str: Commit or Placeholder) tags: the tags this Repo
            should contain. A tag has a name and a target to point to.
            The target can be a Commit object or Placeholder object.
        """
        self.commit_list = commit_list
        self.branches = branches or dict()
        self.tags = tags or dict()

    def replace(self, old, new):
        for name, target in self.branches.items():
            if target is old:
                self.branches[name] = new
                return
        for name, target in self.tags.items():
            if target is old:
                self.tags[name] = new
                return
        raise KeyError("Cannot find %r in tags or branches" % old)

    def write(self, repo, record=None):
        replace_placeholders(self)
        record = record or dict()
        written_commits = [
            commit.write(repo=repo, record=record)
            for commit
            in self.commit_list
        ]
        for name, target in self.branches.items():
            repo.create_branch(
                name,
                repo.get(target.write(repo)).peel(pygit2.Commit),
            )
        for name, target in self.tags.items():
            repo.create_tag(
                name,
                target.write(repo),
                pygit2.GIT_OBJ_COMMIT,
                DEFAULT_SIGNATURE,
                'Tag message',
            )
        return written_commits[0] if written_commits else None

    def walk(self):
        for commit in self.commit_list:
            yield from commit.walk(parent=self)
        for _, branch in self.branches.items():
            yield self, branch
        for _, tag in self.tags.items():
            yield self, tag

    def copy(self, commit_list_to_add, branches_to_update, tags_to_add):
        new_repo = copy.deepcopy(self)
        new_repo.commit_list.extend(commit_list_to_add)
        new_repo.branches.update(branches_to_update)
        new_repo.tags.update(tags_to_add)
        return new_repo


def find_node(top, name):
    for parent, obj in top.walk():
        if isinstance(obj, NamedMixin):
            if obj.name == name:
                return obj
    raise KeyError("Object named %r not found" % name)


def replace_placeholders(top):
    """
    Walk @top replacing Placeholder objects with the object specified by
    the Placeholder's target_name.

    Raises KeyError if a Placeholder's target_name cannot be found under
    @top
    """

    for parent, obj in top.walk():
        if isinstance(obj, Placeholder):
            parent.replace(obj, find_node(top, obj.target_name))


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
        assert find_node(commit, 'commit') is commit
        assert find_node(commit, 'inner') is inner_tree
        assert find_node(commit, 'outer') is outer_tree
        assert isinstance(find_node(commit, 'blob'), Blob)
        with pytest.raises(KeyError):
            find_node(commit, 'absent')

    def testRepo(self):
        graph = Repo([
            Commit(Tree({}), parents=[Placeholder('parent')]),
            Commit(Tree({}), name='parent'),
        ])
        child_ref = graph.write(self.repo)
        child = self.repo.get(child_ref)
        assert child.parent_ids == [graph.commit_list[1].write(self.repo)]

    def testRepoBranchesTags(self):
        graph = Repo(
            commit_list=[
                Commit(
                    Tree({}),
                    parents=[Placeholder('parent')],
                    name='child',
                ),
                Commit(Tree({}), name='parent'),
            ],
            branches={
                'branch1': Placeholder('parent'),
                'branch2': Commit(Tree({'foo': Blob(b'qux')})),
            },
            tags={
                'tag1': Placeholder('child'),
                'tag2': Commit(Tree({'foo': Blob(b'quz')})),
            },
        )
        child_ref = graph.write(self.repo)
        child = self.repo.get(child_ref)
        assert self.repo.lookup_reference(
            'refs/heads/branch1'
        ).peel(pygit2.Commit).id == graph.commit_list[1].write(self.repo)
        assert self.repo.lookup_reference('refs/heads/branch2')
        assert self.repo.lookup_reference(
            'refs/tags/tag1'
        ).peel(pygit2.Commit).id == graph.commit_list[0].write(self.repo)
        assert self.repo.lookup_reference('refs/tags/tag2')
        assert child.parent_ids == [graph.commit_list[1].write(self.repo)]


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
    functools.partial(SourceTree, {}),
])
def test_replace_placeholders(cls):
    common_blob = cls(name='name')
    top = Tree({'foo': common_blob, 'bar': Placeholder('name')})
    assert top.entries['foo'] is not top.entries['bar']
    replace_placeholders(top)
    assert top.entries['foo'] is top.entries['bar']
    assert isinstance(top.entries['bar'], type(common_blob))


# The following test uses replace directly, because
# replace_placeholders' use of find_node will raise its own KeyError.
@pytest.mark.parametrize('testobj', [
    Tree({}),
    Commit(Tree({})),
    Repo(commit_list=[]),
])
def test_replace_missing_placeholder(testobj):
    commit = Commit(Tree({}))
    with pytest.raises(KeyError):
        testobj.replace(Placeholder('name'), commit)


def test_repo_placeholder():
    empty_tree = Tree({})
    graph = Repo(
        commit_list=[
            Commit(empty_tree, message='top', name='top'),
            Commit(
                empty_tree,
                message='child',
                parents=[Placeholder('top')],
                name='child',
            ),
        ],
        branches={
            'branch1': Placeholder('top'),
            'branch2': Placeholder('child'),
        },
        tags={
            'tag1': Placeholder('child'),
            'tag2': Placeholder('top'),
        },
    )
    replace_placeholders(graph)
    assert graph.commit_list[1].parents[0] is graph.commit_list[0]
    assert graph.branches['branch1'] is graph.commit_list[0]
    assert graph.branches['branch2'] is graph.commit_list[1]
    assert graph.tags['tag2'] is graph.commit_list[0]
    assert graph.tags['tag1'] is graph.commit_list[1]


def test_copy():
    graph = Repo(
        commit_list=[
            Commit(Tree({}), message='top', name='top'),
            Commit(
                Tree({}),
                message='child',
                parents=[Placeholder('top')],
                name='child',
            ),
        ],
        branches={
            'branch1': Placeholder('top'),
            'branch2': Placeholder('child'),
        },
        tags={
            'tag1': Placeholder('child'),
        },
    )
    copy_graph = graph.copy(
        commit_list_to_add=[
             Commit(Tree({}), message='new', name='new'),
        ],
        branches_to_update={
            'branch2': Placeholder('new'),
            'branch3': Placeholder('new'),
        },
        tags_to_add={
            'tag2': Placeholder('new'),
            'tag3': Placeholder('top'),
        }
    )
    replace_placeholders(graph)
    replace_placeholders(copy_graph)

    assert graph.commit_list[1].parents[0] is graph.commit_list[0]
    assert graph.branches['branch1'] is graph.commit_list[0]
    assert graph.tags['tag1'] is graph.commit_list[1]

    assert copy_graph.commit_list[2].message == 'new'
    assert copy_graph.branches['branch1'] is copy_graph.commit_list[0]
    assert copy_graph.branches['branch2'] is copy_graph.commit_list[2]
    assert copy_graph.branches['branch3'] is copy_graph.commit_list[2]
    assert copy_graph.tags['tag1'] is copy_graph.commit_list[1]
    assert copy_graph.tags['tag2'] is copy_graph.commit_list[2]
    assert copy_graph.tags['tag3'] is copy_graph.commit_list[0]
