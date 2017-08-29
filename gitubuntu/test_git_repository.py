import tempfile
import unittest

import pygit2

from gitubuntu.git_repository import follow_symlinks_to_blob
import gitubuntu.builder as builder


class TestFollowSymlinksToBlob(unittest.TestCase):
    def setUp(self):
        self.git_dir = tempfile.TemporaryDirectory()
        self.repo = pygit2.init_repository(self.git_dir.name)
        self.blob = builder.Blob(b'')
        self.blob_id = self.blob.write(self.repo)

    def tearDown(self):
        self.repo = None
        self.git_dir.cleanup()

    def testBasicCase(self):
        tree = self.repo.get(builder.Tree({'debian': builder.Tree({'changelog': self.blob})}).write(self.repo))
        assert follow_symlinks_to_blob(self.repo, tree, 'debian/changelog').id == self.blob_id

    def testChangelogIsSymlink(self):
        tree = self.repo.get(builder.Tree({'debian': builder.Tree({'changelog': self.blob})}).write(self.repo))
