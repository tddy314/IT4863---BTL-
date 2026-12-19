"""HTTP tests for synonyms, keyword suggestions, pseudo-relevance feedback and the
auto-correction guard (real Lucene server on a small index; local sockets required)."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode
from urllib.request import urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import lucene


def row(slug, title, content, desc=''):
    return {'url': f'https://hust.edu.vn/{slug}', 'title': title, 'content': content, 'desc': desc, 'file_type': 'html'}


@unittest.skipUnless((lucene.LIB / 'lucene-core-9.12.3.jar').exists(), 'Run scripts/app.py setup first')
class SearchFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='search-features-', dir=ROOT / 'data')
        cls.work = Path(cls.temp.name)
        rows = [row(f'ktx-{i}', f'Ký túc xá sinh viên khu {i}', f'Thông tin ký túc xá khu {i}: phòng ở có wifi và điều hòa.')
                for i in range(3)]
        rows += [row(f'dang-ky-{i}', f'Đăng ký KTX đợt {i}', f'Sinh viên đăng ký KTX trực tuyến, phòng ở có wifi. Mã đợt {i}.')
                 for i in range(2)]
        rows += [row(f'thac-si-{i}', f'Lễ trao bằng thạc sĩ {i}', f'Chúc mừng các tân thạc sĩ năm {i}.') for i in range(3)]
        rows += [row(f'thac-sy-{i}', f'Học bổng thạc sỹ {i}', f'Chương trình học bổng thạc sỹ năm {i}.') for i in range(2)]
        # Words a too-eager spelling corrector would turn "qưerty asdf" into.
        rows += [row(f'db-{i}', f'Database query {i}', f'Each query adds rows to the table {i}.') for i in range(3)]
        rows += [row(f'hb-{i}', f'Học bổng khuyến khích học tập {i}', f'Thông báo học bổng dành cho sinh viên đợt {i}.')
                 for i in range(20)]
        source = cls.work / 'documents.jsonl'
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        subprocess.run([sys.executable, 'scripts/lucene.py', 'index', '--input', str(source),
                        '--index', str(cls.work / 'index'), '--output', str(cls.work / 'out'),
                        '--segmentation', 'none'], cwd=ROOT, check=True, capture_output=True)
        # Found by the server next to the index (data/hust/synonyms.json in the real layout).
        (cls.work / 'synonyms.json').write_text(json.dumps({'groups': [
            {'terms': ['KTX', 'ký túc xá'], 'source': 'abbreviation', 'docs': 5},
            {'terms': ['sĩ', 'sỹ'], 'source': 'i_y', 'docs': 2}]}, ensure_ascii=False), encoding='utf-8')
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

    def test_synonyms_expand_abbreviations_both_ways(self):
        short = self.get('/api/search', q='ktx')
        self.assertEqual(short['total_hits'], 5)
        self.assertEqual(short['synonyms'], [{'from': 'ktx', 'to': ['ký túc xá']}])
        self.assertEqual({r['url'].split('/')[-1][:3] for r in short['results']}, {'ktx', 'dan'})
        self.assertEqual(self.get('/api/search', q='ktx', syn='0')['total_hits'], 2)
        long = self.get('/api/search', q='ky tuc xa')
        self.assertEqual(long['total_hits'], 5)
        self.assertEqual(long['synonyms'][0]['to'], ['KTX'])
        # Never inside "..." (exact phrase).
        quoted = self.get('/api/search', q='"ktx"')
        self.assertEqual((quoted['total_hits'], quoted['synonyms']), (2, []))

    def test_synonyms_i_y_spelling(self):
        self.assertEqual(self.get('/api/search', q='thạc sỹ')['total_hits'], 5)
        self.assertEqual(self.get('/api/search', q='thạc sỹ', syn='0')['total_hits'], 2)
        self.assertEqual(self.get('/api/search', q='thac si')['synonyms'], [{'from': 'si', 'to': ['sỹ']}])

    def test_keyword_suggestions(self):
        data = self.get('/api/suggest', q='ky tuc')
        texts = [s['text'] for s in data['suggestions']]
        self.assertIn('ký túc xá', texts)
        item = data['suggestions'][texts.index('ký túc xá')]
        self.assertEqual(item['highlight'], [0, 6])
        self.assertGreaterEqual(item['documents'], 3)
        # Word starts inside a phrase match too, after phrase starts.
        inner = [s['text'] for s in self.get('/api/suggest', q='khuyen')['suggestions']]
        self.assertTrue(inner and all('khuyến' in t for t in inner))
        self.assertEqual(len(self.get('/api/suggest', q='hoc', size=3)['suggestions']), 3)
        self.assertEqual(self.get('/api/suggest', q='  ')['suggestions'], [])
        self.assertEqual(self.get('/api/suggest', q='zzzz')['suggestions'], [])
        with self.assertRaises(HTTPError) as caught:
            self.get('/api/suggest', q='x' * 101)
        self.assertEqual(caught.exception.code, 400)

    def test_pseudo_relevance_feedback_reorders_only(self):
        plain = self.get('/api/search', q='phòng ở', size=50)
        fed = self.get('/api/search', q='phòng ở', prf='1', size=50)
        self.assertFalse(plain['feedback'])
        self.assertTrue(fed['feedback'])
        self.assertEqual(plain['expansion'], [])
        self.assertTrue(fed['expansion'])
        self.assertNotIn('phòng', fed['expansion'])
        self.assertEqual(fed['total_hits'], plain['total_hits'])
        self.assertEqual({r['id'] for r in fed['results']}, {r['id'] for r in plain['results']})
        with self.assertRaises(HTTPError) as caught:
            self.get('/api/search', q='học', prf='2')
        self.assertEqual(caught.exception.code, 400)

    def test_wrong_auto_correction_is_blocked(self):
        nonsense = self.get('/api/search', q='qưerty asdf')
        self.assertEqual(nonsense['total_hits'], 0)
        self.assertIsNone(nonsense['corrected_from'])
        self.assertIsNone(nonsense['suggestion'])
        # A real typo (one word, one letter) is still corrected.
        typo = self.get('/api/search', q='hoc bongg')
        self.assertEqual(typo['corrected_from'], 'hoc bongg')
        self.assertEqual(typo['query'], 'học bổng')
        # A 4-letter word 2 edits away ("asdf" -> "adds"): neither corrected nor suggested.
        short = self.get('/api/search', q='asdf')
        self.assertEqual((short['total_hits'], short['corrected_from'], short['suggestion']), (0, None, None))


if __name__ == '__main__':
    unittest.main()
