import tempfile

import pygit2
import pytest

import gitubuntu.git_repository


@pytest.fixture
def repo():
    """An empty GitUbuntuRepository repository fixture"""
    with tempfile.TemporaryDirectory() as path:
        yield gitubuntu.git_repository.GitUbuntuRepository(path)


@pytest.fixture
def pygit2_repo():
    """An empty pygit2 repository fixture in a temporary directory"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield pygit2.init_repository(tmp_dir)
