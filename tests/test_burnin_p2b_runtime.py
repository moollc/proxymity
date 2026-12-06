import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from tests.test_burnin_qa import _make_source, _make_job
from proxymity.burnin_layout import _item
from proxymity.encode import build_job, run_job


class MissingMetadataRuntime(unittest.TestCase):
    def test_missing_metadata_is_logged_once_and_not_drawn(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            srcdir = root / 'src'; srcdir.mkdir()
            src = _make_source(srcdir / 'source.mov')
            initial = _make_job(src, root / 'out', 'dailies')
            spec = initial['spec']
            spec['burn_in']['layout'] = {'items': [_item('take', .1, .1, 'left', .04)]}
            spec['clip']['burnin_metadata'] = {}
            job = build_job(spec)
            self.assertEqual(job['burnin_notes'], ['Missing clip metadata: take'])
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                result = run_job(job, root / 'run')
            self.assertEqual(result['qa']['status'], 'PASS')
            self.assertEqual(stream.getvalue().count('Missing clip metadata: take'), 1)
            self.assertEqual(result['qa']['burn_in']['fields'], [])
