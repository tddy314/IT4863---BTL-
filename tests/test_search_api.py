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
        rows += [
            # Accent ranking: "hồng" and "hỏng" share the unaccented form "hong".
            {'url': 'https://hust.edu.vn/hong-ha', 'title': 'Hồng Hà',
             'content': 'Hoa hồng nở bên sông Hồng, vườn hồng Hồng Hà.'},
            {'url': 'https://hust.edu.vn/thiet-bi', 'title': 'Thiết bị phòng thí nghiệm',
             'content': 'Báo cáo thiết bị hỏng cần sửa chữa.'},
            # Pages known only from links (empty content) must not be grouped as duplicates.
            {'url': 'https://hust.edu.vn/chi-co-mo-ta-1', 'title': '', 'content': '', 'desc': 'Trang giới thiệu phòng đào tạo'},
            {'url': 'https://hust.edu.vn/chi-co-mo-ta-2', 'title': '', 'content': '', 'desc': 'Trang giới thiệu phòng đào tạo'},
        ]
        notice = ('Nhà trường thông báo lịch nghỉ lễ Quốc khánh năm nay cho toàn thể cán bộ giảng viên '
                  'và người lao động. Các đơn vị bố trí trực ban bảo vệ tài sản, kiểm tra phòng cháy chữa cháy, '
                  'tắt thiết bị điện trước khi nghỉ và báo cáo tình hình về văn phòng trước ngày làm việc trở lại. '
                  'Mọi thắc mắc xin liên hệ phòng hành chính tổng hợp để được giải đáp kịp thời.')
        rows += [
            # Same page under two URL variants: only the HTTPS one is indexed.
            {'url': 'https://hust.edu.vn/tin-nghi-le/', 'title': 'Thông báo nghỉ lễ', 'content': notice},
            {'url': 'http://hust.edu.vn/tin-nghi-le', 'title': 'Thông báo nghỉ lễ', 'content': notice + ' Bản cũ.'},
            # Near-duplicate: same title, one sentence changed, different URL -> grouped in search.
            {'url': 'https://hust.edu.vn/thong-bao/nghi-le-123', 'title': 'Thông báo nghỉ lễ',
             'content': notice.replace('kịp thời', 'nhanh chóng')},
        ]
        # A typo inside the crawled data itself: "sinh vên" folds to "sinh ven".
        rows.append({'url': 'https://hust.edu.vn/loi-go', 'title': 'Tuyên dương',
                     'content': 'Tuyên dương những sinh vên ưu tú của năm.'})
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

    def test_quoted_phrase_syntax_in_search_box(self):
        # 9/12: text inside "..." is an exact phrase; the rest is free text.
        self.assertEqual(self.get('/api/search', q='"bổng học"')['total_hits'], 0)
        exact = self.get('/api/search', q='"học bổng"')
        self.assertEqual(exact['phrases'], ['học bổng'])
        self.assertEqual(exact['total_hits'], self.get('/api/search', q='học bổng', mode='phrase')['total_hits'])
        self.assertEqual(self.get('/api/search', q='"hoc bong"')['total_hits'], exact['total_hits'])
        self.assertEqual(self.get('/api/search', q='“học bổng”')['phrases'], ['học bổng'])
        self.assertEqual(self.get('/api/search', q='"học bổng')['total_hits'], exact['total_hits'])
        mixed = self.get('/api/search', q='"học bổng" pdf')
        self.assertEqual(mixed['total_hits'], 1)
        self.assertEqual(mixed['phrases'], ['học bổng'])
        self.assertEqual(self.get('/api/search', q='"bổng học" pdf')['total_hits'], 0)
        with self.assertRaises(HTTPError) as caught:
            self.get('/api/search', q='""')
        self.assertEqual(caught.exception.code, 400)

    def test_spelling_suggestions(self):
        self.assertIsNone(self.get('/api/search', q='học bổng')['suggestion'])
        # Unknown syllable: no result, so the correction is searched directly (accents restored).
        fixed = self.get('/api/search', q='hoc bongg')
        self.assertEqual(fixed['corrected_from'], 'hoc bongg')
        self.assertEqual(fixed['query'], 'học bổng')
        self.assertEqual(fixed['total_hits'], 17)
        kept = self.get('/api/search', q='hoc bongg', exact='1')
        self.assertEqual(kept['total_hits'], 0)
        self.assertEqual(kept['suggestion'], 'học bổng')
        # Known syllable with wrong accents: suggestion only, results are unchanged.
        accent = self.get('/api/search', q='hộc bổng')
        self.assertEqual(accent['suggestion'], 'học bổng')
        self.assertEqual(accent['total_hits'], 17)
        # Real-word error inside a phrase: every syllable exists but not in this order.
        context = self.get('/api/search', q='"dành co sinh viên"')
        self.assertEqual(context['corrected_from'], '"dành co sinh viên"')
        self.assertEqual(context['query'], '"dành cho sinh viên"')
        self.assertGreater(context['total_hits'], 0)
        self.assertNotIn('suggestion', [k for k, v in self.get('/api/export', q='hộc bổng').items() if v])
        # Real-word error that also occurs as a typo in the data ("sinh vên" ~ "sinh ven"):
        # the alternative is far more frequent, so it is still suggested; results are kept.
        rare = self.get('/api/search', q='sinh ven')
        self.assertEqual(rare['total_hits'], 1)
        self.assertEqual(rare['suggestion'], 'sinh viên')

    def test_accented_query_prefers_same_accents(self):
        def urls(q):
            return [r['url'] for r in self.get('/api/search', q=q)['results']]
        # Both pages match (accent-insensitive), but the page with the typed accents ranks first.
        self.assertEqual(urls('hỏng'), ['https://hust.edu.vn/thiet-bi', 'https://hust.edu.vn/hong-ha'])
        self.assertEqual(urls('hồng')[0], 'https://hust.edu.vn/hong-ha')
        # Unaccented query: same matches, ranking without the accent clause.
        self.assertEqual(set(urls('hong')), set(urls('hỏng')))
        self.assertEqual(urls('hong')[0], 'https://hust.edu.vn/hong-ha')

    def test_url_variants_and_near_duplicates(self):
        result = self.get('/api/search', q='nghỉ lễ quốc khánh')
        # http/https + trailing-slash variant indexed once; near-duplicate grouped with it.
        self.assertEqual(result['matched_documents'], 2)
        self.assertEqual(result['total_hits'], 1)
        self.assertEqual(result['results'][0]['duplicate_count'], 2)
        self.assertEqual(result['results'][0]['url'], 'https://hust.edu.vn/tin-nghi-le/')

    def test_link_only_pages_are_not_grouped_together(self):
        result = self.get('/api/search', q='giới thiệu phòng đào tạo')
        self.assertEqual(result['total_hits'], 2)
        self.assertEqual(result['duplicates_hidden'], 0)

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
        self.assertEqual(self.get('/api/stats')['documents'], 26)
        self.assertEqual(self.get('/api/stats')['unique_documents'], 23)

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
        self.assertEqual(self.get('/api/stats')['documents'], 27)
        self.assertEqual(self.get('/api/stats')['unique_documents'], 24)


if __name__ == '__main__':
    unittest.main()
