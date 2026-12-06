import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from proxymity import encode
from proxymity.common import StageError


class PublishWithoutHardLinks(unittest.TestCase):
    def test_hard_link_is_used_when_the_drive_supports_it(self):
        with tempfile.TemporaryDirectory() as d:
            p, f = Path(d) / 'a.partial.mov', Path(d) / 'a.mov'
            p.write_bytes(b'x' * 10)
            self.assertEqual(encode.publish_no_replace(p, f), 'link')
            self.assertTrue(p.exists() and f.exists())          # evidence copy kept

    def test_exfat_style_failure_moves_the_file_instead(self):
        with tempfile.TemporaryDirectory() as d:
            p, f = Path(d) / 'a.partial.mov', Path(d) / 'a.mov'
            p.write_bytes(b'proxy')
            with mock.patch.object(os, 'link', side_effect=OSError(errno.ENOTSUP, 'Operation not supported')):
                self.assertEqual(encode.publish_no_replace(p, f), 'rename')
            self.assertEqual(f.read_bytes(), b'proxy')
            self.assertFalse(p.exists())

    def test_never_replaces_an_existing_file_on_either_path(self):
        with tempfile.TemporaryDirectory() as d:
            p, f = Path(d) / 'a.partial.mov', Path(d) / 'a.mov'
            p.write_bytes(b'new')
            f.write_bytes(b'old')
            with self.assertRaises(StageError):
                encode.publish_no_replace(p, f)
            with mock.patch.object(os, 'link', side_effect=OSError(errno.ENOTSUP, 'x')), self.assertRaises(StageError):
                encode.publish_no_replace(p, f)
            self.assertEqual(f.read_bytes(), b'old')

    def test_other_errors_still_fail_loudly(self):
        with tempfile.TemporaryDirectory() as d:
            p, f = Path(d) / 'a.partial.mov', Path(d) / 'a.mov'
            p.write_bytes(b'x')
            with mock.patch.object(os, 'link', side_effect=OSError(errno.EIO, 'I/O error')), self.assertRaises(StageError):
                encode.publish_no_replace(p, f)
            self.assertFalse(f.exists())

    def test_same_content_ignores_inode(self):
        a = {'size': 5, 'sha256': 'h', 'inode': 1}
        self.assertTrue(encode._same_content(a, {'size': 5, 'sha256': 'h', 'inode': 99}))
        self.assertFalse(encode._same_content(a, {'size': 5, 'sha256': 'z', 'inode': 1}))


if __name__ == '__main__':
    unittest.main()
