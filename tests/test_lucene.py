"""Offline integration tests against the actual Lucene index and Java CLI.

Run after `python scripts/lucene.py setup`.
"""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / '.tools/lucene/lib'


@unittest.skipUnless((LIB / 'lucene-core-9.12.3.jar').exists(), 'Run scripts/lucene.py setup first')
class LuceneIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=ROOT / 'data', prefix='lucene-test-')
        cls.work = Path(cls.temp.name)
        cls.index = cls.work / 'index'
        cls.output = cls.work / 'output'
        cls.rows = [
            {'url': 'https://soict.hust.edu.vn/a', 'title': 'Học bổng Đại học',
             'content': 'Thông báo học bổng dành cho sinh viên công nghệ thông tin.'},
            {'url': 'http://soict.hust.edu.vn/alias', 'final_url': 'https://soict.hust.edu.vn/a',
             'title': 'Bản sao', 'content': 'Nội dung trùng URL chuyển hướng.'},
            {'url': 'https://sme.hust.edu.vn/b', 'title': 'Thông báo sinh viên',
             'content': 'Sinh viên đăng ký học bổng Đại học và tham gia nghiên cứu.'},
            {'url': 'https://hust.edu.vn/ContentFiles\\tài liệu.pdf', 'title': 'Tuyển sinh',
             'content': 'Hồ sơ xét tuyển vào đại học.'},
            {'url': 'https://evil-hust.edu.vn/a', 'title': 'Học bổng', 'content': 'Ngoài phạm vi.'},
            {'url': 'https://hust.edu.vn/blank', 'title': 'Rỗng', 'content': ''},
        ]
        cls.input = cls.work / 'documents.jsonl'
        cls.input.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in cls.rows), encoding='utf-8')
        cls.report = cls.call('index', '--input', cls.input, '--index', cls.index, '--output', cls.output)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def call(cls, *args, check=True):
        result = subprocess.run([sys.executable, 'scripts/lucene.py', *map(str, args)], cwd=ROOT,
                                text=True, encoding='utf-8', capture_output=True)
        if check and result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1]) if check else result

    def search(self, query, *extra):
        return self.call('search', '--index', self.index, '--query', query,
                         '--output', self.work / 'kết quả.json', *extra)

    def test_index_scope_final_url_deduplication_and_reports(self):
        self.assertEqual(self.report['records_read'], 6)
        self.assertEqual(self.report['indexed_documents'], 3)
        self.assertEqual(self.report['duplicate_final_urls_skipped'], 1)
        self.assertEqual(self.report['invalid_or_out_of_scope_skipped'], 1)
        self.assertEqual(self.report['blank_content_skipped'], 1)
        self.assertEqual(self.report['num_docs'], 3)
        with (self.output / 'terms.csv').open(encoding='utf-8-sig', newline='') as f:
            terms = list(csv.DictReader(f))
        self.assertTrue(any(r['term'] == 'dai' for r in terms))
        if self.report['word_segmentation'].startswith('vncorenlp'):
            self.assertTrue(any(r['field'] == 'content_words' and r['term'] == 'hoc_bong' for r in terms))
            self.assertFalse(any(r['field'].endswith('_words') and r['term'] == '_' for r in terms))

    def test_vietnamese_accents_d_stroke_and_title_boost(self):
        accented = self.search('học bổng đại học')
        plain = self.search('hoc bong dai hoc')
        self.assertEqual(accented['total_hits'], 2)
        self.assertEqual([r['id'] for r in accented['results']], [r['id'] for r in plain['results']])
        self.assertEqual(accented['results'][0]['url'], 'https://soict.hust.edu.vn/a')
        self.assertIn('bổng', accented['results'][0]['snippet'])
        self.assertTrue((self.work / 'kết quả.csv').exists())

    def test_anchor_text_field_and_inlink_boost(self):
        rows = [
            {'url': 'https://hust.edu.vn/p1', 'title': 'Trang một', 'content': 'Thông báo chung về lịch học kỳ một.'},
            {'url': 'https://hust.edu.vn/p2', 'title': 'Trang hai', 'content': 'Thông báo chung về lịch học kỳ hai.'},
        ]
        anchors = [{'url': 'https://hust.edu.vn/p2', 'anchor_text': 'Cổng thông tin việc làm',
                    'inlinks_editorial_pages': 12}]
        source, links = self.work / 'anchor-docs.jsonl', self.work / 'anchors.jsonl'
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        links.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in anchors), encoding='utf-8')
        index = self.work / 'anchor-index'
        report = self.call('index', '--input', source, '--anchors', links, '--index', index,
                           '--output', self.work / 'anchor-output')
        self.assertEqual(report['documents_with_anchor_text'], 1)
        self.assertEqual(report['documents_with_editorial_inlinks'], 1)
        query = lambda text: self.call('search', '--index', index, '--query', text,
                                       '--output', self.work / 'anchor.json')
        # Hypothesis 2: words only in the anchor text find the destination page.
        found = query('việc làm')
        self.assertEqual([r['url'] for r in found['results']], ['https://hust.edu.vn/p2'])
        # Hypothesis 1: equal text, the page with in-links ranks first.
        tied = query('lịch học')
        self.assertEqual([r['url'] for r in tied['results']], ['https://hust.edu.vn/p2', 'https://hust.edu.vn/p1'])
        self.assertEqual(tied['results'][0]['inlinks'], '12')
        missing = self.call('index', '--input', source, '--anchors', self.work / 'none.jsonl', '--index',
                            index, '--output', self.work / 'anchor-output', check=False)
        self.assertNotEqual(missing.returncode, 0)

    def test_extract_new_desc_and_blink(self):
        rows = [
            {'url': 'https://hust.edu.vn/q1', 'title': 'Trang một', 'content': 'Quy định đào tạo kỳ một.',
             'desc': '', 'blink': []},
            {'url': 'https://hust.edu.vn/q2', 'title': 'Trang hai', 'content': 'Quy định đào tạo kỳ hai.',
             'desc': 'Sổ tay sinh viên',
             'blink': [{'src': f'https://hust.edu.vn/s{i}', 'atext': 'Sổ tay sinh viên', 'etext': '', 'template': False}
                       for i in range(3)] + [{'src': 'https://hust.edu.vn/m', 'atext': 'x', 'etext': '', 'template': True}]},
            {'url': 'https://hust.edu.vn/chua-thu-thap', 'title': '', 'content': '', 'olinks': [],
             'desc': 'Lịch thi cuối kỳ', 'blink': [{'src': 'https://hust.edu.vn/q1', 'atext': 'Lịch thi cuối kỳ'}]},
        ]
        source = self.work / 'extract-new.jsonl'
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        index = self.work / 'extract-index'
        report = self.call('index', '--input', source, '--index', index, '--output', self.work / 'extract-output')
        self.assertEqual(report['indexed_documents'], 3)
        self.assertEqual(report['documents_desc_only'], 1)
        query = lambda text: self.call('search', '--index', index, '--query', text,
                                       '--output', self.work / 'extract.json')
        only_desc = query('lịch thi')['results']
        self.assertEqual([r['url'] for r in only_desc], ['https://hust.edu.vn/chua-thu-thap'])
        self.assertEqual(only_desc[0]['desc'], 'Lịch thi cuối kỳ')
        self.assertIn('Lịch thi', only_desc[0]['snippet'])
        ranked = query('quy định đào tạo')['results']
        self.assertEqual([r['url'] for r in ranked], ['https://hust.edu.vn/q2', 'https://hust.edu.vn/q1'])
        self.assertEqual(ranked[0]['inlinks'], '3')  # menu backlink not counted

    def test_domain_phrase_and_empty_results(self):
        result = self.search('"học bổng"', '--syntax', '--domain', 'sme.hust.edu.vn')
        self.assertEqual(result['total_hits'], 1)
        self.assertEqual(result['results'][0]['domain'], 'sme.hust.edu.vn')
        self.assertEqual(self.search('xyzzynotpresent')['results'], [])
        self.assertNotEqual(self.call('search', '--index', self.index, '--query', '', check=False).returncode, 0)

    def test_array_input_rebuild_and_failed_build_rollback(self):
        work = self.work / 'array'
        work.mkdir(exist_ok=True)
        source = work / 'records.json'
        source.write_text(json.dumps(self.rows, ensure_ascii=False), encoding='utf-8')
        target = work / 'index'
        report = self.call('index', '--input', source, '--index', target, '--output', work / 'output')
        self.assertEqual(report['num_docs'], 3)
        source.write_text(json.dumps(self.rows[:1], ensure_ascii=False), encoding='utf-8')
        report = self.call('index', '--input', source, '--index', target, '--output', work / 'output')
        self.assertEqual(report['num_docs'], 1)
        source.write_text('[{"url":"https://hust.edu.vn/new","content":"Nội dung mới"},', encoding='utf-8')
        self.assertNotEqual(self.call('index', '--input', source, '--index', target,
                                     '--output', work / 'output', check=False).returncode, 0)
        stats = self.call('stats', '--index', target)
        self.assertEqual(stats['num_docs'], 1)

    def test_long_document_tail_remains_searchable(self):
        work = self.work / 'long'
        work.mkdir(exist_ok=True)
        source = work / 'document.jsonl'
        source.write_text(json.dumps({'url': 'https://hust.edu.vn/long.pdf',
            'title': 'Long document', 'content': ('example ' * 13000) + 'tailuniqueword'},
            ensure_ascii=False), encoding='utf-8')
        report = self.call('index', '--input', source, '--index', work / 'index', '--output', work / 'output')
        if report['word_segmentation'].startswith('vncorenlp'):
            self.assertEqual(report['documents_with_limited_word_boost'], 1)
        result = self.call('search', '--index', work / 'index', '--query', 'tailuniqueword',
                           '--output', work / 'tail.json')
        self.assertEqual(result['total_hits'], 1)

    def test_cli_collapses_normalized_copies_but_preserves_different_articles(self):
        work = self.work / 'duplicates'
        work.mkdir(exist_ok=True)
        first = {'url': 'https://soict.hust.edu.vn/article', 'title': 'Học bổng',
                 'content': 'Thông báo học bổng dành cho sinh viên năm 2026.'}
        rows = [first,
            {**first, 'url': 'http://soict.hust.edu.vn/article?page=1'},
            {**first, 'url': 'https://sme.hust.edu.vn/copy', 'content': first['content'].upper() + '\n...'},
            {**first, 'url': 'https://soict.hust.edu.vn/other', 'content': 'Học bổng nghiên cứu có điều kiện khác năm 2027.'}]
        source = work / 'documents.jsonl'
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        report = self.call('index', '--input', source, '--index', work / 'index',
                           '--output', work / 'out', '--segmentation', 'none')
        self.assertEqual(report['num_docs'], 4)
        self.assertEqual(report['unique_search_results'], 2)
        result = self.call('search', '--index', work / 'index', '--query', 'học bổng', '--output', work / 'results.json')
        self.assertEqual(result['total_hits'], 2)
        self.assertEqual(result['matched_documents'], 4)
        self.assertEqual(result['duplicates_hidden'], 2)
        self.assertEqual(sorted(r['duplicate_count'] for r in result['results']), [1, 3])


if __name__ == '__main__':
    unittest.main()
