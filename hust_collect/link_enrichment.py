"""Build a reproducible search corpus from outgoing links, without HTTP requests."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import re
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from lxml import etree

from .processing import normalize_text, tree_for, outgoing_links

GENERIC = {'xem thêm', 'xem chi tiết', 'chi tiết', 'tại đây', 'xem tại đây', 'read more',
           'more', 'details', 'click here', 'here', 'home', 'trang chủ', 'next', 'previous',
           'tiếp', 'trước', 'đầu trang', 'lên đầu trang', 'nhảy tới nội dung'}


def introduction(link):
    atext = normalize_text(str(link.get('atext') or ''))
    etext = normalize_text(str(link.get('etext') or ''))
    # Punctuation around an anchor does not make it descriptive: "TẠI ĐÂY)", "(Xem thêm)", "[Chi tiết] ›".
    generic = lambda s: re.sub(r'^[\W_]+|[\W_]+$', '', s.casefold()) in GENERIC or bool(re.fullmatch(r'[\W\d_]+', s)) or s.startswith(('http://', 'https://'))
    text, field = (atext, 'atext') if atext else (etext, 'etext')
    if atext and generic(atext) and link.get('context_text_usable', False) and etext != atext and 10 <= len(etext) <= 600 and not generic(etext):
        text, field = etext, 'etext'
    quality = 'useful'
    if not text:
        quality = 'empty'
    elif link.get('context') == 'navigation':
        quality = 'navigation'
    elif generic(text) or len(text) > 2000:
        quality = 'generic'
    return text, field, quality


def saved_links(row, directory):
    url = link_url(row['final_url'] or row['url'])
    try:
        path = (directory / row['raw_path']).resolve()
        if not path.is_relative_to(directory) or not url:
            return None
        body = path.read_bytes()
        if re.search(br'<(?:\w+:)?(?:urlset|sitemapindex|rss|feed)(?:\s|>)', body[:2048], re.I):
            return {'skipped_url': url, 'reason': 'xml_not_html'}
        return url, outgoing_links(tree_for(body, row['encoding']), url, include_context=True)
    except (OSError, ValueError, TypeError, etree.LxmlError):
        return None


def link_url(value, base=''):
    """Normalize link identity without applying crawler scheduling filters."""
    try:
        parts = urlsplit(urljoin(base, value.strip()))
        host = (parts.hostname or '').lower().rstrip('.')
        if parts.scheme.lower() not in ('http', 'https') or not (
                host == 'hust.edu.vn' or host.endswith('.hust.edu.vn')):
            return None
        if parts.username is not None or parts.password is not None:
            return None
        port = parts.port
        netloc = host if port in (None, 80 if parts.scheme.lower() == 'http' else 443) else f'{host}:{port}'
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid')]
        return urlunsplit((parts.scheme.lower(), netloc, parts.path or '/', urlencode(sorted(query)), ''))
    except (ValueError, AttributeError):
        return None


def enrich(source, output, crawl_db=None):
    source, output = Path(source), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    # Disk-backed grouping keeps the large corpus and all backlink evidence out
    # of RAM. The original crawl data and database are never overwritten.
    with tempfile.TemporaryDirectory(prefix='links-', dir=output) as work:
        db = sqlite3.connect(Path(work) / 'links.sqlite3')
        try:
            db.executescript('''
                PRAGMA cache_size=-65536;
                CREATE TABLE docs(url TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE aliases(url TEXT PRIMARY KEY, target TEXT NOT NULL);
                CREATE TABLE edges(target TEXT, source TEXT, text TEXT, field TEXT, quality TEXT,
                    PRIMARY KEY(target,source,text));
                CREATE TABLE sources(url TEXT PRIMARY KEY, kind TEXT);
            ''')
            with source.open(encoding='utf-8') as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    record = json.loads(line)
                    url = link_url(record.get('final_url') or record.get('url') or '')
                    if not url:
                        counts['invalid_source_records'] += 1
                        continue
                    counts['source_records'] += 1
                    # Keep a real crawled document over a previously generated stub.
                    db.execute('INSERT OR IGNORE INTO docs VALUES (?,?)',
                               (url, json.dumps(record, ensure_ascii=False)))
                    for alias in (url, link_url(record.get('url') or '')):
                        if alias:
                            db.execute('INSERT OR REPLACE INTO aliases VALUES (?,?)', (alias, url))
            db.commit()
            raw_db = None
            if crawl_db and Path(crawl_db).is_file():
                raw_db = sqlite3.connect(Path(crawl_db).resolve().as_uri() + '?mode=ro', uri=True)
                raw_db.row_factory = sqlite3.Row
                for row in raw_db.execute('SELECT url,final_url FROM urls WHERE raw_path IS NOT NULL'):
                    alias, target = link_url(row['url']), link_url(row['final_url'] or row['url'])
                    if alias and target:
                        db.execute('INSERT OR IGNORE INTO aliases VALUES (?,?)', (alias, target))
                db.commit()

            def collect(url, links, kind):
                if db.execute('SELECT 1 FROM sources WHERE url=?', (url,)).fetchone():
                    return
                db.execute('INSERT INTO sources VALUES (?,?)', (url, kind))
                for link in links:
                    if not isinstance(link, dict):
                        continue
                    counts['outgoing_links_seen'] += 1
                    dest = link_url(link.get('dest') or '', url)
                    if not dest:
                        counts['out_of_scope_or_filtered_links'] += 1
                        continue
                    alias = db.execute('SELECT target FROM aliases WHERE url=?', (dest,)).fetchone()
                    dest = alias[0] if alias else dest
                    if dest == url:
                        counts['self_links_skipped'] += 1
                        continue
                    text, field, quality = introduction(link)
                    db.execute('INSERT OR IGNORE INTO edges VALUES (?,?,?,?,?)', (dest, url, text, field, quality))
                counts['source_pages_processed'] += 1
                if counts['source_pages_processed'] % 500 == 0:
                    print(f"Collected links from {counts['source_pages_processed']} source pages", flush=True)

            for url, packed in db.execute('SELECT url,record FROM docs ORDER BY url'):
                record = json.loads(packed)
                collect(url, record.get('olinks') or [], 'article')
            if raw_db:
                rows = (dict(row) for row in raw_db.execute('''SELECT url,final_url,raw_path,encoding FROM urls
                    WHERE raw_path IS NOT NULL AND mime IN ('text/html','application/xhtml+xml')
                    AND http_status>=200 AND http_status<400 AND state='fetched' ''')
                        if not db.execute('SELECT 1 FROM sources WHERE url=?', (link_url(row['final_url'] or row['url']),)).fetchone())
                with ThreadPoolExecutor(max_workers=4) as pool:
                    while batch := list(islice(rows, 16)):
                        for result in pool.map(lambda row: saved_links(row, Path(crawl_db).resolve().parent), batch):
                            if isinstance(result, dict):
                                counts['raw_non_html_skipped'] += 1
                            elif result:
                                before = counts['source_pages_processed']
                                collect(result[0], result[1], 'saved_html')
                                counts['additional_html_sources'] += counts['source_pages_processed'] - before
                            else:
                                counts['raw_extraction_errors'] += 1
                        db.commit()
                raw_db.close()
            db.commit()
            db.execute('INSERT OR IGNORE INTO docs SELECT DISTINCT target, ? FROM edges', ('{}',))
            db.commit()
            counts['backlink_evidence'] = db.execute('SELECT COUNT(*) FROM edges').fetchone()[0]
            jsonl = Path(work) / 'documents.jsonl'
            compact = Path(work) / 'all_extracted_results.json'
            with jsonl.open('w', encoding='utf-8') as full, compact.open('w', encoding='utf-8') as array:
                array.write('[\n')
                for url, packed in db.execute('SELECT url,record FROM docs ORDER BY url'):
                    record = json.loads(packed)
                    stub = not record
                    if stub:
                        counts['link_only_records'] += 1
                        record = {'title': '', 'content': '', 'olinks': [], 'kind': 'link_only'}
                    record['url'] = url
                    record['link_only'] = stub
                    record['blink'] = [
                        {'source_url': src, 'text': text, 'text_source': field, 'quality': quality}
                        for src, text, field, quality in db.execute(
                            'SELECT source,text,field,quality FROM edges WHERE target=? ORDER BY source,text', (url,))]
                    texts = dict.fromkeys(b['text'] for b in record['blink'] if b['text'] and b['quality'] == 'useful')
                    record['desc_parts'] = list(texts)
                    record['desc'] = '\n'.join(record['desc_parts'])
                    counts['records_with_desc'] += bool(record['desc'])
                    counts['records_with_backlinks'] += bool(record['blink'])
                    full.write(json.dumps(record, ensure_ascii=False) + '\n')
                    item = {k: record.get(k, '') for k in ('url', 'title', 'content', 'desc')}
                    item.update(olinks=record.get('olinks') or [], blink=record['blink'], desc_parts=record['desc_parts'], link_only=stub)
                    if counts['output_records']:
                        array.write(',\n')
                    array.write(json.dumps(item, ensure_ascii=False))
                    counts['output_records'] += 1
                array.write('\n]\n')
            # Publish only complete exports. A failed rerun retains previous files.
            jsonl.replace(output / jsonl.name)
            compact.replace(output / compact.name)
            with (output / 'link_sources.jsonl').open('w', encoding='utf-8') as stream:
                for url, kind in db.execute('SELECT url,kind FROM sources ORDER BY url'):
                    stream.write(json.dumps(dict(url=url, kind=kind), ensure_ascii=False) + '\n')
        finally:
            db.close()
    report = dict(counts)
    report.update(input=str(source.resolve()), output=str(output.resolve()),
                  scope='hust.edu.vn and subdomains; HTTP(S); fragments/tracking removed; known redirect aliases merged',
                  description_policy='unique atext, fallback etext; retain backlink source; no metadata substitution')
    (output / 'link_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path('data/hust/documents.jsonl'))
    parser.add_argument('--output', type=Path, default=Path('data/hust/hust-news-v1'))
    parser.add_argument('--crawl-db', type=Path, help='Optional crawl.sqlite3: include links from saved non-article HTML')
    args = parser.parse_args()
    print(json.dumps(enrich(args.input, args.output, args.crawl_db), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
