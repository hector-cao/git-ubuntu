import os

import pygit2
import pytest

from gitubuntu.repo_builder import Blob, Commit, Placeholder, Repo, Tree
import gitubuntu.spec as spec
from gitubuntu.test_fixtures import repo, repo_factory

import gitubuntu.rich_history as target


def test_rich_history_preservation(tmpdir, repo_factory):
    """An export followed by an import should preserve rich history

    Given a minimal repository that should be able to have upload tags be
    exported, when we import the export result into a similar repository with a
    subtly different upload tag in which the rich history should still apply,
    the result should be a correctly reconstructed upload tag.

    :param py.path tmpdir: the pytest standard tmpdir fixture.
    :param repo_factory: our standard repo_factory fixture.
    """
    source_repo = next(repo_factory)
    dest_repo = next(repo_factory)

    Repo(
        commits=[
            Commit(
                name='1',
                tree=Tree({
                    'a': Blob(b'a'),
                }),
            ),
            Commit(
                name='2',
                parents=[Placeholder('1')],
                tree=Tree({
                    'a': Blob(b'ab'),
                }),
            ),
            Commit(
                name='3',
                parents=[Placeholder('2')],
                tree=Tree({
                    'a': Blob(b'abc'),
                }),
            ),
        ],
        tags={
            'importer/import/1': Placeholder('1'),
            'importer/upload/2': Placeholder('3'),
        }
    ).write(source_repo.raw_repo)
    target.export_all(source_repo, str(tmpdir))
    Repo(
        commits=[
            Commit(
                name='1',
                tree=Tree({
                    'a': Blob(b'a'),
                    'b': Blob(b'b'),
                }),
            )
        ],
        tags={'importer/import/1': Placeholder('1')},
    ).write(dest_repo.raw_repo)
    target.import_single(dest_repo, tmpdir, '2')
    new_tag = dest_repo.raw_repo.lookup_reference(
        'refs/tags/importer/upload/2',
    ).peel(pygit2.Tag)
    assert new_tag.tagger.name == spec.SYNTHESIZED_COMMITTER_NAME
    assert new_tag.tagger.email == spec.SYNTHESIZED_COMMITTER_EMAIL
    new_commit = new_tag.peel(pygit2.Commit)
    assert new_commit.committer.name == spec.SYNTHESIZED_COMMITTER_NAME
    assert new_commit.committer.email == spec.SYNTHESIZED_COMMITTER_EMAIL
    new_tree = new_commit.peel(pygit2.Tree)
    assert dest_repo.raw_repo.get(new_tree['a'].id).data == b'abc'
    assert dest_repo.raw_repo.get(new_tree['b'].id).data == b'b'


def test_rich_history_preservation_multiple_parents(tmpdir, repo):
    """An export of rich history should omit multiple parent cases

    If an upload tag leads to multiple parents before we reach an import tag,
    it should be excluded from the export as this type of upload tag is not
    supported for rich history preservation. This test also serves to verify
    code paths that handle the MultipleParentError exception in the export
    code.

    :param py.path tmpdir: the pytest standard tmpdir fixture.
    :param repo_factory: our standard repo_factory fixture.
    """
    Repo(
        commits=[
            Commit(name='1', message='a'),
            Commit(name='2', message='b'),
            Commit(name='child', parents=[Placeholder('1'), Placeholder('2')]),
        ],
        tags={
            'importer/import/1': Placeholder('1'),
            'importer/upload/2': Placeholder('child'),
        }
    ).write(repo.raw_repo)
    upload_tag = repo.raw_repo.lookup_reference('refs/tags/importer/upload/2')
    target.export_all(repo, str(tmpdir))
    assert not os.path.exists(tmpdir.join('2.base'))


def test_rich_history_preservation_no_parents(tmpdir, repo):
    """An export of rich history should omit no parent cases

    If an upload tag leads to no parents before we reach an import tag,
    it should be excluded from the export as this type of upload tag is not
    supported for rich history preservation. This test also serves to verify
    code paths that handle the NoParentError exception in the export
    code.

    :param py.path tmpdir: the pytest standard tmpdir fixture.
    :param repo: our standard repo fixture.
    """
    Repo(
        commits=[
            Commit(name='1', message='a'),
            Commit(name='2', message='b'),
        ],
        tags={
            'importer/import/1': Placeholder('1'),
            'importer/upload/2': Placeholder('2'),
        }
    ).write(repo.raw_repo)
    upload_tag = repo.raw_repo.lookup_reference('refs/tags/importer/upload/2')
    target.export_all(repo, str(tmpdir))
    assert not os.path.exists(tmpdir.join('2.base'))


def test_rich_history_import_no_base(tmpdir, repo):
    """An import of rich history with a missing base should fail

    If a rich history export uses a base that doesn't exist in the target
    repository for rich history import, a BaseNotFoundError exception should be
    raised.

    :param py.path tmpdir: the pytest standard tmpdir fixture.
    :param repo: our standard repo fixture.
    """
    tmpdir.join('2.base').write("1\n")
    with pytest.raises(target.BaseNotFoundError):
        target.import_single(repo, str(tmpdir), '2')
