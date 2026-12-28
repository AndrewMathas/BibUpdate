"""Portable permission handling and narrowly scoped filesystem capability checks."""
import errno
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bibupdate as b
from platform_support import create_symlink


class PortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_staging_falls_back_to_chmod_when_fchmod_is_unavailable(self):
        target = self.directory / 'paper.bib'
        expected = b'@article{Key, title={A paper}}\r\n'
        with patch.object(b.os, 'fchmod', None, create=True), \
             patch.object(b.os, 'chmod', wraps=b.os.chmod) as chmod:
            temporary = b.stage_file(str(target), expected, 0o640)
        self.assertEqual(Path(temporary).read_bytes(), expected)
        chmod.assert_called_once_with(temporary, 0o640)
        self.assertFalse(target.exists())
        Path(temporary).unlink()

    def test_fchmod_errors_are_not_silently_ignored_or_retried(self):
        with patch.object(b.os, 'fchmod', side_effect=PermissionError('Denied'), create=True), \
             patch.object(b.os, 'chmod') as fallback, self.assertRaises(PermissionError):
            b.stage_file(str(self.directory / 'paper.bib'), b'new data', 0o600)
        fallback.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_unsupported_symlinks_are_skipped(self):
        error = OSError(errno.ENOTSUP, 'Unsupported')
        with patch.object(Path, 'symlink_to', side_effect=error), self.assertRaises(unittest.SkipTest):
            create_symlink(self, self.directory / 'link', self.directory / 'target')

    def test_windows_symlink_privilege_errors_are_skipped(self):
        error = OSError('Privilege not held')
        error.winerror = 1314
        with patch.object(Path, 'symlink_to', side_effect=error), self.assertRaises(unittest.SkipTest):
            create_symlink(self, self.directory / 'link', self.directory / 'target')

    def test_other_symlink_errors_are_not_hidden(self):
        error = FileExistsError('Existing link')
        with patch.object(Path, 'symlink_to', side_effect=error), self.assertRaises(FileExistsError):
            create_symlink(self, self.directory / 'link', self.directory / 'target')


if __name__ == '__main__':
    unittest.main()
