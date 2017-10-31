import tempfile
import unittest

import pygit2
import pytest

from gitubuntu.git_repository import follow_symlinks_to_blob
from gitubuntu.builder import (
    Blob,
    Link,
    Tree,
)


@pytest.fixture
def repo():
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield pygit2.init_repository(tmp_dir)


@pytest.mark.parametrize('tree_func', [
    lambda b: Tree({
        'debian': Tree({'changelog': b}),
    }),
    lambda b: Tree({
        'debian':
                Tree({
                    'changelog.real': b,
                    'changelog': Link('changelog.real'),
                }),
    }),
])
def test_follow_symlinks_to_blob(repo, tree_func):
    blob = Blob(b'')
    blob_id = blob.write(repo)
    tree = repo.get(tree_func(blob).write(repo))
    result_blob = follow_symlinks_to_blob( repo, tree, 'debian/changelog')
    assert result_blob.id == blob_id
