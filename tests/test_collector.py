import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hust_collect.__main__ import Crawler, FetchError, Store, canonical_url, collect_descriptions, export_data, parser, seed_reference
from hust_collect.processing import (extract_html, extract_description, description_from_metadata,
                                     pdf_metadata, fold_text, outgoing_links, sitemap_links, tree_for)


def article(text='Thông báo học bổng dành cho sinh viên. ' * 12, links=''):
    return (f'<html><head><meta charset="utf-8"></head><body><nav>MENU KHÔNG LẤY</nav>'
            f'<h1>Học bổng Đại học Bách khoa</h1><time datetime="2026-11-01"></time>'
            f'<div id="bodytext"><p>{text}</p></div>{links}<footer>FOOTER</footer></body></html>').encode()


class Response:
    def __init__(self, status=200, body=b'', headers=None):
        self.status_code, self.body = status, body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.body


class Session:
    def __init__(self, routes):
        self.routes, self.headers, self.calls = routes, {}, []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.routes.get(url, Response(404))
        if isinstance(result, list):
            return result.pop(0)
        return result


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.args = parser().parse_args(['crawl', '--delay', '0', '--extractors', '', '--max-pages', '8'])

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def row(self, url):
        return self.store.db.execute('SELECT * FROM urls WHERE url=?', (url,)).fetchone()

    def test_scope_and_normalization(self):
        for url in ('https://hust.edu.vn.evil.test/', 'https://evilhust.edu.vn/',
                    'https://hust.edu.vn@evil.test/', 'https://*.hust.edu.vn/',
                    'https://hust.edu.vn:8080/', 'javascript:alert(1)', 'https://hust.edu.vn/a.png'):
            self.assertIsNone(canonical_url(url), url)
        self.assertEqual(canonical_url('/tin?page=2&utm_source=foo#frag', 'https://A.HUST.EDU.VN/'),
                         'https://a.hust.edu.vn/tin?page=2')

    def test_new_only_skips_revisits_and_retries(self):
        crawler = Crawler(self.store, self.args, Session({}))
        urls = ['https://hust.edu.vn/pending', 'https://hust.edu.vn/fetched',
                'https://hust.edu.vn/retry', 'https://other.hust.edu.vn/fetched']
        for url in urls:
            crawler.enqueue(url)
        for url, state in zip(urls[1:], ['fetched', 'retry', 'fetched']):
            self.store.update(url, state=state, next_fetch=0)
        self.args.new_only = True
        with patch.object(crawler, 'visit', return_value='new') as visit:
            self.assertEqual(crawler.run(), {'new': 1})
            self.assertEqual([call.args[0]['url'] for call in visit.call_args_list], [urls[0]])
        self.args.new_only = False
        with patch.object(crawler, 'visit', return_value='unchanged') as visit:
            self.assertEqual(crawler.run(), {'unchanged': 4})
            self.assertEqual(visit.call_count, 4)

    def test_robots_failure_cooldown_and_recovery(self):
        origin = 'https://hust.edu.vn'
        session = Session({origin + '/robots.txt': [
            Response(503), Response(body=b'User-agent: *\nDisallow: /private/')]})
        crawler = Crawler(self.store, self.args, session)
        with patch('hust_collect.__main__.time.monotonic', return_value=100):
            with self.assertRaises(FetchError):
                crawler.rules(origin + '/a')
            with self.assertRaises(FetchError):
                crawler.rules(origin + '/b')
            self.assertEqual(len(session.calls), 1)
            crawler.rules('https://other.hust.edu.vn/a')
            self.assertEqual(len(session.calls), 2)
        with patch('hust_collect.__main__.time.monotonic', return_value=401):
            rules = crawler.rules(origin + '/a')
            self.assertFalse(rules.can_fetch(self.args.user_agent, origin + '/private/a'))
            self.assertEqual(len(session.calls), 3)
            self.assertNotIn(origin, crawler.robots_failures)

    def test_robots_connection_failure_is_cached(self):
        import requests
        crawler = Crawler(self.store, self.args, Session({}))
        with patch.object(crawler.session, 'get', side_effect=requests.ConnectionError('offline')) as get:
            with self.assertRaises(requests.ConnectionError):
                crawler.rules('https://hust.edu.vn/a')
            with self.assertRaises(FetchError):
                crawler.rules('https://hust.edu.vn/b')
            self.assertEqual(get.call_count, 1)

    def test_article_cleaning_and_unicode(self):
        result = extract_html(article(), 'https://hust.edu.vn/a', {}, 200)
        self.assertIn('học bổng', result['content'])
        self.assertNotIn('MENU', result['content'])
        self.assertNotIn('FOOTER', result['content'])
        self.assertEqual(result['published_at'], '2026-11-01')
        # Missing charset must not corrupt UTF-8 Vietnamese.
        bare = article().replace(b'<meta charset="utf-8">', b'')
        self.assertIn('học bổng', extract_html(bare, 'https://hust.edu.vn/a', {}, 200)['content'])
        self.assertEqual(fold_text('Đại học'), 'dai hoc')

    def test_listing_is_not_article(self):
        listing = ('<main><h1>Danh mục</h1>' + '<a href="/a">Tin tuyển sinh mới nhất</a>' * 50 + '</main>').encode()
        self.assertIsNone(extract_html(listing, 'https://hust.edu.vn/', {}, 200))

    def test_source_description_priority_unicode_and_no_body_fallback(self):
        head = ('<meta name=" DESCRIPTION " content="  Mô tả\n học bổng &amp; tuyển sinh.  ">'
                '<meta name="description" content=" "><meta property="og:description" content="OG khác">'
                '<meta name="twitter:description" content="Twitter khác">')
        body = article().replace(b'</head>', head.encode('utf-8') + b'</head>')
        record = extract_html(body, 'https://hust.edu.vn/a', {}, 200)
        self.assertEqual(record['description'], 'Mô tả học bổng & tuyển sinh.')
        self.assertEqual(record['description_source'], 'description')
        self.assertEqual(record['description_status'], 'found')
        self.assertEqual(extract_description(article())['description_status'], 'not_provided')
        self.assertIsNone(extract_html(article(), 'https://hust.edu.vn/a', {}, 200)['description'])

    def test_source_description_og_twitter_jsonld_and_xpath(self):
        for head, source, expected in [
            ('<meta property="og:description" content="Mô tả OG">', 'og:description', 'Mô tả OG'),
            ('<meta name="twitter:description" content="Mô tả Twitter">', 'twitter:description', 'Mô tả Twitter'),
            ('<script type="application/ld+json">' + json.dumps({'@graph': [
                {'@type': 'NewsArticle', 'description': 'Mô tả JSON-LD'}]}) + '</script>', 'jsonld:description', 'Mô tả JSON-LD'),
        ]:
            with self.subTest(source=source):
                body = ('<html><head>' + head + '</head><body>Nội dung khác</body></html>').encode()
                result = extract_description(body)
                self.assertEqual(result['description'], expected)
                self.assertEqual(result['description_source'], source)
        result = extract_description('<p id="summary">Mô tả riêng</p>'.encode(),
                                     config={'description_xpath': '//*[@id="summary"]'})
        self.assertEqual(result['description'], 'Mô tả riêng')
        self.assertEqual(result['description_source'], 'configured_xpath')

    def test_description_from_document_metadata_does_not_use_title_or_keywords(self):
        result = description_from_metadata({'dc:description': [' ', 'Mô tả tài liệu'], 'title': 'Tiêu đề'})
        self.assertEqual(result['description'], 'Mô tả tài liệu')
        self.assertEqual(result['description_source'], 'dc:description')
        self.assertIsNone(description_from_metadata({'title': 'Tiêu đề', 'dc:subject': 'Từ khóa', 'keywords': 'AI'})['description'])
        import io
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_metadata({'/Subject': 'Mô tả PDF của tác giả'})
        output = io.BytesIO()
        writer.write(output)
        fields = description_from_metadata(pdf_metadata(output.getvalue()))
        self.assertEqual(fields['description'], 'Mô tả PDF của tác giả')
        self.assertEqual(fields['description_source'], '/Subject')

    def test_backfill_descriptions_is_offline_preserves_body_and_exports_best_alias(self):
        for suffix, with_description in [('a', False), ('b', True), ('missing', False)]:
            url = 'https://hust.edu.vn/' + suffix
            self.store.enqueue(url)
            record = {'title': 'Bài viết', 'content': 'Nội dung thật, không được thay đổi.',
                      'final_url': 'https://hust.edu.vn/shared' if suffix != 'missing' else url,
                      'fetched_at': '2026-01-01T00:00:00Z', 'file_type': 'html'}
            self.store.document(url, record)
            if suffix != 'missing':
                body = article()
                if with_description:
                    body = body.replace(b'</head>', '<meta name="description" content="Mô tả từ nguồn"></head>'.encode())
                _, raw_path = self.store.raw(body)
                self.store.update(url, raw_path=raw_path, mime='text/html')
        self.store.db.commit()
        with patch('requests.sessions.Session.request', side_effect=AssertionError('No network')) as request:
            result = collect_descriptions(self.store)
        request.assert_not_called()
        self.assertEqual(result['checked'], 3)
        self.assertEqual(result['statuses'], {'not_provided': 1, 'found': 1, 'unavailable': 1})
        for row in self.store.db.execute('SELECT record FROM documents'):
            record = json.loads(row['record'])
            self.assertEqual(record['content'], 'Nội dung thật, không được thay đổi.')
            self.assertEqual(record['fetched_at'], '2026-01-01T00:00:00Z')
        exported = export_data(self.store)
        records = json.loads(Path(exported['sample_format_output']).read_text(encoding='utf-8'))
        shared = next(r for r in records if r['url'].endswith('/shared'))
        self.assertEqual(shared['description'], 'Mô tả từ nguồn')
        self.assertEqual(shared['description_source'], 'description')
        resumed = collect_descriptions(self.store, missing_only=True)
        self.assertEqual(resumed['checked'], 1)
        self.assertEqual(resumed['statuses'], {'unavailable': 1})

    def test_description_change_counts_as_document_update(self):
        url = 'https://hust.edu.vn/a'
        record = {'title': 'Bài viết', 'content': 'Nội dung không đổi', 'description': 'Mô tả ban đầu',
                  'description_source': 'description'}
        self.assertEqual(self.store.document(url, dict(record)), 'new')
        self.assertEqual(self.store.document(url, dict(record)), 'unchanged')
        self.assertEqual(self.store.document(url, {**record, 'description': 'Mô tả được cập nhật'}), 'updated')

    def test_hust_news_bodyhtml_container_without_paragraphs(self):
        body = ('<html><h1>Thông tin tuyển sinh</h1>'
                '<div id="news-bodyhtml" class="bodytext margin-bottom-lg">'
                + 'Thông tin tuyển sinh dành cho sinh viên.<br>' * 15
                + '</div><div class="other-news">Những tin mới hơn</div></html>').encode()
        record = extract_html(body, 'https://hust.edu.vn/vi/news/a.html', {}, 200)
        self.assertIsNotNone(record)
        self.assertNotIn('Những tin mới hơn', record['content'])
        self.assertEqual(record['extraction_method'], 'known_container')

    def test_sitemap_and_feed(self):
        self.assertEqual(sitemap_links(b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://a.hust.edu.vn/a</loc></url></urlset>'),
                         ['https://a.hust.edu.vn/a'])
        self.assertEqual(sitemap_links(b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="https://hust.edu.vn/a"/></entry></feed>'),
                         ['https://hust.edu.vn/a'])

    def test_incremental_updates_and_304(self):
        url = 'https://hust.edu.vn/a'
        session = Session({url: [Response(body=article(), headers={'Content-Type': 'text/html; charset=utf-8', 'ETag': 'v1'}),
                                 Response(304),
                                 Response(body=article('Nội dung đã thay đổi về tuyển sinh. ' * 15), headers={'Content-Type': 'text/html', 'ETag': 'v2'})]})
        crawler = Crawler(self.store, self.args, session)
        crawler.enqueue(url)
        self.assertEqual(crawler.visit(self.row(url)), 'new')
        old_hash = self.store.db.execute('SELECT content_hash FROM documents').fetchone()[0]
        self.assertEqual(crawler.visit(self.row(url)), 'not_modified')
        self.assertEqual(session.calls[-1][1]['headers']['If-None-Match'], 'v1')
        self.assertEqual(crawler.visit(self.row(url)), 'updated')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 1)
        self.assertNotEqual(old_hash, self.store.db.execute('SELECT content_hash FROM documents').fetchone()[0])
        output = export_data(self.store)
        record = json.loads(Path(output['output']).read_text(encoding='utf-8'))
        self.assertEqual(record['segmentation'], 'not_applied')

    def test_new_domain_sitemap_and_persistent_resume(self):
        session = Session({
            'https://hust.edu.vn/robots.txt': Response(body=b'User-agent: *\nSitemap: https://hust.edu.vn/map.xml'),
            'https://hust.edu.vn/map.xml': Response(body=b'<urlset><url><loc>https://b.hust.edu.vn/tin</loc></url></urlset>', headers={'Content-Type': 'application/xml'}),
            'https://hust.edu.vn/': Response(body=article(links='<a href="https://a.hust.edu.vn/tin">Tin</a>'), headers={'Content-Type': 'text/html'}),
            'https://a.hust.edu.vn/': Response(body=article(), headers={'Content-Type': 'text/html'}),
            'https://b.hust.edu.vn/tin': Response(body=article(), headers={'Content-Type': 'text/html'}),
        })
        crawler = Crawler(self.store, self.args, session)
        crawler.enqueue('https://hust.edu.vn/')
        crawler.run()
        hosts = {r[0] for r in self.store.db.execute('SELECT host FROM domains')}
        self.assertIn('a.hust.edu.vn', hosts)
        self.assertIn('b.hust.edu.vn', hosts)
        calls = len(session.calls)
        Crawler(self.store, self.args, session).run()
        self.assertEqual(len(session.calls), calls)

    def test_redirect_scope_and_destination_robots(self):
        url = 'https://hust.edu.vn/a'
        session = Session({url: Response(302, headers={'Location': 'https://example.com/private'})})
        crawler = Crawler(self.store, self.args, session)
        with self.assertRaises(FetchError):
            crawler.request(url)
        self.assertFalse(any('example.com' in u for u, _ in session.calls))
        session.routes[url] = Response(302, headers={'Location': 'https://a.hust.edu.vn/blocked'})
        session.routes['https://a.hust.edu.vn/robots.txt'] = Response(body=b'User-agent: *\nDisallow: /blocked')
        with self.assertRaises(FetchError):
            crawler.request(url)
        self.assertFalse(any(u.endswith('/blocked') for u, _ in session.calls))

    def test_parse_failure_keeps_raw_and_can_reprocess(self):
        url = 'https://hust.edu.vn/a.docx'
        session = Session({url: [Response(body=b'Office bytes', headers={'Content-Type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'ETag': 'v1'}), Response(304)]})
        crawler = Crawler(self.store, self.args, session)
        crawler.enqueue(url)
        self.assertEqual(crawler.visit(self.row(url)), 'parse_error')
        self.assertTrue((self.store.directory / self.row(url)['raw_path']).exists())
        with patch('hust_collect.__main__.extract_document', return_value={
                'title': 'Document', 'content': 'Nội dung tài liệu đủ dài để đánh chỉ mục',
                'kind': 'document', 'file_type': 'docx'}):
            self.assertEqual(crawler.visit(self.row(url)), 'not_modified')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 1)

    def test_temporary_errors_preserve_existing_document(self):
        url = 'https://hust.edu.vn/a'
        session = Session({url: [Response(body=article(), headers={'Content-Type': 'text/html'}), Response(503), Response(404), Response(404), Response(404)]})
        crawler = Crawler(self.store, self.args, session)
        crawler.enqueue(url)
        crawler.visit(self.row(url))
        self.assertEqual(crawler.visit(self.row(url)), 'retry')
        for _ in range(2):
            crawler.visit(self.row(url))
            self.assertEqual(self.store.db.execute('SELECT active FROM documents').fetchone()[0], 1)
        crawler.visit(self.row(url))
        self.assertEqual(self.store.db.execute('SELECT active FROM documents').fetchone()[0], 0)

    def test_reprocess_has_offline_frontier_defaults(self):
        args = parser().parse_args(['reprocess', '--extractors', ''])
        crawler = Crawler(self.store, args)
        self.store.enqueue('https://hust.edu.vn/a')
        crawler.process(self.row('https://hust.edu.vn/a'), article(links='<a href="/b">Tin khác</a>'), 'text/html', 'https://hust.edu.vn/a')
        self.assertIsNotNone(self.row('https://hust.edu.vn/b'))

    def test_outlinks_preserve_external_evidence_without_scheduling(self):
        body = article(links='<p>Xem <a href="https://example.org/a">tài liệu</a> để biết thêm.</p>'
                       '<a href="/b#section">Nội bộ</a><a href="mailto:test@example.org">Mail</a>')
        links = outgoing_links(tree_for(body), 'https://hust.edu.vn/a')
        self.assertEqual(links[0]['atext'], 'tài liệu')
        self.assertEqual(links[0]['etext'], 'Xem tài liệu để biết thêm.')
        self.assertEqual(links[1]['dest'], 'https://hust.edu.vn/b#section')
        self.assertEqual(len(links), 2)
        self.store.enqueue('https://hust.edu.vn/a')
        Crawler(self.store, self.args).process(self.row('https://hust.edu.vn/a'), body, 'text/html', 'https://hust.edu.vn/a')
        self.assertIsNone(self.row('https://example.org/a'))

    def test_reference_schema_export_and_seed_without_copying_content(self):
        reference = Path(self.tmp.name) / 'reference.json'
        reference.write_text(json.dumps([{
            'url': 'https://hust.edu.vn/a', 'title': 'OLD TITLE', 'content': 'OLD CONTENT',
            'olinks': [None, {'atext': 'Trường', 'dest': 'https://a.hust.edu.vn/vi/', 'etext': 'Trường'},
                       {'atext': 'External', 'dest': 'https://example.org', 'etext': ''}]
        }]), encoding='utf-8')
        crawler = Crawler(self.store, self.args)
        seed_reference(crawler, reference)
        self.assertIsNotNone(self.row('https://hust.edu.vn/a'))
        self.assertIsNotNone(self.row('https://a.hust.edu.vn/'))
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 0)
        crawler.process(self.row('https://hust.edu.vn/a'), article(links='<a href="/b">Bài khác</a>'),
                        'text/html', 'https://hust.edu.vn/a')
        result = export_data(self.store)
        exported = json.loads(Path(result['sample_format_output']).read_text(encoding='utf-8'))
        self.assertEqual(list(exported[0]), ['url', 'title', 'description', 'description_source', 'content', 'olinks'])
        self.assertEqual(list(exported[0]['olinks'][0]), ['atext', 'dest', 'etext'])
        self.assertNotEqual(exported[0]['content'], 'OLD CONTENT')

    def test_sample_export_uses_final_url_and_merges_redirect_aliases(self):
        record = {'title': 'Bài viết', 'content': 'Nội dung thật', 'olinks': [],
                  'final_url': 'https://hust.edu.vn/new'}
        self.store.document('https://hust.edu.vn/old-a', dict(record))
        self.store.document('https://hust.edu.vn/old-b', dict(record))
        result = export_data(self.store)
        rows = json.loads(Path(result['sample_format_output']).read_text(encoding='utf-8'))
        self.assertEqual(result['documents'], 2)
        self.assertEqual(result['sample_format_documents'], 1)
        self.assertEqual(rows[0]['url'], 'https://hust.edu.vn/new')


if __name__ == '__main__':
    unittest.main()
