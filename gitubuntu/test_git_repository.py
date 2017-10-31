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


class TestFollowSymlinksToBlob(unittest.TestCase):
    def setUp(self):
        self.git_dir = tempfile.TemporaryDirectory()
        self.repo = pygit2.init_repository(self.git_dir.name)
        self.blob = Blob(b'')
        self.blob_id = self.blob.write(self.repo)

    def tearDown(self):
        self.repo = None
        self.git_dir.cleanup()

    def _assert_changelog_blob(self, tree):
        result_blob = follow_symlinks_to_blob(
            self.repo,
            tree,
            'debian/changelog',
        )
        assert result_blob.id == self.blob_id

    def _test_tree(self, tree):
        self._assert_changelog_blob(self.repo.get(tree.write(self.repo)))

    def testBasicCase(self):
        self._test_tree(
            Tree({
                'debian': Tree({'changelog': self.blob}),
            })
        )

    def testChangelogIsSymlink(self):
        self._test_tree(
            Tree({'debian':
                Tree({
                    'changelog.real': self.blob,
                    'changelog': Link('changelog.real'),
                }),
            })
        )
