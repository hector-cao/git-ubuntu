import contextlib
import os
import tempfile

import pygit2
import pytest

import gitubuntu.git_repository


@pytest.fixture
def repo():
    """An empty GitUbuntuRepository repository fixture

    The GitUbuntuRepository class methods (other than main entry point)
    assume they are running with the current work directory set to the
    Git repository's filesystem path. Additionally, pristine-tar and
    other commands require this to be the case, so chdir in the fixture
    itself.
    """
    try:
        oldcwd = os.getcwd()
    except OSError:
        oldcwd = None

    with tempfile.TemporaryDirectory() as path:
        os.chdir(path)
        try:
            yield gitubuntu.git_repository.GitUbuntuRepository(path)
        except:
            raise
        finally:
            if oldcwd:
                os.chdir(oldcwd)


@pytest.fixture
def pygit2_repo():
    """An empty pygit2 repository fixture in a temporary directory"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield pygit2.init_repository(tmp_dir)
