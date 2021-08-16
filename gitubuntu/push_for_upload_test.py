import sys
import unittest.mock

import pygit2
import pytest

from gitubuntu.git_repository import GitUbuntuRepository
from gitubuntu.repo_builder import Commit, Placeholder, Repo
from gitubuntu.test_fixtures import repo

import gitubuntu.push_for_upload as target


@pytest.fixture
def populated_repo(repo):
    """A pytest fixture that provides a GitUbuntuRepository populated with
    suitable data for the purposes of the tests in this module"""
    Repo(
        commits=[
            Commit(name='master', message='master'),
            Commit(name='other', message='other'),
        ],
        branches={
            'master': Placeholder('master'),
            'other': Placeholder('other'),
        },
    ).write(repo.raw_repo)
    yield repo


def test_main_with_branch(populated_repo):
    """Pushes and outputs correct fields when a branch name is specified

    :param GitUbuntuRepository populated:repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo

    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )

    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.main(repo=repo, remote='testremote', branch='other')
        mock_run.assert_called_once_with(
            [
                'push',
                'testremote',
                'refs/heads/other:refs/heads/other',
            ],
            stdout=unittest.mock.ANY,
            stderr=None,
        )

    other_ref = repo.raw_repo.lookup_reference('refs/heads/other')
    commit_hash = other_ref.peel(pygit2.Commit).id
    expected_result = (
        '--changes-option=-DVcs-Git=https://git.launchpad.net/test'
            ' --changes-option=-DVcs-Git-Ref=refs/heads/other'
            f' --changes-option=-DVcs-Git-Commit={commit_hash!s}'
    )
    assert result == expected_result


def test_main_without_branch(populated_repo):
    """Pushes and outputs correct fields when no branch is specified

    :param GitUbuntuRepository populated:repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo

    repo.raw_repo.checkout('refs/heads/other')
    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )

    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.main(repo=repo, remote='testremote')
        mock_run.assert_called_once_with(
            [
                'push',
                'testremote',
                'refs/heads/other:refs/heads/other',
            ],
            stdout=unittest.mock.ANY,
            stderr=None,
        )

    other_ref = repo.raw_repo.lookup_reference('refs/heads/other')
    commit_hash = other_ref.peel(pygit2.Commit).id
    expected_result = (
        '--changes-option=-DVcs-Git=https://git.launchpad.net/test'
            ' --changes-option=-DVcs-Git-Ref=refs/heads/other'
            f' --changes-option=-DVcs-Git-Commit={commit_hash!s}'
    )
    assert result == expected_result


def test_main_without_remote(populated_repo):
    """Pushes and outputs correct fields when no remote is specified

    :param GitUbuntuRepository populated:repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.config['gitubuntu.lpuser'] = 'testuser'

    # Reload GitUbuntuRepository so that lp_user gets read again
    repo = GitUbuntuRepository(repo.raw_repo.workdir)

    repo.raw_repo.remotes.create('testuser', 'https://git.launchpad.net/~test')
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.main(repo=repo)
        mock_run.assert_called_once_with(
            [
                'push',
                'testuser',
                'refs/heads/master:refs/heads/master',
            ],
            stdout=unittest.mock.ANY,
            stderr=None,
        )

    master_ref = repo.raw_repo.lookup_reference('refs/heads/master')
    commit_hash = master_ref.peel(pygit2.Commit).id
    expected_result = (
        '--changes-option=-DVcs-Git=https://git.launchpad.net/~test'
            ' --changes-option=-DVcs-Git-Ref=refs/heads/master'
            f' --changes-option=-DVcs-Git-Commit={commit_hash!s}'
    )
    assert result == expected_result


def test_main_different_output_format(populated_repo):
    """Output varies correctly according to output_format

    If we override output_format in a call to target.main(), then the result
    should represent the format we specified.

    :param GitUbuntuRepository populated:repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.main(
            repo=repo,
            remote='testremote',
            branch='other',
            output_format='{url} {ref} {commit}',
        )
    other_ref = repo.raw_repo.lookup_reference('refs/heads/other')
    commit_hash = other_ref.peel(pygit2.Commit).id
    expected_result = (
        f'https://git.launchpad.net/test refs/heads/other {commit_hash!s}'
    )
    assert result == expected_result


def test_main_stdout(populated_repo):
    """git push output is written to the terminal

    The user expects to see the output of "git push" on the terminal. However,
    we cannot output to stdout, since that is to be captured for use in command
    line arguments to dpkg-buildpackage or a similar command. So stdout output
    from git must go to stderr, and stderr output must not have been adjusted.

    :param GitUbuntuRepository populated:repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.main(
            repo=repo,
            remote='testremote',
            branch='other',
        )
    assert mock_run.call_args.kwargs['stdout'] is sys.stderr
    assert mock_run.call_args.kwargs['stderr'] is None
