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

    def test_description_only_records_are_searchable_and_remain_distinct(self):
        work = self.work / 'descriptions'
        work.mkdir(exist_ok=True)
        source = work / 'documents.jsonl'
        rows = [
            {'url': 'https://hust.edu.vn/desc-a', 'title': '', 'content': '',
             'desc': 'Chương trình học bổng toàn phần', 'link_only': True},
            {'url': 'https://hust.edu.vn/desc-b', 'title': '', 'content': '',
             'desc': 'Chương trình học bổng toàn phần', 'link_only': True},
            {'url': 'https://hust.edu.vn/desc-c', 'title': 'Bài gốc', 'content': 'Nội dung chính',
             'desc': 'Giới thiệu chương trình học bổng'}]
        source.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')
        report = self.call('index', '--input', source, '--index', work / 'index',
                           '--output', work / 'output', '--segmentation', 'none')
        self.assertEqual(report['indexed_documents'], 3)
        self.assertEqual(report['unique_search_results'], 3)
        self.assertEqual(report['content_duplicates_retained'], 0)
        result = self.call('search', '--index', work / 'index', '--query', '"học bổng"',
                           '--output', work / 'results.json')
        self.assertEqual(result['total_hits'], 3)
        self.assertTrue(all('bổng' in r['snippet'] for r in result['results']))
        self.assertTrue(all(r['desc'] for r in result['results']))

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
