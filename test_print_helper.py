"""Run with python3 -m unittest. No physical queue is used."""
import base64
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import print_helper as helper


def job():
    return dict(w=80, h=60, gap=2, printer='DL-320', copies=1,
                bitmap=base64.b64encode(b'\x7f' + b'\xff' * 38399).decode())


class PrintTests(unittest.TestCase):
    def test_bitmap(self):
        command = helper.build_job(job())
        self.assertIn(b'BITMAP 0,0,80,480,0,\x7f', command)
        self.assertTrue(command.endswith(b'\r\nPRINT 1,1\r\n'))

    def test_fixed_size_and_multiple_copies(self):
        raw = helper.build_job(dict(job(), gap=1.5, copies=3))
        self.assertIn(b'SIZE 80 mm,60 mm\r\nGAP 1.5 mm,0 mm', raw)
        self.assertTrue(raw.endswith(b'\r\nPRINT 1,3\r\n'))
        for w,h in [(60,80),(60,40),(70,50),(80,50)]:
            with self.assertRaisesRegex(ValueError, '80 × 60'):
                helper.build_job(dict(job(), w=w, h=h))

    @patch.object(helper.subprocess, 'run')
    @patch.object(helper.sys, 'platform', 'linux')
    def test_cups_queues_and_raw_submission(self, run):
        run.return_value.stdout = (b'printer DL-320 is idle\nprinter DL-3200 is idle\n'
                                   b'printer Deli_DL320 is idle\nprinter Office is idle\n')
        self.assertEqual(helper.queues(), ['DL-320', 'Deli_DL320'])
        run.return_value.returncode = 0
        run.return_value.stdout = b'job 1'
        raw = helper.build_job(job())
        self.assertEqual(helper.spool('DL-320', raw), 'job 1')
        self.assertEqual(run.call_args.kwargs['input'], raw)
        self.assertIn('raw', run.call_args.args[0])

    def test_invalid(self):
        for k, v in [('w', 81), ('copies', 0), ('gap', -1), ('bitmap', ''), ('copies', 101),
                     ('copies', '1\r\nPRINT 1,99'), ('bitmap', base64.b64encode(b'\xff' * 38400))]:
            with self.subTest(k=k), self.assertRaises(ValueError):
                helper.build_job({**job(), k: v})

    @patch.object(helper, 'queues', return_value=['DL-320'])
    @patch.object(helper, 'spool', return_value='mock')
    def test_local_bridge(self, spool, queues):
        with helper.ThreadingHTTPServer(('127.0.0.1', 0), helper.Handler) as httpd:
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                addr = '127.0.0.1:%d' % httpd.server_port
                headers = {'Content-Type': 'application/json', 'Origin': 'http://' + addr,
                           'X-Label-Token': helper.TOKEN}
                for status, overrides, body in [(403, {'X-Label-Token': 'invalid'}, {}),
                                                (403, {'Origin': 'https://example.org'}, {}),
                                                (400, {}, {'printer': 'other'}), (200, {}, {})]:
                    conn = http.client.HTTPConnection(addr, timeout=2)
                    conn.request('POST', '/api/print', json.dumps({**job(), **body}), {**headers, **overrides})
                    response = conn.getresponse()
                    response.read()
                    conn.close()
                    self.assertEqual(response.status, status)
                spool.assert_called_once_with('DL-320', helper.build_job(job()))
            finally:
                httpd.shutdown()
                worker.join()


class TemplateTests(unittest.TestCase):
    def test_template_updates_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(helper, 'ROOT', Path(tmp)):
            folder = Path(tmp) / 'templates'
            self.assertEqual(helper.template_files()[1], [])
            (folder/'nested').mkdir()
            (folder/'nested'/'ignored.json').write_bytes(b'{}')
            (folder/'.ignore.json').write_bytes(b'{}')
            (folder/'note.txt').write_bytes(b'{}')
            (folder/'good.JSON').write_text('{}', encoding='utf-8-sig')
            (folder/'bad.json').write_bytes(bytes([255]))
            tag, entries = helper.template_files()
            self.assertEqual(len(entries), 2)
            self.assertIn('error', entries[0])
            self.assertEqual(entries[1]['text'], '{}')
            self.assertEqual(helper.template_files(tag), (tag, None))
            (folder/'good.JSON').write_bytes(b'{"version":1}')
            self.assertNotEqual(helper.template_files(tag)[0], tag)
            (folder/'good.JSON').unlink()
            self.assertEqual(len(helper.template_files()[1]), 1)

    def test_skip_links_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(helper, 'ROOT', Path(tmp)):
            folder = Path(tmp) / 'templates'
            folder.mkdir()
            (folder/'oversize.json').write_bytes(b'12345')
            target = Path(tmp)/'elsewhere.json'
            target.write_bytes(b'{}')
            try:
                (folder/'linked.json').symlink_to(target)
            except OSError:
                pass  # Creating symlinks may require special permissions on Windows.
            with patch.object(helper, 'MAX_BYTES', 4):
                _, entries = helper.template_files()
                self.assertEqual(len(entries), 1)
                self.assertIn('error', entries[0])
