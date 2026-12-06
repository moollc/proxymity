"""An unfinished file from a cancelled run must not fail a whole batch; a finished proxy is still never overwritten."""
import tempfile
import unittest
from pathlib import Path

from proxymity.common import StageError
from proxymity.encode import UNFINISHED_DIR, prepare_output_paths


class UnfinishedTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='unfinished-'))
        self.final = self.d / 'clip.mov'
        self.partial = self.d / '.clip.job1.partial.mov'

    def test_nothing_in_the_way(self):
        self.assertIsNone(prepare_output_paths(self.final, self.partial, resume=False))

    def test_finished_proxy_is_never_overwritten(self):
        self.final.write_bytes(b'done')
        with self.assertRaises(StageError) as cm:
            prepare_output_paths(self.final, self.partial, resume=False)
        self.assertIn('refusing overwrite', str(cm.exception))
        self.assertEqual(self.final.read_bytes(), b'done')

    def test_unfinished_file_is_set_aside_not_deleted(self):
        self.partial.write_bytes(b'half')
        dest = prepare_output_paths(self.final, self.partial, resume=False)
        self.assertFalse(self.partial.exists())
        self.assertEqual(dest.read_bytes(), b'half')
        self.assertEqual(dest.parent.name, UNFINISHED_DIR)
        self.assertTrue(dest.name.startswith(self.partial.name))

    def test_two_runs_do_not_collide(self):
        for _ in range(2):
            self.partial.write_bytes(b'half')
            prepare_output_paths(self.final, self.partial, resume=False)
        self.assertEqual(len(list((self.d / UNFINISHED_DIR).iterdir())), 2)

    def test_resume_leaves_everything_alone(self):
        self.partial.write_bytes(b'half')
        self.assertIsNone(prepare_output_paths(self.final, self.partial, resume=True))
        self.assertTrue(self.partial.exists())

    def test_finished_proxy_wins_over_an_unfinished_one(self):
        self.final.write_bytes(b'done')
        self.partial.write_bytes(b'half')
        with self.assertRaises(StageError):
            prepare_output_paths(self.final, self.partial, resume=False)
        self.assertTrue(self.partial.exists())   # nothing is moved when the run is refused


if __name__ == '__main__':
    unittest.main()
