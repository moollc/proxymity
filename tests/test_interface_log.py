"""Errors the user never sees are written to interface-errors.log (backend errors turned into a polite message, and page script errors)."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[1] / 'native'
sys.path.insert(0, str(NATIVE))
sys.path.insert(0, str(NATIVE.parent))
os.environ['SPEAK'] = '0'
import backend_prod as B
from proxymity.common import StageError


def make_backend(tmp):
    snap = {'project_id': 'p', 'project_name': 'x', 'clips': []}
    return B.ProductionBackend(lambda: snap, settings_path=str(tmp / 's.json'), profiles_path=str(tmp / 'p.json'), recent_path=str(tmp / 'r.json'), reader_kind='injected-test')


class LogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ilog-'))
        self.be = make_backend(self.tmp)
        self.log = self.tmp / 'interface-errors.log'

    def lines(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_writes_one_json_line(self):
        self.be.ilog.write('backend', 'boom', 'request x')
        (row,) = self.lines()
        self.assertEqual((row['source'], row['message'], row['where']), ('backend', 'boom', 'request x'))
        self.assertIn('ts', row)

    def test_repeats_within_a_minute_are_merged(self):
        for _ in range(5):
            self.be.ilog.write('backend', 'same', 'w')
        self.assertEqual(len(self.lines()), 1)
        self.be.ilog.write('backend', 'different', 'w')
        self.assertEqual(len(self.lines()), 2)

    def test_file_is_kept_small(self):
        self.be.ilog.MAX_BYTES = 500
        for i in range(40):
            self.be.ilog.write('backend', 'message number %d ' % i + 'x' * 40, 'w')
        self.assertLess(self.log.stat().st_size, 1500)
        self.assertTrue(self.log.with_name(self.log.name + '.1').exists())

    def test_logging_never_raises(self):
        self.be.ilog.path = Path('/nonexistent-folder/zzz/interface-errors.log')
        self.be.ilog.write('backend', 'x')   # no exception

    def test_page_report_is_accepted_and_logged(self):
        r = self.be.handle_renderer({'action': 'log_client', 'payload': {'kind': 'error', 'message': ' TypeError: x is undefined', 'where': ' page.html:12'}})
        self.assertEqual(r, {'logged': True})
        self.assertEqual(self.lines()[0]['source'], 'page-error')

    def test_page_report_with_wrong_shape_is_refused(self):
        for bad in ({'kind': 'error', 'message': 'm'}, {'kind': 'x', 'message': 'm', 'where': 'w'}, {'kind': 'error', 'message': 5, 'where': 'w'},
                    {'kind': 'error', 'message': 'm' * 700, 'where': 'w'}, {'kind': 'error', 'message': 'm', 'where': 'w', 'path': '/etc'}):
            with self.assertRaises(StageError):
                self.be.handle_renderer({'action': 'log_client', 'payload': bad})
        self.assertEqual(self.lines(), [])

    def test_unexpected_backend_exception_is_logged_and_the_user_gets_the_polite_message(self):
        def boom(req):
            raise RuntimeError('kaboom in handler')
        self.be.handle_renderer = boom
        out = io.StringIO()
        line = json.dumps({'kind': 'renderer', 'id': 'r1', 'request': {'action': 'state', 'payload': {}}}) + '\n'
        B.serve(self.be, stdin=io.StringIO(line), stdout=out)
        reply = json.loads(out.getvalue().splitlines()[0])
        self.assertFalse(reply['ok'])
        self.assertIn('Request rejected', reply['error'])
        row = self.lines()[0]
        self.assertIn('kaboom in handler', row['message'])
        self.assertEqual(row['where'], 'request state')

    def test_expected_refusals_are_not_logged(self):
        def refuse(req):
            raise StageError('Choose an output folder first.')
        self.be.handle_renderer = refuse
        out = io.StringIO()
        line = json.dumps({'kind': 'renderer', 'id': 'r1', 'request': {'action': 'generate', 'payload': {}}}) + '\n'
        B.serve(self.be, stdin=io.StringIO(line), stdout=out)
        self.assertEqual(self.lines(), [])


if __name__ == '__main__':
    unittest.main()
