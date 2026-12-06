"""A Windows junction is treated like a symlink by the folder rules (review finding R1). Simulated: no Windows needed."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'native'))
import prod_folders  # noqa: E402


class JunctionIsALink(unittest.TestCase):
    def test_plain_folder_is_not_a_link(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(prod_folders._is_link(Path(d)))

    def test_symlink_is_a_link(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'real').mkdir()
            os.symlink(Path(d) / 'real', Path(d) / 'ln')
            self.assertTrue(prod_folders._is_link(Path(d) / 'ln'))

    def test_junction_via_isjunction(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(os.path, 'isjunction', lambda p: True, create=True):
            self.assertTrue(prod_folders._is_link(Path(d)))

    def test_junction_via_reparse_tag_on_python_311(self):
        class St:
            st_mode = stat.S_IFDIR | 0o755
            st_reparse_tag = 0xA0000003
        with tempfile.TemporaryDirectory() as d, mock.patch.object(os.path, 'isjunction', None, create=True), \
                mock.patch('os.lstat', return_value=St()):
            self.assertTrue(prod_folders._is_link(Path(d)))

    def test_other_reparse_tag_is_not_a_junction(self):
        class St:
            st_mode = stat.S_IFDIR | 0o755
            st_reparse_tag = 0x9000001A   # a cloud placeholder style tag, not a mount point
        with tempfile.TemporaryDirectory() as d, mock.patch.object(os.path, 'isjunction', None, create=True), \
                mock.patch('os.lstat', return_value=St()):
            self.assertFalse(prod_folders._is_link(Path(d)))

    def test_check_output_refuses_a_junction_whose_target_is_outside(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'out'
            (out / 'jn').mkdir(parents=True)
            outside = Path(d) / 'outside'
            outside.mkdir()
            real_resolve = Path.resolve
            def fake_resolve(self, strict=False):
                return outside if self.name == 'jn' else real_resolve(self, strict=strict)
            with mock.patch.object(os.path, 'isjunction', lambda p: Path(p).name == 'jn', create=True), \
                    mock.patch.object(Path, 'resolve', fake_resolve):
                with self.assertRaises(prod_folders.StageError):
                    prod_folders.check_output(out, [], [], [])


if __name__ == '__main__':
    unittest.main()
