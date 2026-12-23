import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys

from hust_collect.link_enrichment import enrich, introduction, link_url
from hust_collect.__main__ import Store


class LinkEnrichmentTests(unittest.TestCase):
    def test_saved_listing_links_and_quality_are_included_without_http(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / 'documents.jsonl'
            source.write_text(json.dumps({'url': 'https://hust.edu.vn/a', 'content': 'Original', 'olinks': []}), encoding='utf-8')
            store = Store(root)
            store.enqueue('https://hust.edu.vn/list')
            _, path = store.raw('''<html><nav><a href="/menu">Tin menu</a></nav><main>
                <a href="/b">Học bổng toàn phần</a><a href="/c">Xem thêm</a>
                <p>Hướng dẫn tuyển sinh: <a href="/d">Chi tiết</a></p></main></html>'''.encode())
            store.update('https://hust.edu.vn/list', raw_path=path, mime='text/html', encoding='utf-8',
                         final_url='https://hust.edu.vn/list', http_status=200, state='fetched')
            store.enqueue('https://hust.edu.vn/sitemap.xml')
            _, xml_path = store.raw(b'<?xml version="1.0"?><urlset><url><loc>https://hust.edu.vn/b</loc></url></urlset>')
            store.update('https://hust.edu.vn/sitemap.xml', raw_path=xml_path, mime='text/html', encoding='utf-8',
                         final_url='https://hust.edu.vn/sitemap.xml', http_status=200, state='fetched')
            store.db.commit(); store.db.close()
            report = enrich(source, root / 'out', root / 'crawl.sqlite3')
            records = {r['url']: r for r in map(json.loads, (root / 'out/documents.jsonl').read_text(encoding='utf-8').splitlines())}
            self.assertEqual(report['additional_html_sources'], 1)
            self.assertEqual(report['raw_non_html_skipped'], 1)
            self.assertEqual(report.get('raw_extraction_errors', 0), 0)
            self.assertEqual(records['https://hust.edu.vn/b']['desc_parts'], ['Học bổng toàn phần'])
            self.assertEqual(records['https://hust.edu.vn/b']['blink'][0]['source_url'], 'https://hust.edu.vn/list')
            self.assertEqual(records['https://hust.edu.vn/menu']['desc'], '')
            self.assertEqual(records['https://hust.edu.vn/menu']['blink'][0]['quality'], 'navigation')
            self.assertEqual(records['https://hust.edu.vn/c']['desc'], '')
            self.assertIn('Hướng dẫn tuyển sinh', records['https://hust.edu.vn/d']['desc'])

    def test_generic_anchors_with_surrounding_punctuation(self):
        for text in ['TẠI ĐÂY)', '(Xem thêm)', '[Chi tiết] ›', '“tại đây”', 'Xem thêm...']:
            with self.subTest(text=text):
                self.assertEqual(introduction({'atext': text})[2], 'generic')
        self.assertEqual(introduction({'atext': 'Học bổng (2024)'})[2], 'useful')

    def test_link_identity_is_independent_of_crawl_filters(self):
        self.assertEqual(link_url('/search?q=test&utm_source=x#top', 'https://HUST.edu.vn:443/'),
                         'https://hust.edu.vn/search?q=test')
        self.assertIsNone(link_url('https://hust.edu.vn.evil.com/'))
        self.assertIsNone(link_url('javascript:alert(1)'))

    def test_backlinks_stubs_aliases_scope_and_repeatability(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / 'source.jsonl'
            rows = [
                {'url': 'https://hust.edu.vn/a', 'title': 'A', 'content': 'Original A', 'olinks': [
                    {'dest': '/old-b#section', 'atext': 'Học bổng', 'etext': 'ignored context'},
                    {'dest': '/old-b', 'atext': 'Học bổng'},
                    {'dest': 'https://x.hust.edu.vn/new', 'atext': '', 'etext': 'Giới thiệu tài liệu'},
                    {'dest': 'https://example.com/new', 'atext': 'External'},
                    {'dest': 'https://evil-hust.edu.vn/new', 'atext': 'Bad'},
                    {'dest': '/a#self', 'atext': 'Self'},
                    {'dest': '/empty', 'atext': '', 'etext': ''}]},
                {'url': 'https://hust.edu.vn/old-b', 'final_url': 'https://hust.edu.vn/b',
                 'title': 'B', 'content': 'Original B', 'description': 'Metadata is separate', 'olinks': []},
                {'url': 'https://hust.edu.vn/c', 'title': 'C', 'content': 'Original C', 'olinks': [
                    {'dest': '/b', 'atext': 'Hướng dẫn đăng ký'}]}]
            source.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
            original = source.read_bytes()
            out = root / 'out'
            report = enrich(source, out)
            results = {r['url']: r for r in map(json.loads, (out / 'documents.jsonl').read_text(encoding='utf-8').splitlines())}
            b = results['https://hust.edu.vn/b']
            self.assertEqual(b['content'], 'Original B')
            self.assertEqual(b['description'], 'Metadata is separate')
            self.assertEqual(b['desc'], 'Học bổng\nHướng dẫn đăng ký')
            self.assertEqual(len(b['blink']), 2)
            self.assertEqual(b['blink'][0]['source_url'], 'https://hust.edu.vn/a')
            stub = results['https://x.hust.edu.vn/new']
            self.assertTrue(stub['link_only'])
            self.assertEqual(stub['content'], '')
            self.assertEqual(stub['title'], '')
            self.assertEqual(stub['desc'], 'Giới thiệu tài liệu')
            self.assertEqual(stub['blink'][0]['text_source'], 'etext')
            self.assertEqual(results['https://hust.edu.vn/empty']['desc'], '')
            self.assertEqual(report['link_only_records'], 2)
            self.assertEqual(len(json.loads((out / 'all_extracted_results.json').read_text(encoding='utf-8'))), 5)
            first = (out / 'documents.jsonl').read_bytes()
            enrich(source, out)
            self.assertEqual(first, (out / 'documents.jsonl').read_bytes())
            self.assertEqual(original, source.read_bytes())
            cli = subprocess.run([sys.executable, '-m', 'hust_collect.link_enrichment',
                                  '--input', str(source), '--output', str(root / 'tiếng Việt')],
                                 capture_output=True, encoding='utf-8')
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertEqual(json.loads(cli.stdout)['output_records'], 5)
