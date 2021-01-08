from unittest.mock import (
    Mock,
    patch,
    sentinel,
)

import datetime
import os
import pytest
import shutil
import tempfile

import pkg_resources
import pygit2

from gitubuntu.patch_state import PatchState
import gitubuntu.repo_builder as repo_builder
from gitubuntu.repo_builder import Placeholder
import gitubuntu.repo_comparator as repo_comparator
import gitubuntu.source_builder as source_builder
import gitubuntu.spec as spec
import gitubuntu.version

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


def test_get_import_tag_msg():
    assert target.get_import_tag_msg() == 'git-ubuntu import'


@pytest.mark.parametrize(
    'patch_state, expected',
    [
        (
            PatchState.UNAPPLIED,
            b'1-1 (patches unapplied)\n\nImported using git-ubuntu import.',
        ),
        (
            PatchState.APPLIED,
            b'1-1 (patches applied)\n\nImported using git-ubuntu import.',
        ),
    ],
)
def test_get_import_commit_msg(
    repo,
    patch_state,
    expected,
):
    """Test that get_import_commit_msg is generally correct

    This is the general parameterised test for the common case uses of
    target.get_import_commit_msg.

    This test uses a default source_builder.SourceSpec() to construct a test
    source tree to provide to get_import_commit_msg, so defaults from
    SourceSpec() will be used such as a package version string of '1-1'.

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    :param PatchState patch_state: whether the commit is for an unapplied or
        applied import, as passed through to the function under test
    :param bytes expected: the expected return value from get_import_commit_msg
    """
    publish_spec = source_builder.SourceSpec()
    publish_source = source_builder.Source(publish_spec)

    publish_oid = repo_builder.SourceTree(publish_source).write(repo.raw_repo)
    publish_tree_hash = str(
        repo.raw_repo.get(publish_oid).peel(pygit2.Tree).id
    )

    assert target.get_import_commit_msg(
        repo,
        publish_spec.version,
        patch_state,
    ) == expected


@pytest.mark.parametrize(
    'input_repo, patch_state, expected', [
        (
            repo_builder.Repo(),
            PatchState.UNAPPLIED,
            [],
        ),
        (
            repo_builder.Repo(
                tags={'importer/import/1-1': repo_builder.Commit()},
            ),
            PatchState.UNAPPLIED,
            ['refs/tags/importer/import/1-1'],
        ),
        (
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit(name='import'),
                    repo_builder.Commit(name='reimport1'),
                ],
                tags={
                    'importer/import/1-1': repo_builder.Commit(),
                    'importer/reimport/import/1-1/0': repo_builder.Commit(),
                    'importer/reimport/import/1-1/1': repo_builder.Commit(),
                },
            ),
            PatchState.UNAPPLIED,
            [
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
            ],
        ),
        (
            repo_builder.Repo(),
            PatchState.APPLIED,
            [],
        ),
        (
            repo_builder.Repo(
                tags={'importer/applied/1-1': repo_builder.Commit()},
            ),
            PatchState.APPLIED,
            ['refs/tags/importer/applied/1-1'],
        ),
        (
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit(name='applied'),
                    repo_builder.Commit(name='reimport1'),
                ],
                tags={
                    'importer/applied/1-1': repo_builder.Commit(),
                    'importer/reimport/applied/1-1/0': repo_builder.Commit(),
                    'importer/reimport/applied/1-1/1': repo_builder.Commit(),
                },
            ),
            PatchState.APPLIED,
            [
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
            ],
        ),
    ],
)
def test_get_existing_import_tags(repo, patch_state, input_repo, expected):
    """Test that get_existing_import_tags is generally correct

    This is the general parameterised test for the common case uses of
    target.get_existing_import_tags.

    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param PatchState patch_state: passed through to get_existing_import_tags
    :param repo_builder.Repo input_repo: input repository data
    :param list(str) expected: the names of the references that are expected to
        be returned, in order.
    """
    input_repo.write(repo.raw_repo)

    assert [
        ref.name for ref in
        target.get_existing_import_tags(repo, '1-1', 'importer', patch_state)
    ] == expected


def test_get_existing_import_tags_ordering(repo):
    """Test that get_existing_import_tags returns results in the correct order

    To maintain hash stability, the spec defines that multiple changelog
    parents must appear in the order that they were published. For this to
    work, get_existing_import_tags must return the tags in the correct order
    even if the underlying git repository tags appear in an arbitrary order.

    :param GitUbuntuRepository repo: fixture of a temporary repository to use
    """

    # Construct a synthetic git repository containing tags
    repo_builder.Repo(
        tags={
            'importer/import/1-1': repo_builder.Commit(),
            'importer/reimport/import/1-1/0': repo_builder.Commit(),
            'importer/reimport/import/1-1/1': repo_builder.Commit(),
        }
    ).write(repo.raw_repo)

    mock_get_all_reimport_tags_patch = patch.object(
        repo,
        'get_all_reimport_tags',
        autospec=True,
    )
    with mock_get_all_reimport_tags_patch as mock_get_all_reimport_tags:
        # Intentionally arrange for repo.get_all_reimport_tags to return the
        # expected result but in reverse order
        mock_get_all_reimport_tags.return_value = [
            repo.raw_repo.lookup_reference('refs/tags/%s' % name)
            for name in [
                'importer/reimport/import/1-1/1',
                'importer/reimport/import/1-1/0',
            ]
        ]

        # Call function under test
        tags = target.get_existing_import_tags(repo, '1-1', 'importer')

        # Check that our mock was called as expected
        mock_get_all_reimport_tags.assert_called_once_with(
            '1-1',
            'importer',
            PatchState.UNAPPLIED,
        )

        # Result tags should be in numeric order
        assert [ref.name for ref in tags] == [
            'refs/tags/importer/reimport/import/1-1/0',
            'refs/tags/importer/reimport/import/1-1/1',
        ]


@pytest.mark.parametrize(
    [
        'input_repo',
        'validation_repo_delta',
        'validation_repo_expected_identical_refs',
    ],
    [
        (
            repo_builder.Repo(),
            {
                'add_commits': [
                    repo_builder.Commit(name='import'),
                ],
                'update_tags': {
                    'importer/import/1-1': Placeholder('import'),
                },
            },
            [
                'refs/tags/importer/import/1-1',
            ],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit(name='import')],
                tags={'importer/import/1-1': Placeholder('import')},
            ),
            {
                'add_commits': [
                    repo_builder.Commit(name='reimport'),
                ],
                'update_tags': {
                    'importer/reimport/import/1-1/0': Placeholder('import'),
                    'importer/reimport/import/1-1/1': Placeholder('reimport'),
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
                commits=[
                    repo_builder.Commit(name='import'),
                    repo_builder.Commit(name='reimport1'),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/reimport/import/1-1/0': Placeholder('import'),
                    'importer/reimport/import/1-1/1': Placeholder('reimport1'),
                },
            ),
            {
                'add_commits': [
                    repo_builder.Commit(name='reimport2'),
                ],
                'update_tags': {
                    'importer/reimport/import/1-1/2': Placeholder('reimport2'),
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
def test_create_import_tag(
    repo,
    input_repo,
    validation_repo_delta,
    validation_repo_expected_identical_refs,
):
    """
    Unit test that create_import_tag creates the correct import tag

    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param repo_builder.Repo input_repo: input repository data
    :param dict validation_repo_delta: how to transform the input repository
        into a "validation repository", expressed as a dict to
        provide as **kwargs to gitubuntu.repo_builder.Repo.copy() against the
        input repository. The validation repository is then used for the
        purposes of comparison against the output repository.
    :param list(str) validation_repo_expected_identical_refs: refs that must be
        identical between the validation repository and the output repository
    """
    publish_commit = repo.raw_repo.get(
        repo_builder.Commit().write(repo.raw_repo)
    ).peel(pygit2.Commit)
    input_repo.write(repo.raw_repo)

    target.create_import_tag(repo, publish_commit, '1-1', 'importer')

    validation_repo = input_repo.copy(**validation_repo_delta)
    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=validation_repo,
        test_refs=validation_repo_expected_identical_refs,
    )


def test_create_import_tag_hash_stability_on_first_import(repo):
    """Created import tags should be hash stable on first import

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    """
    publish_commit = repo.raw_repo.get(
        repo_builder.Commit(
            author=pygit2.Signature(
                'Hash stability test author',
                'newauthor@example.com',
                1,
                2,
            ),
            committer=pygit2.Signature(
                'Hash stability test committer',
                'newcommitter@example.com',
                3,
                4,
            ),
        ).write(repo.raw_repo)
    ).peel(pygit2.Commit)
    target.create_import_tag(repo, publish_commit, '1-1', 'importer')
    import_ref = repo.raw_repo.lookup_reference(
        'refs/tags/importer/import/1-1',
    )
    import_tag = import_ref.peel(pygit2.Tag)
    assert import_tag.tagger.name == spec.SYNTHESIZED_COMMITTER_NAME
    assert import_tag.tagger.email == spec.SYNTHESIZED_COMMITTER_EMAIL
    assert import_tag.tagger.time == 3
    assert import_tag.tagger.offset == 4


def test_create_import_tag_hash_stability_on_reimport(repo):
    """Created import tags should be hash stable on reimport

    This includes both the /0 duplicate reimport tag of the original import tag
    as well as the /1 reimport tag being created.

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    """
    repo_builder.Repo(
        commits=[
            repo_builder.Commit(
                name='root',
                author=pygit2.Signature(
                    'Hash stability test author',
                    'author@example.com',
                    1,
                    2,
                ),
                committer=pygit2.Signature(
                    'Hash stability test committer',
                    'committer@example.com',
                    3,
                    4,
                ),
            ),
        ],
        tags={
            'importer/import/1-1': Placeholder('root'),
        },
        tagger=pygit2.Signature(
            'Hash stability test name',
            'stability@example.com',
            5,
            6,
        ),
    ).write(repo.raw_repo)
    publish_commit = repo.raw_repo.get(
        repo_builder.Commit(
            author=pygit2.Signature(
                'Hash stability test new commit author',
                'newauthor@example.com',
                7,
                8,
            ),
            committer=pygit2.Signature(
                'Hash stability test new commit committer',
                'newcommitter@example.com',
                9,
                10,
            ),
        ).write(repo.raw_repo)
    ).peel(pygit2.Commit)
    target.create_import_tag(repo, publish_commit, '1-1', 'importer')
    reimport_0_ref = repo.raw_repo.lookup_reference(
        'refs/tags/importer/reimport/import/1-1/0',
    )
    reimport_0_tag = reimport_0_ref.peel(pygit2.Tag)
    assert reimport_0_tag.tagger.name == 'Hash stability test name'
    assert reimport_0_tag.tagger.email == 'stability@example.com'
    assert reimport_0_tag.tagger.time == 5
    assert reimport_0_tag.tagger.offset == 6
    reimport_1_ref = repo.raw_repo.lookup_reference(
        'refs/tags/importer/reimport/import/1-1/1',
    )
    reimport_1_tag = reimport_1_ref.peel(pygit2.Tag)
    assert reimport_1_tag.tagger.name == spec.SYNTHESIZED_COMMITTER_NAME
    assert reimport_1_tag.tagger.email == spec.SYNTHESIZED_COMMITTER_EMAIL
    assert reimport_1_tag.tagger.time == 9
    assert reimport_1_tag.tagger.offset == 10


@pytest.mark.parametrize(
    [
        'input_repo',
        'validation_repo_delta',
        'validation_repo_expected_identical_refs',
    ],
    [
        (
            repo_builder.Repo(),
            {
                'add_commits': [repo_builder.Commit(name='import')],
                'update_tags': {'importer/applied/1-1': Placeholder('import')},
            },
            [
                'refs/tags/importer/applied/1-1',
            ],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit(name='import')],
                tags={'importer/applied/1-1': Placeholder('import')},
            ),
            {
                'add_commits': [repo_builder.Commit(name='reimport')],
                'update_tags': {
                    'importer/reimport/applied/1-1/0': Placeholder('import'),
                    'importer/reimport/applied/1-1/1': Placeholder('reimport'),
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
                commits=[
                    repo_builder.Commit(name='import'),
                    repo_builder.Commit(name='reimport1'),
                ],
                tags={
                    'importer/applied/1-1': Placeholder('import'),
                    'importer/reimport/applied/1-1/0': Placeholder('import'),
                    'importer/reimport/applied/1-1/1': Placeholder('reimport1'),
                },
            ),
            {
                'add_commits': [
                    repo_builder.Commit(name='reimport2')
                ],
                'update_tags': {
                    'importer/reimport/applied/1-1/2': Placeholder('reimport2'),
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
def test_create_applied_tag(
    repo,
    input_repo,
    validation_repo_delta,
    validation_repo_expected_identical_refs,
):
    """
    Unit test that create_applied_tag creates the correct import tag

    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param repo_builder.Repo input_repo: input repository data
    :param dict validation_repo_delta: how to transform the input repository
        into a "validation repository", expressed as a dict to
        provide as **kwargs to gitubuntu.repo_builder.Repo.copy() against the
        input repository. The validation repository is then used for the
        purposes of comparison against the output repository.
    :param list(str) validation_repo_expected_identical_refs: refs that must be
        identical between the validation repository and the output repository
    """
    publish_commit_str = str(
        repo.raw_repo.get(
            repo_builder.Commit().write(repo.raw_repo)
        ).peel(pygit2.Commit).id
    )

    input_repo.write(repo.raw_repo)

    target.create_applied_tag(repo, publish_commit_str, '1-1', 'importer')

    validation_repo = input_repo.copy(**validation_repo_delta)
    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=validation_repo,
        test_refs=validation_repo_expected_identical_refs,
    )


@pytest.mark.parametrize(
    [
        'input_repo',
        'parent_overrides',
        'changelog_versions',
        'patch_state',
        'expected_refs',
    ],
    [
        (
            repo_builder.Repo(),
            {},
            ['1-2', '1-1',],
            PatchState.UNAPPLIED,
            [],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='import')],
                tags={'importer/import/1-1': Placeholder('import')},
            ),
            {},
            ['1-2', '1-1'],
            PatchState.UNAPPLIED,
            ['refs/tags/importer/import/1-1'],
        ),
        (
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(name='reimport', mutate=1),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/reimport/import/1-1/0': Placeholder('import'),
                    'importer/reimport/import/1-1/1': Placeholder('reimport'),
                },
            ),
            {},
            ['1-2', '1-1'],
            PatchState.UNAPPLIED,
            [
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
            ],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='import')],
                tags={'importer/import/1-1': Placeholder('import')},
            ),
            {},
            ['1-3', '1-2', '1-1'],
            PatchState.UNAPPLIED,
            ['refs/tags/importer/import/1-1'],
        ),
        (
            repo_builder.Repo(),
            {},
            ['1-2', '1-1',],
            PatchState.APPLIED,
            [],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='applied')],
                tags={'importer/applied/1-1': Placeholder('applied')},
            ),
            {},
            ['1-2', '1-1'],
            PatchState.APPLIED,
            ['refs/tags/importer/applied/1-1'],
        ),
        (
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(name='reimport', mutate=1),
                ],
                tags={
                    'importer/applied/1-1': Placeholder('import'),
                    'importer/reimport/applied/1-1/0': Placeholder('import'),
                    'importer/reimport/applied/1-1/1': Placeholder('reimport'),
                },
            ),
            {},
            ['1-2', '1-1'],
            PatchState.APPLIED,
            [
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
            ],
        ),
        (
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='applied')],
                tags={'importer/applied/1-1': Placeholder('applied')},
            ),
            {},
            ['1-3', '1-2', '1-1'],
            PatchState.APPLIED,
            ['refs/tags/importer/applied/1-1'],
        ),
    ],
)
def test_get_changelog_parent_commits(
    repo,
    input_repo,
    parent_overrides,
    changelog_versions,
    patch_state,
    expected_refs,
):
    """Test that get_changelog_parent_commits is generally correct

    This is the general parameterised test for the common case uses of
    target.get_changelog_parent_commits.

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    :param repo_builder.Repo input_repo: the input repository data to use that
        will be populated into @repo before @repo is passed through to
        get_changelog_parent_commits
    :param dict parent_overrides: passed through to
        get_changelog_parent_commits.
    :param PatchState patch_state: passed through to
        get_changelog_parent_commits
    :param list(str) expected_refs: the expected return value of
        get_changelog_parent_commits expressed using a list of reference names.
        Since get_changelog_parent_commits returns a list of commit hash
        strings, the reference names will need to be dereferenced before
        comparison; this way the test parameters don't need to be opaque hash
        strings.
    """
    input_repo.write(repo.raw_repo)
    assert target.get_changelog_parent_commits(
        repo,
        'importer',
        parent_overrides,
        changelog_versions,
        patch_state,
    ) == ([
        str(repo.raw_repo.lookup_reference(expected_ref).peel(pygit2.Commit).id)
        for expected_ref in expected_refs
    ])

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


@pytest.mark.parametrize(
    [
        'input_repo',
        'published_spec',
        'expected_result',
    ],
    [
        (
            # Common case: upload tag has a changelog parent as an ancestor
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(
                        name='upload',
                        changelog_versions=['1-2', '1-1'],
                        parents=[Placeholder('import')],
                    ),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/upload/1-2': Placeholder('upload'),
                },
            ),
            {'changelog_versions': ['1-2', '1-1']},
            True,
        ),
        (
            # Upload tag is the first one, with no parents present
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(
                        name='upload',
                        version='1-2',
                    ),
                ],
                tags={
                    'importer/upload/1-2': Placeholder('upload'),
                },
            ),
            {'changelog_versions': ['1-2']},
            True,
        ),
        (
            # Upload tag mismatches published tree but is otherwise correct
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(
                        name='upload',
                        changelog_versions=['1-2', '1-1'],
                        parents=[Placeholder('import')],
                        mutate=True,
                    ),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/upload/1-2': Placeholder('upload'),
                },
            ),
            {'changelog_versions': ['1-2', '1-1']},
            target.RichHistoryTreeMismatch,
        ),
        (
            # Upload tag doesn't have a changelog parent as an ancestor but is
            # otherwise correct
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(
                        name='upload',
                        changelog_versions=['1-2', '1-1'],
                    ),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/upload/1-2': Placeholder('upload'),
                },
            ),
            {'changelog_versions': ['1-2', '1-1']},
            target.RichHistoryHasNoChangelogParentAncestor,
        ),
    ],
)
def test_validate_rich_history(
    repo,
    input_repo,
    published_spec,
    expected_result,
):
    """
    General test for validate_rich_history().

    This unit tests validate_rich_history() for various parameterized cases.
    Given an input repository and the specification of a Launchpad publication
    of a source package, we check that validate_rich_history() correctly
    accepts or rejects the rich history corresponding to the upload tag named
    'importer/upload/1-2'. It is assumed that the package being imported is
    always of version '1-2' for all parameter sets.

    Since the target function requires rich history, the case of there not
    being rich history does not need to be tested here, as it wouldn't be
    called in this case.

    validate_rich_history() is generic for all sourced rich history, not just
    rich history sourced from an upload tag. But since it is independent of how
    the rich history commit arrived, it is easiest to use upload tags to test
    it; this results in coverage for all sources.

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    :param repo_builder.Repo input_repo: input repository data
    :param dict published_spec: the package simulated being imported from the
        archive, specified as a dict to pass as **kwargs to
        repo_builder.Commit.from_spec()
    :param bool expected_result: the expected return value of, or exception
        raised by, the call to validate_rich_history()
    """
    input_repo.write(repo.raw_repo)

    upload_tag = repo.raw_repo.lookup_reference(
        'refs/tags/importer/upload/1-2',
    )
    upload_tree = upload_tag.peel(pygit2.Tree)

    published_commit_builder = repo_builder.Commit.from_spec(**published_spec)
    published_commit_oid = published_commit_builder.write(repo.raw_repo)
    published_tree = repo.raw_repo.get(published_commit_oid).peel(pygit2.Tree)

    changelog_parents = target.get_unapplied_import_parents(
        repo=repo,
        version='1-2',
        namespace='importer',
        parent_overrides={},
        unapplied_import_tree_hash=str(published_tree.id),
    )
    try:
        result = target.validate_rich_history(
            repo=repo,
            rich_history_commit=upload_tag.peel(),
            changelog_parents=changelog_parents,
            import_tree=published_tree,
        )
    except Exception as e:
        assert isinstance(e, expected_result)
    else:
        assert result == expected_result


def test_add_changelog_note_to_commit(repo):
    """add_changelog_note_to_commit should add the expected note"""
    repo_builder.Repo(
        commits=[
            repo_builder.Commit.from_spec(name='1-1'),
            repo_builder.Commit.from_spec(
                name='1-2',
                changelog_versions=['1-1', '1-2'],
                parents=[Placeholder('1-1')],
            ),
        ],
        tags={'1-1': Placeholder('1-1'), '1-2': Placeholder('1-2')},
    ).write(repo.raw_repo)

    parent_commit_ref = repo.raw_repo.lookup_reference('refs/tags/1-1')
    parent_commit = parent_commit_ref.peel(pygit2.Commit)

    child_commit_ref = repo.raw_repo.lookup_reference('refs/tags/1-2')
    child_commit = child_commit_ref.peel(pygit2.Commit)

    target.add_changelog_note_to_commit(
        repo=repo,
        namespace='importer',
        commit=child_commit,
        changelog_parents=[str(parent_commit.id)],
    )

    note = repo.raw_repo.lookup_note(
        str(child_commit.id),
        'refs/notes/importer/changelog',
    )
    assert note.message == "    * Test build from source_builder.\n"


def test_add_changelog_note_to_commit_utf8(repo):
    """A changelog file with non-UTF8 should have such characters substituted

    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    """
    test_utf8_error_changelog_path = os.path.join(
        pkg_resources.resource_filename('gitubuntu', 'changelog_tests'),
        'test_utf8_error',
    )
    with open(test_utf8_error_changelog_path, 'rb') as f:
        utf8_changelog_blob = f.read()

    # We only need an example child commit with a debian/changelog file since
    # this is the only file accessed by add_changelog_note_to_commit().
    # Further, the parent need only exist and can be empty.
    repo_builder.Repo(
        commits=[
            repo_builder.Commit(name='parent'),
            repo_builder.Commit(
                tree=repo_builder.Tree({'debian': repo_builder.Tree(
                    {'changelog': repo_builder.Blob(utf8_changelog_blob)}
                )}),
                name='child',
            )
        ],
        tags={'parent': Placeholder('parent'), 'child': Placeholder('child')},
    ).write(repo.raw_repo)

    parent_commit_ref = repo.raw_repo.lookup_reference('refs/tags/parent')
    parent_commit = parent_commit_ref.peel(pygit2.Commit)

    child_commit_ref = repo.raw_repo.lookup_reference('refs/tags/child')
    child_commit = child_commit_ref.peel(pygit2.Commit)

    target.add_changelog_note_to_commit(
        repo=repo,
        namespace='importer',
        commit=child_commit,
        changelog_parents=[str(parent_commit.id)],
    )
    note = repo.raw_repo.lookup_note(
        str(child_commit.id),
        'refs/notes/importer/changelog',
    )
    assert "Nicol\N{REPLACEMENT CHARACTER}s" in note.message


def test_double_changelog_note_add_does_not_fail(repo):
    """add_changelog_note_to_commit shouldn't fail if a note already exists"""
    repo_builder.Repo(
        commits=[
            repo_builder.Commit.from_spec(name='1-1'),
            repo_builder.Commit.from_spec(
                name='1-2',
                changelog_versions=['1-1', '1-2'],
                parents=[Placeholder('1-1')],
            ),
        ],
        tags={'1-1': Placeholder('1-1'), '1-2': Placeholder('1-2')},
    ).write(repo.raw_repo)

    parent_commit_ref = repo.raw_repo.lookup_reference('refs/tags/1-1')
    parent_commit = parent_commit_ref.peel(pygit2.Commit)

    child_commit_ref = repo.raw_repo.lookup_reference('refs/tags/1-2')
    child_commit = child_commit_ref.peel(pygit2.Commit)

    # The first call should create the note (tested elsewhere)
    target.add_changelog_note_to_commit(
        repo=repo,
        namespace='importer',
        commit=child_commit,
        changelog_parents=[str(parent_commit.id)],
    )

    # The second call should not fail even though the note already exists (as
    # created by the previous call)
    target.add_changelog_note_to_commit(
        repo=repo,
        namespace='importer',
        commit=child_commit,
        changelog_parents=[str(parent_commit.id)],
    )


def test_create_import_note(repo):
    """create_import_note() should create a note in the correct ref"""
    repo_builder.Repo(
        commits=[repo_builder.Commit(name='root')],
        tags={'root': repo_builder.Placeholder('root')},
    ).write(repo.raw_repo)
    ref = repo.raw_repo.lookup_reference('refs/tags/root')
    commit = ref.peel(pygit2.Commit)
    target.create_import_note(repo, commit, 'importer')
    note = repo.raw_repo.lookup_note(
        str(commit.id),
        'refs/notes/importer/importer',
    )
    assert gitubuntu.version.VERSION in note.message


def test_create_import_note_timestamp(repo):
    """create_import_note() should include the timestamp in the note"""
    repo_builder.Repo(
        commits=[repo_builder.Commit(name='root')],
        tags={'root': repo_builder.Placeholder('root')},
    ).write(repo.raw_repo)
    ref = repo.raw_repo.lookup_reference('refs/tags/root')
    commit = ref.peel(pygit2.Commit)
    timestamp = datetime.datetime(2020, 3, 2, tzinfo=datetime.timezone.utc)
    target.create_import_note(
        repo=repo,
        commit=commit,
        namespace='importer',
        timestamp=timestamp,
    )
    note = repo.raw_repo.lookup_note(
        str(commit.id),
        'refs/notes/importer/importer',
    )
    assert 'at 2020-03-02' in note.message


def test_import_creates_import_note(repo):
    """When an import runs, the note should appear in the correct ref"""
    with source_builder.Source() as dsc_pathname:
        target.import_unapplied_dsc(
            repo=repo,
            version='1-1',
            namespace='importer',
            dist='ubuntu',
            dsc_pathname=dsc_pathname,
            head_name='ubuntu/focal',
            skip_orig=True,
            parent_overrides={},
        )

    ref = repo.raw_repo.lookup_reference('refs/tags/importer/import/1-1')
    commit = ref.peel(pygit2.Commit)
    note = repo.raw_repo.lookup_note(
        str(commit.id),
        'refs/notes/importer/importer',
    )
    assert gitubuntu.version.VERSION in note.message


def patch_get_commit_environment(repo):
    """Patch a repository to use constant metadata

    :param GitUbuntuRepository repo: the repository whose behaviour will be
        patched.
    :rtype: contextmanager
    :returns: a context manager that, when entered, will cause the repository
        object to use constant metadata for created commits when metadata is
        looked up against a treeish.
    """
    return patch.object(
        repo,
        'get_commit_environment',
        return_value={
            'GIT_AUTHOR_NAME':'Test Builder',
            'GIT_AUTHOR_EMAIL':'test@example.com',
            'GIT_AUTHOR_DATE':'1970-01-01T00:00:00Z',
            'GIT_COMMITTER_NAME':'Test Builder',
            'GIT_COMMITTER_EMAIL':'test@example.com',
            'GIT_COMMITTER_DATE':'1970-01-01T00:00:00Z',
        },
    )


def MockSPI(dsc_path, version):
    """Construct a Mock SourcePackageInformation object

    In the following test cases we often need a Mock object with sufficient
    property information to enable an import. This function constructs such an
    object.

    :param str dsc_path: the path to a dsc file. This will be returned by the
        dsc_pathname attribute.
    :param str version: the package version string. This will be returned by
        the version attribute.
    :rtype: Mock
    :returns: a Mock object ready to use
    """
    spi = Mock()
    spi.dsc_pathname = dsc_path
    spi.distribution_name = 'Ubuntu'
    spi.version = version
    spi.date_created = datetime.datetime(
        1970,
        1,
        1,
        tzinfo=datetime.timezone.utc,
    )
    head_name = Mock(name='head_name')
    head_name.return_value = 'importer/ubuntu/trusty'
    spi.head_name = head_name
    applied_head_name = Mock(name='applied_head_name')
    applied_head_name.return_value = 'importer/applied/ubuntu/trusty'
    spi.applied_head_name = applied_head_name
    return spi


@patch('gitubuntu.importer.get_import_tag_msg')
@patch('gitubuntu.importer.get_import_commit_msg')
def test_import_unapplied_spi_quilt_patches(
    get_import_commit_msg_mock,
    get_import_tag_msg_mock,
    repo,
):
    """Test that a package with quilt patches is imported with correct
    unapplied refs

    :param unittest.mock.Mock get_import_commit_msg_mock: mock of the function
        that determines the commit message to use for a given import
    :param unittest.mock.Mock get_import_tag_msg_mock: mock of the function
        that determines the tag message to use for a given import
    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    """
    # Match the repo_builder objects
    get_import_tag_msg_mock.return_value = 'Test tag'
    get_import_commit_msg_mock.return_value = b'Test commit'

    publish_spec = source_builder.SourceSpec(has_patches=True)

    input_repo = repo_builder.Repo()
    input_repo.write(repo.raw_repo)
    expected_result = repo_builder.Repo(
        commits=[
            repo_builder.Commit(
                tree=repo_builder.SourceTree(
                    source_builder.Source(publish_spec)
                ),
                name='publish'
            ),
        ],
        tags={'importer/import/1-1': Placeholder('publish')},
        branches={'importer/ubuntu/trusty': Placeholder('publish')},
    )

    with source_builder.Source(publish_spec) as dsc_path:
        # import_unapplied_spi currently assumes it is called from the
        # repository directory (pristine-tar and other commands rely on
        # this)
        target.import_unapplied_spi(
            repo=repo,
            spi=MockSPI(dsc_path, publish_spec.version),
            namespace='importer',
            skip_orig=False,
            parent_overrides={},
        )

    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=expected_result,
        test_refs=[
            'refs/heads/importer/ubuntu/trusty',
            'refs/tags/importer/import/1-1',
        ],
    )


@pytest.mark.parametrize(
    [
        'input_repo',
        'changelog_versions',
        'validation_repo_delta',
        'validation_repo_expected_identical_refs',
    ],
    [
        pytest.param(
            repo_builder.Repo(),
            ['1-1'],
            {
                'add_commits': [
                    repo_builder.Commit.from_spec(name='publish'),
                ],
                'update_tags': {'importer/import/1-1': Placeholder('publish')},
            },
            [
                'refs/tags/importer/import/1-1',
            ]
        ),
        pytest.param(
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='import')],
                tags={'importer/import/1-1': Placeholder('import')},
            ),
            ['1-2', '1-1'],
            {
                'add_commits': [
                    repo_builder.Commit.from_spec(
                        name='publish',
                        parents=[Placeholder('import')],
                        changelog_versions=['1-2', '1-1'],
                    ),
                ],
                'update_tags': {'importer/import/1-2': Placeholder('publish')},
            },
            [
                'refs/tags/importer/import/1-1',
                'refs/tags/importer/import/1-2',
            ],
        ),
        pytest.param(
            repo_builder.Repo(
                commits=[repo_builder.Commit.from_spec(name='import')],
                tags={'importer/import/1-1': Placeholder('import')},
            ),
            ['1-3', '1-2', '1-1'],
            {
                'add_commits': [
                    repo_builder.Commit.from_spec(
                        parents=[Placeholder('import')],
                        name='publish',
                        changelog_versions=['1-3', '1-2', '1-1'],
                    ),
                ],
                'update_tags': {'importer/import/1-3': Placeholder('publish')},
            },
            [
                'refs/tags/importer/import/1-1',
                'refs/tags/importer/import/1-3',
            ],
        ),
        (
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(name='import'),
                    repo_builder.Commit.from_spec(
                        name='reimport',
                        mutate='Reimport tag contents',
                    ),
                ],
                tags={
                    'importer/import/1-1': Placeholder('import'),
                    'importer/reimport/import/1-1/0': Placeholder('import'),
                    'importer/reimport/import/1-1/1': Placeholder('reimport'),
                },
            ),
            ['1-2', '1-1'],
            {
                'add_commits': [
                    repo_builder.Commit.from_spec(
                        parents=[
                            Placeholder('import'),
                            Placeholder('reimport'),
                        ],
                        name='publish',
                        changelog_versions=['1-2', '1-1'],
                    ),
                ],
                'update_tags': {'importer/import/1-2': Placeholder('publish')},
            },
            [
                'refs/tags/importer/import/1-1',
                'refs/tags/importer/reimport/import/1-1/0',
                'refs/tags/importer/reimport/import/1-1/1',
                'refs/tags/importer/import/1-2',
            ],
        ),
    ]
)
@patch('gitubuntu.importer.get_import_tag_msg')
@patch('gitubuntu.importer.get_import_commit_msg')
def test_import_unapplied_spi_parenting(
    get_import_commit_msg_mock,
    get_import_tag_msg_mock,
    repo,
    input_repo,
    changelog_versions,
    validation_repo_delta,
    validation_repo_expected_identical_refs,
):
    """Test that unapplied import commits have the correct parents

    :param unittest.mock.Mock get_import_commit_msg_mock: mock of the function
        that determines the commit message to use for a given import
    :param unittest.mock.Mock get_import_tag_msg_mock: mock of the function
        that determines the tag message to use for a given import
    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param repo_builder.Repo input_repo: input repository data
    :param list(str) changelog_versions: the versions in the changelog of a
        fake package to test import
    :param dict validation_repo_delta: how to transform the input
        repository into a "validation repository", expressed as a dict to
        provide as **kwargs to gitubuntu.repo_builder.Repo.copy() against the
        input repository. The validation repository is then used for the
        purposes of comparison against the output repository.
    :param list(str) validation_repo_expected_identical_refs: refs that must be
        identical between the validation repository and the output repository

    Verify that if an import of a package is made into input_repo where the
    package being imported has the given changelog_versions, then the output
    repository has commits with the parents we expect. This is tested by
    comparing specific output references against the validation repository.
    """

    # Match the repo_builder objects
    get_import_tag_msg_mock.return_value = 'Test tag'
    get_import_commit_msg_mock.return_value = b'Test commit'

    input_repo.write(repo.raw_repo)

    publish_spec = source_builder.SourceSpec(
        changelog_versions=changelog_versions,
    )

    with source_builder.Source(publish_spec) as dsc_path:
        # import_unapplied_spi currently assumes it is called from the
        # repository directory (pristine-tar and other commands rely on
        # this)
        target.import_unapplied_spi(
            repo=repo,
            spi=MockSPI(dsc_path, publish_spec.version),
            namespace='importer',
            skip_orig=False,
            parent_overrides={},
        )

    # we would like to check the commit hashes, but we cannot
    # currently, as the commit messages are specific to the importer
    # and not codified
    validation_repo = input_repo.copy(**validation_repo_delta)
    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=validation_repo,
        test_refs=validation_repo_expected_identical_refs,
    )


@patch('gitubuntu.importer.get_import_tag_msg')
@patch('gitubuntu.importer.get_import_commit_msg')
def test_import_unapplied_spi_parent_override(
    get_import_commit_msg_mock,
    get_import_tag_msg_mock,
    repo,
):
    """Test import_unapplied_spi() parent_override functionality

    Test that if parent_overrides is used in the import_unapplied_spi call then
    the resulting commit correctly uses the overridden parents specified.

    :param unittest.mock.Mock get_import_commit_msg_mock: mock of the function
        that determines the commit message to use for a given import
    :param unittest.mock.Mock get_import_tag_msg_mock: mock of the function
        that determines the tag message to use for a given import
    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param repo_builder.Repo input_repo: input repository data
    """
    # Match the repo_builder objects
    get_import_tag_msg_mock.return_value = 'Test tag'
    get_import_commit_msg_mock.return_value = b'Test commit'

    input_repo = repo_builder.Repo(
        commits=[
            repo_builder.Commit.from_spec(name='import1-1', version='1-1'),
            repo_builder.Commit.from_spec(name='import1-2', version='1-2'),
        ],
        tags={
            'importer/import/1-1': Placeholder('import1-1'),
            'importer/import/1-2': Placeholder('import1-2'),
        },
    )
    input_repo.write(repo.raw_repo)

    publish_spec = source_builder.SourceSpec(
        changelog_versions=['2-1', '1-1'],
    )

    with source_builder.Source(publish_spec) as dsc_path:
        # import_unapplied_spi currently assumes it is called from the
        # repository directory (pristine-tar and other commands rely on
        # this)
        target.import_unapplied_spi(
            repo=repo,
            spi=MockSPI(dsc_path, publish_spec.version),
            namespace='importer',
            skip_orig=False,
            parent_overrides={'2-1': {'changelog_parent': '1-2'}},
        )

    validation_repo = input_repo.copy(
        add_commits=[
            repo_builder.Commit.from_spec(
                parents=[Placeholder('import1-2')],
                name='publish',
                changelog_versions=['2-1', '1-1'],
            ),
        ],
        update_tags={
            'importer/import/2-1': Placeholder('publish'),
        },
    )
    validation_repo_expected_identical_refs = [
        'refs/tags/importer/import/1-1',
        'refs/tags/importer/import/1-2',
        'refs/tags/importer/import/2-1',
    ]
    assert repo_comparator.equals(
        repoA=repo.raw_repo,
        repoB=validation_repo,
        test_refs=validation_repo_expected_identical_refs,
    )


def test_import_unapplied_spi_parent_override_failure(repo):
    """
    Test override_parents ParentOverrideError raise

    When a parent override is specified but the specified version doesn't have
    an import tag, an exception should be raised.

    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    """
    repo_builder.Repo(
        commits=[repo_builder.Commit.from_spec(name='import1-1')],
        tags={'importer/import/1-1': Placeholder('import1-1')},
    ).write(repo.raw_repo)

    with pytest.raises(target.ParentOverrideError):
        target.override_parents(
            parent_overrides={'2-1': {'changelog_parent': '1-2'}},
            repo=repo,
            version='2-1',
            namespace='importer',
        )


@pytest.mark.parametrize(
    'input_repo, expected_ancestor_commits, expected_parent_commits', [
        # In general, these tests do not set applied commit parents in the
        # input repository since we have no mechanism to do that correctly, but
        # this doesn't matter for the purposes of these tests.

        # if only one import tag exists, then it is the parent
        pytest.param(
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(
                        name='unapplied1',
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        parents=[Placeholder('unapplied1')],
                        name='unapplied2',
                        changelog_versions=['1-2', '1-1'],
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        name='applied1',
                        patches_applied=True,
                    ),
                ],
                # no branches: technically not possible but branches are not
                # relevant to the test
                branches={},
                tags={
                    'importer/import/1-1': Placeholder('unapplied1'),
                    'importer/import/1-2': Placeholder('unapplied2'),
                    'importer/applied/1-1': Placeholder('applied1'),
                },
            ),
            ['refs/tags/importer/import/1-2'],
            ['refs/tags/importer/applied/1-1'],
        ),

        # if multiple import tags exist, then do they all end up as parents?
        pytest.param(
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(
                        name='unapplied1',
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        parents=[Placeholder('unapplied1')],
                        name='unapplied2',
                        changelog_versions=['1-2', '1-1'],
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        parents=[Placeholder('unapplied1')],
                        name='unapplied2reimport',
                        changelog_versions=['1-2', '1-1'],
                        has_patches=True,
                        mutate='reimport tag',
                    ),
                    repo_builder.Commit.from_spec(
                        name='applied1',
                        patches_applied=True,
                    ),
                ],
                # no branches: technically not possible but branches are not
                # relevant to the test
                branches={},
                tags={
                    'importer/import/1-1':
                        Placeholder('unapplied1'),
                    'importer/import/1-2':
                        Placeholder('unapplied2'),
                    'importer/reimport/import/1-2/0':
                        Placeholder('unapplied2'),
                    'importer/reimport/import/1-2/1':
                        Placeholder('unapplied2reimport'),
                    'importer/applied/1-1':
                        Placeholder('applied1'),
                },
            ),
            [
                'refs/tags/importer/reimport/import/1-2/0',
                'refs/tags/importer/reimport/import/1-2/1',
            ],
            [
                'refs/tags/importer/applied/1-1',
            ],
            marks=pytest.mark.xfail(reason='LP: #1755247'),
        ),

        # do we correctly create a reimport tag because a different import
        # already exists?
        pytest.param(
            repo_builder.Repo(
                commits=[
                    repo_builder.Commit.from_spec(
                        name='unapplied1',
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        name='unapplied1_reimport',
                        has_patches=True,
                        mutate='reimport contents',
                    ),
                    repo_builder.Commit.from_spec(
                        parents=[Placeholder('unapplied1')],
                        name='unapplied2',
                        changelog_versions=['1-2', '1-1'],
                        has_patches=True,
                    ),
                    repo_builder.Commit.from_spec(
                        name='applied1',
                        patches_applied=True,
                    ),
                    repo_builder.Commit.from_spec(
                        name='applied1_reimport',
                        patches_applied=True,
                        mutate='reimport contents',
                    ),
                ],
                # no branches: technically not possible but branches are not
                # relevant to the test
                branches={},
                tags={
                    'importer/import/1-1':
                        Placeholder('unapplied1'),
                    'importer/reimport/import/1-1/0':
                        Placeholder('unapplied1'),
                    'importer/reimport/import/1-1/1':
                        Placeholder('unapplied1_reimport'),
                    'importer/import/1-2':
                        Placeholder('unapplied2'),
                    'importer/applied/1-1':
                        Placeholder('applied1'),
                    'importer/reimport/applied/1-1/0':
                        Placeholder('applied1'),
                    'importer/reimport/applied/1-1/1':
                        Placeholder('applied1_reimport'),
                },
            ),
            [
                'refs/tags/importer/reimport/import/1-2/0',
                'refs/tags/importer/reimport/import/1-2/1',
            ],
            [
                'refs/tags/importer/reimport/applied/1-1/0',
                'refs/tags/importer/reimport/applied/1-1/1',
            ],
            marks=pytest.mark.xfail(reason='LP: #1755247'),
        ),
    ],
)
@patch('gitubuntu.importer.get_import_tag_msg')
@patch('gitubuntu.importer.get_import_commit_msg')
def test_import_applied_spi_parenting(
    get_import_commit_msg_mock,
    get_import_tag_msg_mock,
    repo,
    input_repo,
    expected_ancestor_commits,
    expected_parent_commits,
):
    """Test that applied import commits have the right parents

    :param unittest.mock.Mock get_import_commit_msg_mock: mock of the function
        that determines the commit message to use for a given import
    :param unittest.mock.Mock get_import_tag_msg_mock: mock of the function
        that determines the tag message to use for a given import
    :param repo gitubuntu.git_repository.GitUbuntuRepository: fixture to hold a
        temporary output repository
    :param repo_builder.Repo input_repo: input repository data
    :param list(str) expected_ancestor_commits: list of commit-ish strings that
        must be ancestors of the 'applied/1-2' tag following the applied import
    :param list(str) expected_parent_commits: list of commit-ish strings that
        must be parents of the 'applied/1-2' tag following the applied import.

    A fake package with version '1-2' that has a changelog parent of '1-1' is
    imported on top of the provided input_repo. The test fails if any
    of the expected_ancestor_commits or expected_parent_commits are not
    present.

    This test is ugly because we do not yet have a programmatic way
    to get the interstitial commits of the patch applications.
    """
    # Match the repo_builder objects
    get_import_tag_msg_mock.return_value = 'Test tag'
    get_import_commit_msg_mock.return_value = b'Test commit'

    input_repo.write(repo.raw_repo)

    publish_spec = source_builder.SourceSpec(
        changelog_versions=['1-2', '1-1'],
        has_patches=True,
    )

    with source_builder.Source(publish_spec) as dsc_path:
        target.import_applied_spi(
            repo=repo,
            spi=MockSPI(dsc_path, publish_spec.version),
            namespace='importer',
            allow_applied_failures=False,
            parent_overrides={},
        )

    applied_tag = repo.raw_repo.lookup_reference(
        'refs/tags/importer/applied/1-2',
    )
    applied_commit = applied_tag.peel(pygit2.Commit)
    applied_commit_parents = applied_commit.parents

    # convert refs to commits
    expected_ancestor_commit_hashes = [
        str(
            repo.raw_repo.lookup_reference(
                expected_ancestor
            ).peel(pygit2.Commit).id
        )
        for expected_ancestor in expected_ancestor_commits
    ]
    expected_parent_commit_hashes = [
        str(
            repo.raw_repo.lookup_reference(
                expected_parent
            ).peel(pygit2.Commit).id
        )
        for expected_parent in expected_parent_commits
    ]

    missing_ancestor_commit_hashes = []
    for ancestor_commit_hash in expected_ancestor_commit_hashes:
        # We use merge_base as an ancestry test. If a merge base against an
        # expected ancestor isn't the expected ancestor itself, then it isn't
        # an ancestor.
        merge_base = repo.raw_repo.merge_base(
            repo.raw_repo.get(ancestor_commit_hash).id,
            applied_commit.id,
        )
        if str(
            repo.raw_repo.get(merge_base).peel(pygit2.Commit).id
        ) != ancestor_commit_hash:
            missing_ancestor_commit_hashes.append(ancestor_commit_hash)

    missing_parent_commit_hashes = []
    for parent_commit_hash in expected_parent_commit_hashes:
        for parent in applied_commit_parents:
            if str(parent.id) == parent_commit_hash:
                break
        else:
            missing_parent_commit_hashes.append(parent_commit_hash)

    assert (
        not missing_ancestor_commit_hashes and
        not missing_parent_commit_hashes
    )


def test_parse_changelog_date_overrides_none():
    """parse_changelog_date_overrides returns empty on path that is None

    """
    result = frozenset(target.parse_changelog_date_overrides(None, None))
    assert result == frozenset()


def test_parse_changelog_date_overrides(tmpdir):
    """parse_changelog_date_overrides parses a standard file correctly

    :param py.path tmpdir: the pytest standard tmpdir fixture.
    """
    test_file_path = tmpdir.join('test_changelog_date_override_file')
    test_file_path.write('''# a test comment
# deliberately include some whitespace in the next line
 package1 1.1 
package2 1.2
package1 1.3
''')
    result = frozenset(
        target.parse_changelog_date_overrides(test_file_path, 'package1')
    )
    assert result == frozenset({'1.1', '1.3'})


@pytest.mark.parametrize(['override', 'input_string', 'expected_result'], [
    # Standard date that should parse and be used
    (False, 'Fri, 2 Feb 1971 12:34:56 +0100', (1971, 2, 2, 11, 34, 56, 60)),
    # Deliberately illegal date that cannot be parsed
    (True, 'Failday, 30 Feb 1971 99:99:99 +9999', (1972, 3, 3, 12, 45, 57, 0)),
])
def test_authorship_date(repo, override, input_string, expected_result):
    """Synthesized commit should use changelog or override when provided

    A synthesized commit should use the date of the changelog entry in the
    usual case, or commit_date when an override is requested.

    :param GitUbuntuRepository repo: fixture providing a temporary
        GitUbuntuRepository instance to use
    :param bool override: whether a changelog date override should be requested
        from import_unapplied_dsc()
    :param str input_string: the timestamp part of the changelog entry to use
    :param tuple expected_result: the expected author date of the synthesized
        commit, specified as six parameters to datetime.datetime() followed by
        the expected tz offset in minutes.
    """
    spec = source_builder.SourceSpec(changelog_date=input_string)
    with source_builder.Source(spec) as dsc_pathname:
        target.import_unapplied_dsc(
            repo=repo,
            version='1-1',
            namespace='importer',
            dist='ubuntu',
            dsc_pathname=dsc_pathname,
            head_name='ubuntu/focal',
            skip_orig=True,
            parent_overrides={},
            commit_date=datetime.datetime(
                1972,
                3,
                3,
                12,
                45,
                57,
                tzinfo=datetime.timezone.utc,
            ),
            changelog_date_overrides=(
                frozenset({'1-1'}) if override else frozenset()
            ),
        )
    import_ref = repo.raw_repo.lookup_reference(
        'refs/tags/importer/import/1-1',
    )
    commit = import_ref.peel(pygit2.Commit)
    assert commit.author.time == int(
        datetime.datetime(
            *expected_result[:6],
            tzinfo=datetime.timezone.utc,
        ).timestamp()
    )
    assert commit.author.offset == expected_result[6]
