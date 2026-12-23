"""Integration tests for the real HTTP/Lucene service (local sockets required)."""
import csv
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import lucene


@unittest.skipUnless((lucene.LIB / 'lucene-core-9.12.3.jar').exists(), 'Run scripts/app.py setup first')
class SearchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='search-api-', dir=ROOT / 'data')
        cls.work = Path(cls.temp.name)
        source = cls.work / 'documents.jsonl'
        rows = [
            {'url': f'https://soict.hust.edu.vn/{i}', 'title': f'Học bổng sinh viên {i}',
             'content': f'Thông tin học bổng dành cho sinh viên Bách khoa. <script>alert(1)</script> Mã nội dung {i}.', 'file_type': 'html'}
            for i in range(14)
        ]
        rows += [
            {'url': 'https://hust.edu.vn/guide.pdf', 'title': '=Học bổng PDF',
             'content': 'Học bổng và hướng dẫn đăng ký cho sinh viên.', 'file_type': 'pdf'},
            {'url': 'https://hust.edu.vn/guide.docx', 'title': 'Quy chế',
             'content': 'Thông báo học bổng trao đổi.', 'file_type': 'docx'},
        ]
        rows += [
            {**rows[0], 'url': 'http://soict.hust.edu.vn/0?page=2'},
            {**rows[0], 'url': 'https://sme.hust.edu.vn/ban-sao',
             'content': unicodedata.normalize('NFD', rows[0]['content'].upper()) + '\n ...'},
            {**rows[0], 'url': 'https://hust.edu.vn/khac-noi-dung',
             'content': 'Học bổng cho chương trình nghiên cứu khác, có điều kiện riêng.'},
        ]
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        subprocess.run([sys.executable, 'scripts/lucene.py', 'index', '--input', str(source),
                        '--index', str(cls.work / 'index'), '--output', str(cls.work / 'out'),
                        '--segmentation', 'none'], cwd=ROOT, check=True, capture_output=True)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{port}'
        argfile = cls.work / 'args.json'
        argfile.write_text(json.dumps(['serve', '--index', str(cls.work / 'index'), '--port', str(port)]), encoding='utf-8')
        java = lucene.compile_java()
        cls.log = (cls.work / 'server.log').open('wb')
        cls.process = subprocess.Popen([str(java), '-Dfile.encoding=UTF-8', '-cp',
            os.pathsep.join([str(lucene.CLASSES.relative_to(ROOT)), str((lucene.LIB / '*').relative_to(ROOT))]),
            'HustSearch', '--args-file', str(argfile.relative_to(ROOT))], cwd=ROOT, stdout=cls.log, stderr=cls.log)
        try:
            for _ in range(100):
                try:
                    if cls.get('/api/health')['status'] == 'ok': break
                except OSError:
                    if cls.process.poll() is not None: raise RuntimeError('Server exited')
                    time.sleep(.1)
            else: raise RuntimeError('Server startup timeout')
        except Exception:
            cls.process.terminate(); cls.process.wait(); cls.log.close(); cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate(); cls.process.wait(timeout=10); cls.log.close(); cls.temp.cleanup()

    @classmethod
    def get(cls, path, **params):
        with urlopen(cls.base + path + ('?' + urlencode(params) if params else ''), timeout=15) as r:
            return json.load(r)

    def test_search_accents_pagination_and_domain_filter(self):
        result = self.get('/api/search', q='học bổng', size=10)
        plain = self.get('/api/search', q='hoc bong', size=10)
        self.assertEqual(result['total_hits'], 17)
        self.assertEqual(result['matched_documents'], 19)
        self.assertEqual(result['duplicates_hidden'], 2)
        self.assertEqual([r['id'] for r in result['results']], [r['id'] for r in plain['results']])
        second = self.get('/api/search', q='học bổng', page=2)
        self.assertEqual(len(second['results']), 7)
        self.assertFalse(set(r['id'] for r in result['results']) & set(r['id'] for r in second['results']))
        self.assertEqual(self.get('/api/search', q='học bổng', domain='soict.hust.edu.vn')['total_hits'], 14)

    def test_content_copies_collapse_before_paging_and_export_but_title_only_does_not(self):
        result = self.get('/api/export', q='học bổng')
        self.assertEqual(len(result['results']), 17)
        keys = [r['dedup_key'] for r in result['results']]
        self.assertEqual(len(keys), len(set(keys)))
        copied = [r for r in result['results'] if r['duplicate_count'] > 1]
        self.assertEqual(len(copied), 1)
        self.assertEqual(copied[0]['duplicate_count'], 3)
        self.assertEqual(copied[0]['url'], 'https://soict.hust.edu.vn/0')
        self.assertEqual(sum(r['title'] == 'Học bổng sinh viên 0' for r in result['results']), 2)
        filtered = self.get('/api/search', q='học bổng', domain='sme.hust.edu.vn')
        self.assertEqual(filtered['total_hits'], 1)
        self.assertEqual(filtered['results'][0]['domain'], 'sme.hust.edu.vn')
        self.assertEqual(filtered['results'][0]['duplicate_count'], 1)
        with urlopen(self.base + '/api/export?' + urlencode({'q': 'học bổng', 'format': 'csv'})) as r:
            rows = list(csv.DictReader(io.StringIO(r.read().decode('utf-8-sig'))))
        self.assertEqual(len(rows), 17)
        self.assertEqual(len(set(r['url'] for r in rows)), 17)

    def test_types_modes_and_empty(self):
        self.assertEqual(self.get('/api/search', q='học bổng', type='pdf')['total_hits'], 1)
        self.assertEqual(self.get('/api/search', q='học bổng', type='other')['total_hits'], 1)
        self.assertEqual(self.get('/api/search', q='học bổng', type='html')['total_hits'], 15)
        self.assertEqual(self.get('/api/search', q='bổng học', mode='phrase')['total_hits'], 0)
        self.assertEqual(self.get('/api/search', q='học nonsense', mode='any')['total_hits'], 17)
        self.assertEqual(self.get('/api/search', q='nonsense')['results'], [])

    def test_document_export_and_untrusted_source_text(self):
        item = self.get('/api/search', q='học bổng', type='pdf')['results'][0]
        doc = self.get('/api/document', id=item['id'])
        self.assertIn('sinh viên', doc['content'])
        html = self.get('/api/search', q='học bổng', type='html', domain='soict.hust.edu.vn')['results'][0]
        self.assertIn('<script>', self.get('/api/document', id=html['id'])['content'])
        with urlopen(self.base + '/api/export?' + urlencode({'q': 'học bổng', 'type': 'pdf', 'format': 'csv'})) as r:
            rows = list(csv.DictReader(io.StringIO(r.read().decode('utf-8-sig'))))
        self.assertTrue(rows[0]['title'].startswith("'="))
        self.assertEqual(len(self.get('/api/export', q='học bổng')['results']), 17)

    def test_quotes_and_spelling_suggestion(self):
        self.assertEqual(self.get('/api/search', q='"bổng học"')['total_hits'], 0)
        self.assertEqual(self.get('/api/search', q='"học bổng"')['total_hits'], 17)
        self.assertEqual(self.get('/api/search', q='"học bổng" sinh')['total_hits'], 16)
        typo = self.get('/api/search', q='hocc bong')
        self.assertEqual(typo['total_hits'], 0)
        self.assertEqual(typo['suggestion'], 'học bổng')
        self.assertEqual(self.get('/api/search', q='hoc bong')['suggestion'], 'học bổng')
        self.assertIsNone(self.get('/api/search', q='"hocc bong"')['suggestion'])

    def test_keyword_suggestions(self):
        # Built in the background after startup; searches never wait for it.
        for _ in range(100):
            data = self.get('/api/suggest', q='hoc b')
            if data['ready']: break
            time.sleep(.1)
        else:
            self.fail('Keyword suggester was not built')
        self.assertIn('học bổng', data['suggestions'])
        self.assertIn('học bổng', self.get('/api/suggest', q='Học B')['suggestions'])
        # The accented form of what was typed comes first; the exact typed text is not repeated.
        self.assertEqual(self.get('/api/suggest', q='hoc bong')['suggestions'][0], 'học bổng')
        self.assertNotIn('học bổng', self.get('/api/suggest', q='học bổng')['suggestions'])
        self.assertLessEqual(len(self.get('/api/suggest', q='h', size=10)['suggestions']), 10)
        # Fewer than three distinct documents: not suggested.
        self.assertEqual(self.get('/api/suggest', q='quy ch')['suggestions'], [])
        for q in ('', 'h', '"học b', 'zzzz'):
            with self.subTest(q=q):
                self.assertEqual(self.get('/api/suggest', q=q)['suggestions'], [])
        with self.assertRaises(HTTPError) as caught:
            self.get('/api/suggest', q='x' * 101)
        self.assertEqual(caught.exception.code, 400)

    def test_validation_http_and_static_scope(self):
        for params in ({'q': ''}, {'q': 'x'*301}, {'q': 'học', 'page': 0},
                       {'q': 'học', 'size': 51}, {'q': 'học', 'type': 'exe'},
                       {'q': 'học', 'domain': 'evil.com'}, {'q': 'học', 'mode': 'invalid'}):
            with self.subTest(params=params), self.assertRaises(HTTPError) as caught:
                self.get('/api/search', **params)
            self.assertEqual(caught.exception.code, 400)
        with self.assertRaises(HTTPError) as caught:
            urlopen(Request(self.base + '/api/search', data=b'q=test'))
        self.assertEqual(caught.exception.code, 405)
        with self.assertRaises(HTTPError) as caught:
            self.get('/.git/config')
        self.assertEqual(caught.exception.code, 404)
        with urlopen(self.base + '/') as r:
            self.assertIn("default-src 'self'", r.headers['Content-Security-Policy'])
            self.assertIn('lang="vi"', r.read().decode('utf-8'))
        self.assertEqual(self.get('/api/stats')['documents'], 19)
        self.assertEqual(self.get('/api/stats')['unique_documents'], 17)

    def test_z_live_rebuild_is_visible_without_restarting_server(self):
        source = self.work / 'documents.jsonl'
        with source.open('a', encoding='utf-8') as stream:
            stream.write('\n' + json.dumps({'url': 'https://hust.edu.vn/fresh',
                'title': 'Dữ liệu mới', 'content': 'freshuniqueword chương trình cập nhật.'}, ensure_ascii=False))
        subprocess.run([sys.executable, 'scripts/lucene.py', 'index', '--input', str(source),
                        '--index', str(self.work / 'index'), '--output', str(self.work / 'out'),
                        '--segmentation', 'none'], cwd=ROOT, check=True, capture_output=True)
        for _ in range(60):
            if self.get('/api/search', q='freshuniqueword')['total_hits'] == 1:
                break
            time.sleep(.1)
        else:
            self.fail('Server did not refresh its searcher after a new committed index')
        self.assertEqual(self.get('/api/stats')['documents'], 20)
        self.assertEqual(self.get('/api/stats')['unique_documents'], 18)


if __name__ == '__main__':
    unittest.main()
