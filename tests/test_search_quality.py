"""Regression tests for contextual correction, accents, filters and link boundaries."""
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import lucene


@unittest.skipUnless((lucene.LIB / 'lucene-core-9.12.3.jar').exists(), 'Lucene is not installed')
class SearchQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=ROOT / 'data', prefix='quality-test-')
        cls.work = Path(cls.temp.name)
        topics = ['Học bổng', 'Tuyển sinh', 'Sinh viên', 'Trí tuệ nhân tạo', 'Nghiên cứu khoa học']
        rows = [dict(url=f'https://hust.edu.vn/topic-{i}-{j}', title=topic,
                     content=f'{topic}. Thông báo mới số {j}.')
                for i, topic in enumerate(topics) for j in range(8)]
        rows += [dict(url=f'https://hust.edu.vn/learner-{j}', title='Học viên',
                      content=f'Thông tin học viên số {j}.') for j in range(60)]
        rows += [dict(url=f'https://hust.edu.vn/institute-{j}', title='Học viện',
                      content=f'Thông tin học viện số {j}.') for j in range(8)]
        rows += [
            dict(url='https://hust.edu.vn/coast', title='Sinh vật ven biển', content='Sinh vật ven biển và bảo tồn.'),
            dict(url='https://hust.edu.vn/journal', title='Tạp chí', content='Khảo sát tài liệu trong tạp chí.'),
            dict(url='https://hust.edu.vn/person', title='Hoàng Sĩ Hồng', content='Giảng dạy đại học, học thuật.'),
            dict(url='https://hust.edu.vn/repair', title='Sửa chữa hỏng hóc', content='Khắc phục hỏng hóc thiết bị.'),
            *[dict(url=f'https://hust.edu.vn/rules-{j}', title=f'Quy chế phòng thí nghiệm {j}',
                   content=f'Phòng {j}: sinh viên báo cáo ngay khi phát hiện hỏng hóc. ' + 'Nội quy chung của phòng. ' * 40)
              for j in range(3)],
            dict(url='https://hust.edu.vn/boundary', title='', content='', desc='bí mật\nnguyên tử',
                 desc_parts=['bí mật', 'nguyên tử'], link_only=True),
            dict(url='https://hust.edu.vn/biology', title='Hội nghị Sinh học và Công nghệ Sinh học',
                 content='Hội nghị quốc tế về sinh học, các nhà khoa học trình bày.'),
            dict(url='https://hust.edu.vn/pupils', title='Vinh danh học sinh giỏi',
                 content='Nhà trường trao thưởng cho học sinh giỏi.'),
            dict(url='https://other.hust.edu.vn/only', title='Đơn vị khác', content='Không có chủ đề tuyển dụng.')]
        source = cls.work / 'docs.jsonl'
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        completed = subprocess.run([sys.executable, 'scripts/lucene.py', 'index', '--input', str(source),
                        '--index', str(cls.work / 'index'), '--output', str(cls.work / 'out'),
                        '--segmentation', 'none'], cwd=ROOT, capture_output=True)
        if completed.returncode:
            raise RuntimeError(completed.stderr.decode('utf-8', errors='replace'))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{port}'
        args = cls.work / 'args.json'
        args.write_text(json.dumps(['serve', '--index', str(cls.work / 'index'), '--port', str(port)]), encoding='utf-8')
        cls.log = (cls.work / 'server.log').open('wb')
        cls.process = subprocess.Popen([str(lucene.compile_java()), '-Dfile.encoding=UTF-8', '-cp',
            os.pathsep.join([str(lucene.CLASSES.relative_to(ROOT)), str((lucene.LIB / '*').relative_to(ROOT))]),
            'HustSearch', '--args-file', str(args.relative_to(ROOT))],
            cwd=ROOT, stdout=cls.log, stderr=cls.log)
        try:
            for _ in range(100):
                try:
                    cls.get('/api/health'); break
                except OSError:
                    if cls.process.poll() is not None:
                        raise RuntimeError((cls.work / 'server.log').read_text(encoding='utf-8'))
                    time.sleep(.1)
            else:
                raise RuntimeError('Test server did not start')
        except Exception:
            cls.tearDownClass(); raise

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate(); cls.process.wait(timeout=10); cls.log.close(); cls.temp.cleanup()

    @classmethod
    def get(cls, path='/api/search', **params):
        with urlopen(cls.base + path + ('?' + urlencode(params) if params else ''), timeout=30) as response:
            return json.load(response)

    def test_contextual_and_wrong_accent_corrections(self):
        cases = {'sinh ven': 'sinh viên', 'hocc': 'học', 'tuyen sihn': 'tuyển sinh', 'hộc bổng': 'học bổng',
                 'trí tuệ nhân tạp': 'trí tuệ nhân tạo', 'nghien cuu khao hoc': 'nghiên cứu khoa học'}
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.get(q=query)['suggestion'], expected)

    def test_correct_queries_and_filters_do_not_get_misleading_suggestions(self):
        for query in ['sinh viên', 'học bổng', 'tuyển sinh', 'tap chi',
                      'trí tuệ nhân tạo', 'nghiên cứu khoa học', 'sinh vật ven biển', 'Hoàng Sĩ Hồng', 'hỏng hóc', 'học viện']:
            with self.subTest(query=query):
                self.assertIsNone(self.get(q=query)['suggestion'])
        self.assertIsNone(self.get(q='tuyen sihn', domain='other.hust.edu.vn')['suggestion'])
        self.assertIsNone(self.get(q='tuyen sihn', type='pdf')['suggestion'])

    def test_unaccented_queries_get_accented_form(self):
        for query, expected in {'sinh vien': 'sinh viên', 'hoc bong': 'học bổng', 'tuyen sinh': 'tuyển sinh'}.items():
            with self.subTest(query=query):
                data = self.get(q=query)
                self.assertEqual((data['suggestion'], data['suggestion_type']), (expected, 'accent'))
        self.assertEqual(self.get(q='sinh ven')['suggestion_type'], 'spelling')
        # Typed with the wrong accents: a correction, not "add accents".
        self.assertEqual(self.get(q='hộc bổng')['suggestion_type'], 'spelling')
        self.assertIsNone(self.get(q='tuyen sinh', domain='other.hust.edu.vn')['suggestion'])

    def test_adjacent_words_in_typed_order_rank_first(self):
        # "Sinh học" repeats both words in the title, but in the reverse order.
        for query in ('hoc sinh', 'học sinh'):
            with self.subTest(query=query):
                self.assertEqual(self.get(q=query)['results'][0]['url'], 'https://hust.edu.vn/pupils')

    def test_accents_rank_repair_above_names_without_losing_unaccented_matches(self):
        marked = self.get(q='hỏng hóc')
        plain = self.get(q='hong hoc')
        self.assertEqual(marked['results'][0]['url'], 'https://hust.edu.vn/repair')
        self.assertEqual({r['url'] for r in marked['results']}, {r['url'] for r in plain['results']})
        # Typed without accents: ranked by its restored accented form as well.
        self.assertEqual(plain['ranked_with_accents'], 'hỏng hóc')
        self.assertEqual(plain['results'][0]['url'], 'https://hust.edu.vn/repair')
        # Long documents mentioning "hỏng hóc" once still outrank the name "Hồng" + "học".
        plain_urls = [r['url'] for r in plain['results']]
        self.assertLess(max(plain_urls.index(f'https://hust.edu.vn/rules-{j}') for j in range(3)),
                        plain_urls.index('https://hust.edu.vn/person'))
        # Weak evidence: no accent guess, so ranking stays accent-neutral.
        self.assertIsNone(self.get(q='tap chi')['ranked_with_accents'])

    def test_quotes_and_independent_backlink_descriptions(self):
        self.assertEqual(self.get(q='“học bổng”')['total_hits'], self.get(q='"học bổng"')['total_hits'])
        self.assertIsNone(self.get(q='“hộc bổng”')['suggestion'])
        self.assertEqual(self.get(q='"mật nguyên"')['total_hits'], 0)
        self.assertEqual(self.get(q='mật nguyên')['total_hits'], 1)
