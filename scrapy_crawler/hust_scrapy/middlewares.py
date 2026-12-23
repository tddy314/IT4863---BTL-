"""Incremental re-crawl: send If-None-Match / If-Modified-Since from the SQLite state.

A URL that is not due yet, or answers 304, is served from its saved raw copy
(marked ``hust_cached``) instead of being dropped: the spider still reads its
links, as hust_collect does, so list and home pages keep leading to new
articles on every run. Cached pages are not stored or extracted again.
"""
import sqlite3
import time
from pathlib import Path

from scrapy.exceptions import IgnoreRequest
from scrapy.http import HtmlResponse, Response, XmlResponse


class ConditionalGetMiddleware:
    def __init__(self, data_dir, revisit_hours, stats):
        self.directory = Path(data_dir)
        self.path = self.directory / 'crawl.sqlite3'
        self.revisit = revisit_hours * 3600
        self.stats = stats
        self.db = None

    @classmethod
    def from_crawler(cls, crawler):
        s = crawler.settings
        return cls(s.get('HUST_DATA_DIR'), s.getfloat('HUST_REVISIT_HOURS'), crawler.stats)

    def _row(self, url):
        if self.db is None:
            if not self.path.exists():
                return None
            self.db = sqlite3.connect(self.path, timeout=30)
            self.db.row_factory = sqlite3.Row
        try:
            return self.db.execute('SELECT etag,last_modified,next_fetch,raw_path,mime,final_url,encoding FROM urls WHERE url=?',
                                   (url,)).fetchone()
        except sqlite3.OperationalError:
            return None

    def process_request(self, request, spider):
        url = request.meta.get('hust_url')
        if not url or request.meta.get('hust_force'):
            return None
        row = self._row(url)
        if row is None:
            return None
        if row['next_fetch'] and row['next_fetch'] > time.time():
            self.stats.inc_value('hust/not_due_skipped')
            return self._cached(request, row, 'not due yet')
        if row['etag']:
            request.headers.setdefault('If-None-Match', row['etag'])
        if row['last_modified']:
            request.headers.setdefault('If-Modified-Since', row['last_modified'])
        return None

    def process_response(self, request, response, spider):
        if response.status == 304:
            url = request.meta.get('hust_url')
            self.stats.inc_value('hust/not_modified')
            if url and self.db is not None:
                self.db.execute('UPDATE urls SET state=?, http_status=304, next_fetch=? WHERE url=?',
                                ('done', time.time() + self.revisit, url))
                self.db.commit()
            row = self._row(url) if url else None
            return self._cached(request, row, 'not modified')
        return response

    def _cached(self, request, row, reason):
        """Saved copy of the page for link discovery, or drop the request if none."""
        raw = self.directory / row['raw_path'] if row is not None and row['raw_path'] else None
        if raw is None or not raw.is_file():
            raise IgnoreRequest(f'{reason}, no saved copy: {request.url}')
        mime = row['mime'] or 'text/html'
        url = row['final_url'] or request.url
        request.meta['hust_cached'] = True
        self.stats.inc_value('hust/served_from_cache')
        body = raw.read_bytes()
        headers = {'Content-Type': mime}
        if 'html' in mime:
            return HtmlResponse(url=url, status=200, headers=headers, body=body,
                                encoding=row['encoding'] or 'utf-8', request=request)
        if 'xml' in mime:
            return XmlResponse(url=url, status=200, headers=headers, body=body, request=request)
        return Response(url=url, status=200, headers=headers, body=body, request=request)
