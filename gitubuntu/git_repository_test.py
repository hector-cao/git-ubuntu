import copy
import itertools
import os
import shutil
import tempfile
import unittest
import unittest.mock

import pygit2
import pytest

import gitubuntu.git_repository as target
from gitubuntu.repo_builder import (
    Blob,
    Commit,
    Placeholder,
    Repo,
    SourceTree,
    Symlink,
    Tree,
)
from gitubuntu.source_builder import Source, SourceSpec
from gitubuntu.test_fixtures import (
    repo,
    pygit2_repo,
)
from gitubuntu.test_util import get_test_changelog


@pytest.mark.parametrize('changelog_name, expected', [
    ('test_versions_1', ['1.0', None]),
    ('test_versions_2', ['2.0', '1.0']),
    ('test_versions_3', ['4.0', '3.0']),
    ('test_versions_unknown', ['ss-970814-1', None]),
])
def test_changelog_versions(changelog_name, expected):
    test_changelog = get_test_changelog(changelog_name)
    assert [test_changelog.version, test_changelog.previous_version] == expected


@pytest.mark.parametrize('changelog_name, expected', [
    ('test_versions_unknown', ['ss-970814-1',]),
])
def test_changelog_all_versions(changelog_name, expected):
    test_changelog = get_test_changelog(changelog_name)
    assert test_changelog.all_versions == expected


def test_changelog_distribution():
    test_changelog = get_test_changelog('test_distribution')
    assert test_changelog.distribution == 'xenial'


def test_changelog_date():
    test_changelog = get_test_changelog('test_date_1')
    assert test_changelog.date == 'Mon, 12 May 2016 08:14:34 -0700'
    test_changelog = get_test_changelog('test_date_2')
    assert test_changelog.date == 'Mon, 12 May 2016 08:14:34 -0700'


def test_changelog_utf8():
    test_changelog = get_test_changelog('test_utf8_error')
    assert test_changelog.version == '1.0.3-2'


def test_changelog_duplicate():
    # Changelog.all_versions should successfully return without an assertion

    # Xenial's dpkg-parsechangelog eliminates duplicate versions. Bionic's
    # dpkg-parsechangelog does not. We rely on the behaviour of
    # dpkg-parsechangelog from Bionic, where this test passes. The test fails
    # when using Xenial's dpkg-parsechangelog, where its behaviour doesn't
    # match our assumptions elsewhere.

    # -with-extra includes an extra changelog entry at the end. This is
    # currently needed to trip the assertion because it truncates the longer
    # list before its comparison. This will get fixed in a subsequent commit,
    # but using it here ensures that this test will correctly trip regardless
    # of the presence of that unrelated bug.
    test_changelog = get_test_changelog('duplicate-version-with-extra')
    test_changelog.all_versions


def test_changelog_all_versions_assertion_mismatched_length():
    # if Changelog.all_versions finds that self._changelog.versions mismatches
    # self._shell_all_versions, it is supposed to raise an assertion. Here is
    # an edge case where at one point in development it did not. We fake both
    # _changelog.versions and _shell_all_versions to an edge case where they
    # mismatch.
    with unittest.mock.patch(
        'gitubuntu.git_repository.Changelog._shell_all_versions',
        new_callable=unittest.mock.PropertyMock
    ) as mock_shell_all_versions:
        mock_shell_all_versions.return_value = ['a']
        test_changelog = target.Changelog(b'')
        test_changelog._changelog = unittest.mock.Mock()
        test_changelog._changelog.versions = ['a', 'b']
        with pytest.raises(target.ChangelogError):
            test_changelog.all_versions


@pytest.mark.parametrize('tree_func', [
    # The tree_func parameter is a function that accepts a mock Blob that is to
    # represent the changelog blob itself and returns a mock Tree with the mock
    # Blob embedded somewhere within it. The test function can then ensure that
    # follow_symlinks_to_blob can correctly find the changelog Blob given the
    # Tree.

    # Of course this is only expected to work if, after checking out the Tree,
    # "cat debian/changelog" would work. But this allows us to test the various
    # permutations of symlink following in Trees that _are_ valid.

    # Simple case
    lambda b: Tree({
        'debian': Tree({'changelog': b}),
    }),

    # Symlink in debian/
    lambda b: Tree({
        'debian': Tree({
                    'changelog.real': b,
                    'changelog': Symlink('changelog.real'),
                }),
    }),

    # Symlink to parent directory
    lambda b: Tree({
        'changelog': b,
        'debian': Tree({
            'changelog': Symlink('../changelog'),
        })
    }),

    # Symlink to subdirectory
    lambda b: Tree({
        'debian': Tree({
            'changelog': Symlink('subdirectory/changelog'),
            'subdirectory': Tree({'changelog': b}),
        })
    }),

    # debian/ itself is a symlink to a different directory
    lambda b: Tree({
        'pkg': Tree({'changelog': b}),
        'debian': Symlink('pkg'),
    })
])
def test_follow_symlinks_to_blob(pygit2_repo, tree_func):
    blob = Blob(b'')
    blob_id = blob.write(pygit2_repo)
    tree = pygit2_repo.get(tree_func(blob).write(pygit2_repo))
    result_blob = target.follow_symlinks_to_blob(
        pygit2_repo,
        tree,
        'debian/changelog',
    )
    assert result_blob.id == blob_id


@pytest.mark.parametrize('tree', [
    Tree({}),
    Tree({'debian': Tree({})}),
    Tree({'debian': Tree({'changelog': Symlink('other')})}),
    Tree({'debian': Tree({'changelog': Symlink('../other')})}),
])
def test_follow_symlinks_to_blob_not_found(pygit2_repo, tree):
    pygit2_tree = pygit2_repo.get(tree.write(pygit2_repo))
    with pytest.raises(KeyError):
        target.follow_symlinks_to_blob(
            pygit2_repo,
            pygit2_tree,
            'debian/changelog',
        )


def test_renameable_dir_basename(tmpdir):
    p = tmpdir.join('foo')
    p.ensure()
    rd = target.RenameableDir(str(p))
    assert rd.basename == 'foo'


def test_renameable_dir_basename_setter(tmpdir):
    p = tmpdir.join('foo')
    p.ensure()
    rd = target.RenameableDir(str(p))
    rd.basename = 'bar'
    assert rd.basename == 'bar'
    assert tmpdir.join('bar').check()


def test_dot_git_match(tmpdir):
    for name in ['.git', 'git', '..git', 'other']:
        tmpdir.join(name).ensure()

    result = set(
        x.basename
        for x in tmpdir.listdir(
            fil=lambda x: target._dot_git_match(str(x.basename))
        )
    )
    assert result == set(['.git', '..git'])


def test_renameable_dir_listdir(tmpdir):
    for name in ['.git', 'git', '..git', 'other']:
        tmpdir.join(name).ensure()
    rd = target.RenameableDir(str(tmpdir))
    result = set(rd.listdir(target._dot_git_match))
    assert result == set([
        target.RenameableDir(os.path.join(str(tmpdir), '.git')),
        target.RenameableDir(os.path.join(str(tmpdir), '..git')),
    ])


def test_renamable_dir_recursive(tmpdir):
    a = tmpdir.join('foo')
    a.ensure_dir()
    b = tmpdir.join('bar')
    b.ensure()
    assert target.RenameableDir(str(a)).recursive
    assert not target.RenameableDir(str(b)).recursive


def test_renameable_dir_str(tmpdir):
    p = tmpdir.join('foo')
    p.ensure()
    rd = target.RenameableDir(str(p))
    assert str(rd) == os.path.join(str(tmpdir), 'foo')


def test_renameable_dir_repr(tmpdir):
    p = tmpdir.join('foo')
    p.ensure()
    rd = target.RenameableDir(str(p))
    assert repr(rd) == ("RenameableDir('%s/foo')" % str(tmpdir))


def test_renameable_dir_hash_eq(tmpdir):
    p1a = tmpdir.join('foo')
    p1b = tmpdir.join('foo')
    p2 = tmpdir.join('bar')

    p1a.ensure()
    p2.ensure()

    rd1a = target.RenameableDir(str(p1a))
    rd1b = target.RenameableDir(str(p1b))
    rd2 = target.RenameableDir(str(p2))

    assert rd1a == rd1b
    assert rd1a != rd2


def test_fake_renameable_dir_basename():
    path = target.FakeRenameableDir('foo', None)
    assert path.basename == 'foo'


def test_fake_renameable_dir_basename_setter():
    path = target.FakeRenameableDir('foo', None)
    path.basename = 'bar'
    assert path.basename == 'bar'


def test_fake_renameable_dir_listdir():
    path = target.FakeRenameableDir(None, [
        target.FakeRenameableDir('.git', None),
        target.FakeRenameableDir('git', None),
        target.FakeRenameableDir('..git', None),
        target.FakeRenameableDir('other', None),
    ])
    result = set(x.basename for x in path.listdir(fil=target._dot_git_match))
    assert result == set(['.git', '..git'])


def test_fake_renameable_dir_recursive():
    assert target.FakeRenameableDir(['foo'], []).recursive
    assert not target.FakeRenameableDir(['foo'], None).recursive


def test_fake_renameable_dir_hash_eq():
    variations = [
        target.FakeRenameableDir(None, None),
        target.FakeRenameableDir(None, []),
        target.FakeRenameableDir('foo', []),
        target.FakeRenameableDir(None, [
            target.FakeRenameableDir('foo', None)]
        ),
        target.FakeRenameableDir(None, [
            target.FakeRenameableDir('foo', [
                target.FakeRenameableDir('bar', None)
            ]),
        ]),
    ]
    for a, b in itertools.product(variations, variations):
        if a is b:
            assert a == b
        else:
            assert a != b


def test_fake_renameable_dir_repr():
    rd = target.FakeRenameableDir('foo', [target.FakeRenameableDir('bar', [])])
    assert (
        repr(rd) == "FakeRenameableDir('foo', [FakeRenameableDir('bar', [])])"
    )


@pytest.mark.parametrize('initial,expected', [
    # Empty directory remains unchanged
    (
        target.FakeRenameableDir(None, []),
        target.FakeRenameableDir(None, []),
    ),
    # Basic .git -> ..git escape
    (
        target.FakeRenameableDir(
            None,
            [target.FakeRenameableDir('.git', None)],
        ),
        target.FakeRenameableDir(
            None,
            [target.FakeRenameableDir('..git', None)],
        ),
    ),
    # .git and ..git both exist
    (
        target.FakeRenameableDir(
            None,
            [
                target.FakeRenameableDir(
                    '.git',
                    [target.FakeRenameableDir('.git', None)],
                )
            ],
        ),
        target.FakeRenameableDir(
            None,
            [
                target.FakeRenameableDir(
                    '..git',
                    [target.FakeRenameableDir('..git', None)],
                )
            ],
        ),
    ),
    # git remains unchanged
    (
        target.FakeRenameableDir(
            None,
            [target.FakeRenameableDir('git', None)],
        ),
        target.FakeRenameableDir(
            None,
            [target.FakeRenameableDir('git', None)],
        ),
    ),
    # .git contains a .git
    (
        target.FakeRenameableDir(
            None,
            [
                target.FakeRenameableDir('.git', None),
                target.FakeRenameableDir('..git', None),
            ],
        ),
        target.FakeRenameableDir(
            None,
            [
                target.FakeRenameableDir('..git', None),
                target.FakeRenameableDir('...git', None),
            ],
        ),
    ),
])
def test_escape_dot_git(initial, expected):
    state = copy.deepcopy(initial)
    # Once escaped, we should get to what was expected
    target._escape_unescape_dot_git(state, target._EscapeDirection.ESCAPE)
    assert state == expected
    # Once unescaped, we should get back to where we started since the escaping
    # mechanism is lossless.
    target._escape_unescape_dot_git(state, target._EscapeDirection.UNESCAPE)
    assert state == initial


def test_unescape_dot_git_raises():
    """Test that unescaping something with '.git' raises an exception."""
    with pytest.raises(RuntimeError):
        target._escape_unescape_dot_git(
            target.FakeRenameableDir(
                None,
                [target.FakeRenameableDir('.git', None)],
            ),
            direction=target._EscapeDirection.UNESCAPE,
        )


@pytest.mark.parametrize('direction', [
    target._EscapeDirection.ESCAPE,
    target._EscapeDirection.UNESCAPE,
])
def test_escape_dot_git_ordering(direction):
    """Test that renames happen in the correct order.

    ...git -> ....git must happen before ..git -> ...git to avoid a collision,
    and vice versa in the unescape case.
    """
    # Avoid '.git' as it isn't valid in the reverse direction
    inner2 = target.FakeRenameableDir('..git', None)
    inner3 = target.FakeRenameableDir('...git', None)
    inputs = [inner2, inner3]
    if direction is target._EscapeDirection.ESCAPE:
        expected_order = [inner3, inner2]
    else:
        expected_order = [inner2, inner3]
    for given_order in [inputs, reversed(inputs)]:
        top = target.FakeRenameableDir(None, given_order)
        target._escape_unescape_dot_git(top, direction)
        assert all(x is y for x, y in zip(top._rename_record, expected_order))


def test_empty_dir_to_tree(pygit2_repo, tmpdir):
    tree_hash = target.GitUbuntuRepository.dir_to_tree(
        pygit2_repo,
        str(tmpdir),
    )
    assert tree_hash == str(Tree({}).write(pygit2_repo))


def test_onefile_dir_to_tree(pygit2_repo, tmpdir):
    tmpdir.join('foo').write('bar')
    tree_hash = target.GitUbuntuRepository.dir_to_tree(
        pygit2_repo,
        str(tmpdir),
    )
    assert tree_hash == str(Tree({'foo': Blob(b'bar')}).write(pygit2_repo))


def test_git_escape_dir_to_tree(pygit2_repo, tmpdir):
    tmpdir.mkdir('.git')
    tree_hash = target.GitUbuntuRepository.dir_to_tree(
        pygit2_repo,
        str(tmpdir),
        escape=True,
    )
    assert tree_hash == str(Tree({'..git': Tree({})}).write(pygit2_repo))


@pytest.mark.parametrize('tree_data,expected_path', [
    # Empty tree -> default
    (Tree({}), 'debian/patches/series'),

    # Empty debian/patches directory -> default
    (Tree({'debian': Tree({'patches': Tree({})})}), 'debian/patches/series'),

    # Only debian/patches/series -> that one
    (
        Tree({'debian': Tree({'patches': Tree({'series': Blob(b'')})})}),
        'debian/patches/series',
    ),

    # Only debian/patches/debian.series -> that one
    (
        Tree({'debian': Tree({'patches': Tree({
            'debian.series': Blob(b'')
        })})}),
        'debian/patches/debian.series',
    ),

    # Both -> debian.series
    (
        Tree({'debian': Tree({'patches': Tree({
            'debian.series': Blob(b''),
            'series': Blob(b''),
        })})}),
        'debian/patches/debian.series',
    ),
])
def test_determine_quilt_series_path(pygit2_repo, tree_data, expected_path):
    tree_obj = pygit2_repo.get(tree_data.write(pygit2_repo))
    path = target.determine_quilt_series_path(pygit2_repo, tree_obj)
    assert path == expected_path


def test_quilt_env(pygit2_repo):
    tree_builder = Tree({'debian':
        Tree({'patches': Tree({'debian.series': Blob(b'')})})
    })
    tree_obj = pygit2_repo.get(tree_builder.write(pygit2_repo))
    env = target.quilt_env(pygit2_repo, tree_obj)
    assert env == {
        'EDITOR': 'true',
        'QUILT_NO_DIFF_INDEX': '1',
        'QUILT_NO_DIFF_TIMESTAMPS': '1',
        'QUILT_PATCHES': 'debian/patches',
        'QUILT_SERIES': 'debian/patches/debian.series',
    }


def test_repo_quilt_env(repo):
    tree_builder = Tree({'debian':
        Tree({'patches': Tree({'debian.series': Blob(b'')})})
    })
    tree_obj = repo.raw_repo.get(tree_builder.write(repo.raw_repo))
    env = repo.quilt_env(tree_obj)
    expected_inside = {
        'EDITOR': 'true',
        'QUILT_NO_DIFF_INDEX': '1',
        'QUILT_NO_DIFF_TIMESTAMPS': '1',
        'QUILT_PATCHES': 'debian/patches',
        'QUILT_SERIES': 'debian/patches/debian.series',
    }
    for k, v in expected_inside.items():
        assert env[k] == v

    # In addition to the settings above, check that
    # GitUbuntuRepository.quilt_env has correctly merged in the usual
    # environment. Testing that a few keys that we expect to be set are set
    # should suffice.
    expected_other_keys = ['HOME', 'GIT_DIR', 'GIT_WORK_TREE']
    for k in expected_other_keys:
        assert env[k]


def test_repo_quilt_env_from_treeish_str(repo):
    tree_builder = Tree({'debian':
        Tree({'patches': Tree({'debian.series': Blob(b'')})})
    })
    tree_obj = repo.raw_repo.get(tree_builder.write(repo.raw_repo))
    env = repo.quilt_env_from_treeish_str(str(tree_obj.id))
    expected_inside = {
        'EDITOR': 'true',
        'QUILT_NO_DIFF_INDEX': '1',
        'QUILT_NO_DIFF_TIMESTAMPS': '1',
        'QUILT_PATCHES': 'debian/patches',
        'QUILT_SERIES': 'debian/patches/debian.series',
    }
    for k, v in expected_inside.items():
        assert env[k] == v


def test_repo_derive_env_change(repo):
    # Changing the dictionary of a GitUbuntuRepository instance env attribute
    # must not have any effect on the env itself. While this may stretch a
    # little further than a normal instance property, it's worth enforcing this
    # as this particular attribute is at particular risk due to how it tends to
    # be used.
    e1 = repo.env
    e1[unittest.mock.sentinel.k] = unittest.mock.sentinel.v
    assert unittest.mock.sentinel.k not in repo.env


@pytest.mark.parametrize(
   'description, input_data, old_ubuntu, new_debian, expected',
   [
        (
            'Common case',
            Repo(
                commit_list=[
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            ),
                        ),
                        name='old/debian',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['1-1ubuntu1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('old/debian'),],
                        name='old/ubuntu',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['2-1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('old/debian'),],
                        name='new/debian',
                    ),
                ],
                branches={},
                tags={
                    'pkg/import/1-1': Placeholder('old/debian'),
                    'pkg/import/1-1ubuntu1': Placeholder('old/ubuntu'),
                    'pkg/import/2-1': Placeholder('new/debian'),
                },
            ),
            'pkg/import/1-1ubuntu1',
            'pkg/import/2-1',
            'pkg/import/1-1',
        ),
        (
            'Ubuntu delta based on a NMU',
            Repo(
                commit_list=[
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            ),
                        ),
                        name='fork_point',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['1-1.1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('fork_point')],
                        name='old/debian',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['1-1.1ubuntu1', '1-1.1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('old/debian'),],
                        name='old/ubuntu',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['2-1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('fork_point'),],
                        name='new/debian',
                    ),
                ],
                branches={},
                tags={
                    'pkg/import/1-1': Placeholder('fork_point'),
                    'pkg/import/1-1.1': Placeholder('old/debian'),
                    'pkg/import/1-1.1ubuntu1': Placeholder('old/ubuntu'),
                    'pkg/import/2-1': Placeholder('new/debian'),
                },
            ),
            'pkg/import/1-1.1ubuntu1',
            'pkg/import/2-1',
            'pkg/import/1-1.1',
        ),
        (
            'Ubuntu upstream version head of Debian',
            Repo(
                commit_list=[
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            ),
                        ),
                        name='old/debian',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['1-1ubuntu1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('old/debian'),],
                        name='mid_ubuntu',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['2-0ubuntu1', '1-1ubuntu1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('mid_ubuntu'),],
                        name='old/ubuntu',
                    ),
                    Commit(
                        tree=SourceTree(
                            Source(
                                SourceSpec(
                                    changelog_versions=['3-1', '1-1',],
                                    native=False,
                                )
                            ),
                        ),
                        parents=[Placeholder('old/debian'),],
                        name='new/debian',
                    ),
                ],
                branches={},
                tags={
                    'pkg/import/1-1': Placeholder('old/debian'),
                    'pkg/import/1-1ubuntu1': Placeholder('mid_ubuntu'),
                    'pkg/import/2-0ubuntu1': Placeholder('old/ubuntu'),
                    'pkg/import/3-1': Placeholder('new/debian'),
                },
            ),
            'pkg/import/2-0ubuntu1',
            'pkg/import/3-1',
            'pkg/import/1-1',
        ),
   ],
)
def test_repo_find_ubuntu_merge(
   description,
   repo,
   input_data,
   old_ubuntu,
   new_debian,
   expected,
):
    input_data.write(repo.raw_repo)
    merge_base = repo.find_ubuntu_merge_base(old_ubuntu)

    assert merge_base

    assert str(
        repo.get_commitish(merge_base).peel(pygit2.Commit).id
    ) == str(
        repo.get_commitish(expected).peel(pygit2.Commit).id
    )


def test_repo_does_cleanup():
    path = tempfile.mkdtemp()
    try:
        repo = target.GitUbuntuRepository(
            path,
            delete_on_close=True,
        )
        repo.close()
        assert not os.path.exists(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def test_repo_does_not_cleanup():
    path = tempfile.mkdtemp()
    try:
        repo = target.GitUbuntuRepository(
            path,
            delete_on_close=False,
        )
        repo.close()
        assert os.path.exists(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)
