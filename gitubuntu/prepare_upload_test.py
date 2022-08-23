import sys
import unittest.mock

import pygit2
import pytest

from gitubuntu.git_repository import GitUbuntuRepository
from gitubuntu.repo_builder import Commit, Placeholder, Repo
from gitubuntu.test_fixtures import repo

import gitubuntu.prepare_upload as target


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


def test_push_with_branch(populated_repo):
    """Pushes and outputs correct fields when a branch name is specified

    :param GitUbuntuRepository populated_repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo

    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )

    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.push(repo=repo, remote='testremote', branch='other')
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
    expected_result = {
        'Vcs-Git': 'https://git.launchpad.net/test',
        'Vcs-Git-Ref': 'refs/heads/other',
        'Vcs-Git-Commit': str(commit_hash),
    }
    assert result == expected_result


def test_push_without_branch(populated_repo):
    """Pushes and outputs correct fields when no branch is specified

    :param GitUbuntuRepository populated_repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo

    repo.raw_repo.checkout('refs/heads/other')
    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )

    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.push(repo=repo, remote='testremote')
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
    expected_result = {
        'Vcs-Git': 'https://git.launchpad.net/test',
        'Vcs-Git-Ref': 'refs/heads/other',
        'Vcs-Git-Commit': str(commit_hash),
    }
    assert result == expected_result


def test_push_without_remote(populated_repo):
    """Pushes and outputs correct fields when no remote is specified

    :param GitUbuntuRepository populated_repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.config['gitubuntu.lpuser'] = 'testuser'

    # Reload GitUbuntuRepository so that lp_user gets read again
    repo = GitUbuntuRepository(repo.raw_repo.workdir)

    repo.raw_repo.remotes.create('testuser', 'https://git.launchpad.net/~test')
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.push(repo=repo)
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
    expected_result = {
        'Vcs-Git': 'https://git.launchpad.net/~test',
        'Vcs-Git-Ref': 'refs/heads/master',
        'Vcs-Git-Commit': str(commit_hash),
    }
    assert result == expected_result


def test_push_stdout(populated_repo):
    """git push output is written to the terminal

    The user expects to see the output of "git push" on the terminal. However,
    we cannot output to stdout, since that is to be captured for use in command
    line arguments to dpkg-buildpackage or a similar command. So stdout output
    from git must go to stderr, and stderr output must not have been adjusted.

    :param GitUbuntuRepository populated_repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.remotes.create(
        'testremote',
        'https://git.launchpad.net/test',
    )
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.push(
            repo=repo,
            remote='testremote',
            branch='other',
        )
    assert mock_run.call_args.kwargs['stdout'] is sys.stderr
    assert mock_run.call_args.kwargs['stderr'] is None


@unittest.mock.patch("builtins.print")
@unittest.mock.patch("gitubuntu.prepare_upload.push")
def test_printargs_failure(mock_push, mock_print, populated_repo, monkeypatch):
    monkeypatch.chdir(populated_repo.raw_repo.workdir)
    mock_push.side_effect = RuntimeError("Mock failure")
    with pytest.raises(RuntimeError):
        target.cli_printargs(unittest.mock.Mock(
            remote=None,
            branch=None,
            output_format="dpkg-buildpackage",
        ))
    mock_print.assert_called_once_with(
        "--git-ubuntu-prepare-upload-args-failed",
    )


@pytest.mark.parametrize(['remote_url'], [
    ('git+ssh://user@git.launchpad.net/test',),
    pytest.param('ssh://user@git.launchpad.net/test', marks=pytest.mark.xfail),
])
def test_push_rewrites_lp_ssh_url(populated_repo, remote_url):
    """Rewrites Vcs-Git to an https: one when git+ssh: or ssh: is used with LP

    See LP: #1942985

    :param GitUbuntuRepository populated_repo: fixture providing a temporary
        GitUbuntuRepository populated with our standard test data.
    """
    repo = populated_repo
    repo.raw_repo.remotes.create('testremote', remote_url)
    with unittest.mock.patch.object(repo, 'git_run') as mock_run:
        result = target.push(repo=repo, remote='testremote', branch='other')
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
    expected_result = {
        'Vcs-Git': 'https://git.launchpad.net/test',
        'Vcs-Git-Ref': 'refs/heads/other',
        'Vcs-Git-Commit': str(commit_hash),
    }
    assert result == expected_result


FAKE_SIGNED_CHANGES_FILE = """-----BEGIN PGP SIGNED MESSAGE-----
Hash: SHA512

Format: 1.8
Source: test

-----BEGIN PGP SIGNATURE-----

Fake signature data
-----END PGP SIGNATURE-----
"""
@pytest.fixture
def fake_changes_file_path(tmpdir):
    """A fixture to provide a fake changes file ready for mangling

    This fixture does no cleanup on the assumption that the automatic cleanup
    of the tmpdir fixture it uses is sufficient.

    :rtype: str
    :returns: the path to our standard fake changes file in a temporary
        directory
    """
    changes_file_path = str(tmpdir.join('changes'))
    with open(changes_file_path, 'w') as f:
        f.write(FAKE_SIGNED_CHANGES_FILE)
    return changes_file_path


def test_mangle_changes(fake_changes_file_path):
    """mangle_changes mangles our standard fake changes file as expected

    Note that this includes stripping of the signature.
    """
    target.mangle_changes(fake_changes_file_path, {'Added': 'yes'})
    with open(fake_changes_file_path, 'r') as f:
        data = f.read()
    assert data == "Format: 1.8\nSource: test\nAdded: yes\n"


def test_mangle_changes_idempotent(fake_changes_file_path):
    """mangle_changes operates idempotently

    If run twice, the output should still be as expected. Note that this has
    the effect of verifying that it will also work correctly when the changes
    file is unsigned, since that's the result of the first call.
    """
    target.mangle_changes(fake_changes_file_path, {'Added': 'yes'})
    target.mangle_changes(fake_changes_file_path, {'Added': 'yes'})
    with open(fake_changes_file_path, 'r') as f:
        data = f.read()
    assert data == "Format: 1.8\nSource: test\nAdded: yes\n"
