import ast
import json
import sys
import time
import unittest
import uuid
from unittest.mock import patch
from proxymity.common import StageError, canonical_hash
from proxymity.encode import _validate_job_fingerprint, publish_no_replace, sha256
from proxymity.qa import _run

from tests.repo_layout import checkout_root

ROOT = checkout_root()
FIXTURES = checkout_root() / 'tests' / 'fixtures' / '_scratch'

class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FIXTURES / uuid.uuid4().hex
        self.fixture.mkdir(parents=True)

    def test_cancel_stops_owned_qa_process(self):
        cancel = self.fixture / 'cancel'
        cancel.write_text('cancel', encoding='utf-8')
        start = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            _run([sys.executable, '-c', 'import time; time.sleep(30)'], str(cancel))
        self.assertLess(time.monotonic() - start, 5)

    def test_fingerprint_rejects_changed_source(self):
        source = self.fixture / 'source'
        source.write_bytes(b'original')
        stat = source.stat()
        stats = {str(source): {'size_bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,'inode':stat.st_ino}}
        hashes = {str(source): sha256(source)}
        spec = {'mode':'production'}
        fingerprint = canonical_hash({'spec':spec,'source_stats':stats,'source_hashes':hashes,'ffmpeg':'test','ffprobe':'test'})
        job = {'clip_id':'test','source_stats':stats,'source_hashes':hashes,'spec':spec,'fingerprint':fingerprint}
        with patch('proxymity.encode.tool_version',return_value='test'):
            _validate_job_fingerprint(job)
            source.write_bytes(b'changed!')
            with self.assertRaises(StageError): _validate_job_fingerprint(job)

    def test_publication_never_replaces_existing_file(self):
        partial=self.fixture/'partial'; final=self.fixture/'final'
        partial.write_bytes(b'new'); final.write_bytes(b'old')
        with self.assertRaises(StageError): publish_no_replace(partial,final)
        self.assertEqual(final.read_bytes(),b'old')
        self.assertEqual(partial.read_bytes(),b'new')

    def test_native_gate_cannot_be_enabled_by_json(self):
        launcher=ROOT/'proxymity'/'Utility'/'Proxymity (classic).py'
        if not launcher.is_file():
            self.skipTest('classic launcher not in this checkout')
        tree=ast.parse(launcher.read_text(encoding='utf-8'))
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='gate_passes')
        namespace={}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(launcher),'exec'),namespace)
        report=self.fixture/'fake.json'
        report.write_text(json.dumps({'compatibility_pass':True,'technical_run_complete':True,'status':'native_gate_complete_proxy_proof_pass'}),encoding='utf-8')
        self.assertFalse(namespace['gate_passes'](str(report))[0])

if __name__ == '__main__': unittest.main()
