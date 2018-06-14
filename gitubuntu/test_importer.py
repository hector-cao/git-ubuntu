from unittest.mock import (
    Mock,
    patch,
    sentinel,
)

import os
import pytest
import shutil
import tempfile

import pygit2

import gitubuntu.repo_builder as repo_builder
import gitubuntu.repo_comparator as repo_comparator
import gitubuntu.source_builder as source_builder

import gitubuntu.importer as target

from gitubuntu.test_fixtures import repo


@pytest.mark.parametrize('head_versions,expected', [
    (
        {
            'prefix/ubuntu/trusty': (sentinel.a, '1.0-1'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.a,
            'prefix/ubuntu/devel': sentinel.a,
        }
    ),
    (
        {
            'prefix/ubuntu/trusty': (sentinel.t, '1.0-1'),
            'prefix/ubuntu/xenial': (sentinel.x, '1.0-2'),
            'prefix/ubuntu/yakkety': (sentinel.y, '1.0-3'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.t,
            'prefix/ubuntu/xenial-devel': sentinel.x,
            'prefix/ubuntu/yakkety-devel': sentinel.y,
            'prefix/ubuntu/devel': sentinel.y,
        }
    ),
    (
        {
            'prefix/ubuntu/trusty': (sentinel.t, '1.0-1'),
            'prefix/ubuntu/trusty-security': (sentinel.ts, '1.0-1.2'),
            'prefix/ubuntu/trusty-proposed': (sentinel.tp, '1.0-1.1'),
        },
        {
            'prefix/ubuntu/trusty-devel': sentinel.ts,
            'prefix/ubuntu/devel': sentinel.ts,
        }
    ),
])
def test_devel_branch_updates(head_versions, expected):
    result = target._devel_branch_updates(
        'prefix/',
        head_versions,
        ['yakkety', 'xenial', 'trusty'],
    )
    assert set(result) == set(expected.items())


@patch('gitubuntu.importer.VERSION', '1.0')
def test_get_import_tag_msg():
    assert target.get_import_tag_msg() == 'git-ubuntu import v1.0'


@pytest.mark.parametrize(
    'head_name_value, changelog_parent_commit, upload_parent_commit, unapplied_parent_commit, expected',
    [
        (
            'importer/ubuntu/trusty',
            None,
            None,
            None,
            b'Import patches-unapplied version 1-1 to ubuntu/trusty\n\nImported using git-ubuntu import.',
        ),
        (
            'importer/ubuntu/trusty',
            '123456',
            None,
            None,
            b'Import patches-unapplied version 1-1 to ubuntu/trusty\n\nImported using git-ubuntu import.\n\nChangelog parent: 123456',
        ),
        (
            'importer/ubuntu/trusty',
            None,
            '123456',
            None,
            b'Import patches-unapplied version 1-1 to ubuntu/trusty\n\nImported using git-ubuntu import.\n\nUpload parent: 123456',
        ),
        (
            'importer/ubuntu/trusty',
            None,
            None,
            '123456',
            b'Import patches-applied version 1-1 to ubuntu/trusty\n\nImported using git-ubuntu import.\n\nUnapplied parent: 123456',
        ),
        (
            'importer/ubuntu/trusty',
            '123456',
            '789123',
            '456789',
            b'Import patches-applied version 1-1 to ubuntu/trusty\n\nImported using git-ubuntu import.\n\nChangelog parent: 123456\nUpload parent: 789123\nUnapplied parent: 456789'
        ),
    ],
)
def test_get_import_commit_msg(
    repo,
    head_name_value,
    changelog_parent_commit,
    upload_parent_commit,
    unapplied_parent_commit,
    expected,
):
    target.get_changelog_for_commit = Mock()
    target.get_changelog_for_commit.return_value = b''

    publish_spec = source_builder.SourceSpec(
        version='1-1',
        native=False,
    )
    publish_source = source_builder.Source(publish_spec)

    publish_oid = repo_builder.SourceTree(publish_source).write(repo.raw_repo)
    publish_tree_hash = str(
        repo.raw_repo.get(publish_oid).peel(pygit2.Tree).id
    )

    assert target.get_import_commit_msg(
        repo,
        publish_spec.version,
        head_name_value,
        'importer',
        publish_tree_hash,
        changelog_parent_commit,
        upload_parent_commit,
        unapplied_parent_commit,
    ) == expected


@pytest.mark.parametrize(
    'input_data, expected', [
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            [],
        ),
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={
                    'importer/import/1-1': repo_builder.Commit(repo_builder.Tree({})),
                },
            ),
            ['refs/tags/importer/import/1-1'],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport1'
                    ),
                ],
                branches={},
                tags={
                    'importer/import/1-1': repo_builder.Commit(repo_builder.Tree({})),
                    'importer/reimport/import/1-1/0': repo_builder.Commit(repo_builder.Tree({})),
                    'importer/reimport/import/1-1/1': repo_builder.Commit(repo_builder.Tree({})),
                },
            ),
            [
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
            ],
        ),
    ],
)
def test_get_existing_import_tags(repo, input_data, expected):
    input_data.write(repo.raw_repo)

    assert [
        ref.name for ref in
        target.get_existing_import_tags(repo, '1-1', 'importer')
    ] == expected


@pytest.mark.parametrize(
    'input_data, expected', [
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            [],
        ),
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={
                    'importer/applied/1-1': repo_builder.Commit(repo_builder.Tree({})),
                },
            ),
            ['refs/tags/importer/applied/1-1'],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='applied'
                    ),
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport1'
                    ),
                ],
                branches={},
                tags={
                    'importer/applied/1-1': repo_builder.Commit(repo_builder.Tree({})),
                    'importer/reimport/applied/1-1/0': repo_builder.Commit(repo_builder.Tree({})),
                    'importer/reimport/applied/1-1/1': repo_builder.Commit(repo_builder.Tree({})),
                },
            ),
            [
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
            ],
        ),
    ],
)
def test_get_existing_applied_tags(repo, input_data, expected):
    input_data.write(repo.raw_repo)

    assert [
        ref.name for ref in
        target.get_existing_applied_tags(repo, '1-1', 'importer')
    ] == expected


@pytest.mark.parametrize(
    'input_data, expected_changes, test_refs', [
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                ],
                'tags_to_add': {
                    'importer/import/1-1': repo_builder.Placeholder('import'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/import/1-1',
            ],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                ],
                branches={},
                tags={
                    'importer/import/1-1': repo_builder.Placeholder('import'),
                },
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport'
                    ),
                ],
                'tags_to_add': {
                    'importer/reimport/import/1-1/0': repo_builder.Placeholder('import'),
                    'importer/reimport/import/1-1/1': repo_builder.Placeholder('reimport'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/import/1-1',
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
            ],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport1'
                    ),
                ],
                branches={},
                tags={
                    'importer/import/1-1': repo_builder.Placeholder('import'),
                    'importer/reimport/import/1-1/0': repo_builder.Placeholder('import'),
                    'importer/reimport/import/1-1/1': repo_builder.Placeholder('reimport1'),
                },
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport2'
                    ),
                ],
                'tags_to_add': {
                    'importer/reimport/import/1-1/2': repo_builder.Placeholder('reimport2'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/import/1-1',
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
                'refs/tags/importer/reimport/import/1-1/2',
            ],
        ),
    ],
)
def test_create_import_tag(repo, input_data, expected_changes, test_refs):
    publish_commit_str = str(repo.raw_repo.get(repo_builder.Commit(
        repo_builder.Tree({})
    ).write(repo.raw_repo)).peel(pygit2.Commit).id)

    # copy before write, so that placeholders are still present
    expected_result = input_data.copy(**expected_changes)

    input_data.write(repo.raw_repo)

    target.create_import_tag(repo, publish_commit_str, '1-1', 'importer')

    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=expected_result,
        test_refs=test_refs,
    )


@pytest.mark.parametrize(
    'input_data, expected_changes, test_refs', [
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                ],
                'tags_to_add': {
                    'importer/applied/1-1': repo_builder.Placeholder('import'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/applied/1-1',
            ],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                ],
                branches={},
                tags={
                    'importer/applied/1-1': repo_builder.Placeholder('import'),
                },
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport'
                    ),
                ],
                'tags_to_add': {
                    'importer/reimport/applied/1-1/0': repo_builder.Placeholder('import'),
                    'importer/reimport/applied/1-1/1': repo_builder.Placeholder('reimport'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/applied/1-1',
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
            ],
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='import'
                    ),
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport1'
                    ),
                ],
                branches={},
                tags={
                    'importer/applied/1-1': repo_builder.Placeholder('import'),
                    'importer/reimport/applied/1-1/0': repo_builder.Placeholder('import'),
                    'importer/reimport/applied/1-1/1': repo_builder.Placeholder('reimport1'),
                },
            ),
            {
                'commit_list_to_add': [
                    repo_builder.Commit(
                        tree=repo_builder.Tree({}),
                        name='reimport2'
                    ),
                ],
                'tags_to_add': {
                    'importer/reimport/applied/1-1/2': repo_builder.Placeholder('reimport2'),
                },
                'branches_to_update': {
                },
            },
            [
                'refs/tags/importer/applied/1-1',
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
                'refs/tags/importer/reimport/applied/1-1/2',
            ],
        ),
    ],
)
def test_create_applied_tag(repo, input_data, expected_changes, test_refs):
    publish_commit_str = str(repo.raw_repo.get(repo_builder.Commit(
        repo_builder.Tree({})
    ).write(repo.raw_repo)).peel(pygit2.Commit).id)

    # copy before write, so that placeholders are still present
    expected_result = input_data.copy(**expected_changes)

    input_data.write(repo.raw_repo)

    target.create_applied_tag(repo, publish_commit_str, '1-1', 'importer')

    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=expected_result,
        test_refs=test_refs,
    )


@pytest.mark.parametrize('input_data, parent_overrides, changelog_versions, patches_applied, expected_ref',
    [
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            {},
            ['1-2', '1-1',],
            False,
            None,
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.SourceTree(
                            source_builder.Source(
                                source_builder.SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            )
                        ),
                        name='import',
                    ),
                ],
                branches={
                },
                tags={
                    'importer/import/1-1': repo_builder.Placeholder('import'),
                },
            ),
            {},
            ['1-2', '1-1'],
            False,
            'refs/tags/importer/import/1-1',
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.SourceTree(
                            source_builder.Source(
                                source_builder.SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            )
                        ),
                        name='import',
                    ),
                ],
                branches={
                },
                tags={
                    'importer/import/1-1': repo_builder.Placeholder('import'),
                },
            ),
            {},
            ['1-3', '1-2', '1-1'],
            False,
            'refs/tags/importer/import/1-1',
        ),
        (
            repo_builder.Repo(
                commit_list=[],
                branches={},
                tags={},
            ),
            {},
            ['1-2', '1-1',],
            True,
            None,
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.SourceTree(
                            source_builder.Source(
                                source_builder.SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            )
                        ),
                        name='applied',
                    ),
                ],
                branches={
                },
                tags={
                    'importer/applied/1-1': repo_builder.Placeholder('applied'),
                },
            ),
            {},
            ['1-2', '1-1'],
            True,
            'refs/tags/importer/applied/1-1',
        ),
        (
            repo_builder.Repo(
                commit_list=[
                    repo_builder.Commit(
                        tree=repo_builder.SourceTree(
                            source_builder.Source(
                                source_builder.SourceSpec(
                                    version='1-1',
                                    native=False,
                                )
                            )
                        ),
                        name='applied',
                    ),
                ],
                branches={
                },
                tags={
                    'importer/applied/1-1': repo_builder.Placeholder('applied'),
                },
            ),
            {},
            ['1-3', '1-2', '1-1'],
            True,
            'refs/tags/importer/applied/1-1',
        ),
    ],
)
def test_get_changelog_parent_commit(
    repo,
    input_data,
    parent_overrides,
    changelog_versions,
    patches_applied,
    expected_ref,
):
    input_data.write(repo.raw_repo)
    assert target.get_changelog_parent_commit(
        repo,
        'importer',
        parent_overrides,
        changelog_versions,
        patches_applied,
    ) == (
        str(repo.raw_repo.lookup_reference(expected_ref).peel(pygit2.Commit).id)
        if expected_ref else expected_ref
    )

@patch('gitubuntu.git_repository.GitUbuntuRepository.add_base_remotes')
def test_importer_main_cleanup_on_exception(add_base_remotes_mock):
    """Ensure that importer.main cleans up the temporary directory on errors

    If there are other files used/created by the importer outside of the
    repository, they are not tested for removal by this test.
    """
    # leverage that the importer creates temporary directories
    local_tmpdir = tempfile.mkdtemp()
    try:
        assert not os.listdir(local_tmpdir)

        orig_mkdtemp = tempfile.mkdtemp
        def new_mkdtemp(suffix=None, prefix=None, dir=None):
            return orig_mkdtemp(suffix, prefix, dir=local_tmpdir)

        # patch here rather than as a decorator so we can use the original
        # function above
        with patch('tempfile.mkdtemp') as mkdtemp_mock:
            class MockError(Exception): pass

            mkdtemp_mock.side_effect = new_mkdtemp

            add_base_remotes_mock.side_effect = MockError()
            with pytest.raises(MockError):
                target.main(pkgname='dummy', owner='dummy')

        assert not os.listdir(local_tmpdir)
    finally:
        shutil.rmtree(local_tmpdir)


@patch('gitubuntu.importer._main_with_repo')
def test_importer_close_repository_on_exception(main_with_repo_mock):
    """Ensure that importer.main closes the repository in error cases

    Together with unit tests on the behaviour of GitUbuntuRepository.close(),
    this ensures that the repository directory is correctly cleaned up when
    required.

    This is effectively a white box test as we rely on the following
    implementation details of importer.main:

     * That it calls _main_with_repo to do the actual work such that we can
       mock failure of its entire call with an exception.

     * That it will still function enough to correctly close the repository
       on _main_with_repo failure and when given no other arguments.

    If these implementation assumptions stop being true, this test will stop
    passing and will need reworking.
    """
    class MockError(Exception): pass
    main_with_repo_mock.side_effect = MockError()
    repo = Mock()
    with pytest.raises(MockError):
        target.main(pkgname='dummy', owner='dummy', repo=repo)
    repo.close.assert_called()
