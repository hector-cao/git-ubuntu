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
    # Simple case
    lambda b: Tree({
        'debian': Tree({'changelog': b}),
    }),

    # Symlink in debian/
    lambda b: Tree({
        'debian': Tree({
                    'changelog.real': b,
                    'changelog': Link('changelog.real'),
                }),
    }),

    # Symlink to parent directory
    lambda b: Tree({
        'changelog': b,
        'debian': Tree({
            'changelog': Link('../changelog'),
        })
    }),

    # Symlink to subdirectory
    lambda b: Tree({
        'debian': Tree({
            'changelog': Link('sub/changelog'),
            'sub': Tree({'changelog': b}),
        })
    }),

    # debian/ itself is a symlink to a different directory
    lambda b: Tree({
        'pkg': Tree({'changelog': b}),
        'debian': Link('pkg'),
    })
])
def test_follow_symlinks_to_blob(repo, tree_func):
    blob = Blob(b'')
    blob_id = blob.write(repo)
    tree = repo.get(tree_func(blob).write(repo))
    result_blob = follow_symlinks_to_blob( repo, tree, 'debian/changelog')
    assert result_blob.id == blob_id
