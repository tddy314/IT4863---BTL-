"""Spider for hust.edu.vn and all of its subdomains.

Discovery: seeds -> links in pages, sitemap.xml / RSS, newly seen subdomains.
Scope and URL normalization reuse hust_collect.canonical_url, so the URL set
matches the custom crawler (tracking params removed, login/search pages skipped).

Run (from the scrapy_crawler/ directory):
    scrapy crawl hust
    scrapy crawl hust -s HUST_MAX_PAGES=1000 -s HUST_TIKA_URL=http://127.0.0.1:9998
"""
import gzip
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import scrapy

from hust_collect.__main__ import canonical_url
from hust_collect.processing import is_document, sitemap_links
from hust_scrapy.items import PageItem

HTML_TYPES = ('text/html', 'application/xhtml+xml')
XML_HINTS = (b'<?xml', b'<urlset', b'<sitemapindex', b'<rss', b'<feed')


class HustSpider(scrapy.Spider):
    name = 'hust'
    allowed_domains = ['hust.edu.vn']  # also allows every *.hust.edu.vn subdomain

    def __init__(self, *args, force=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.force = bool(force)  # ignore the revisit schedule (full re-crawl)
        self.pages = 0
        self.per_domain = Counter()
        self.domains = set()

    # ---------- limits ----------
    def _setting(self, name, cast=int):
        return cast(self.settings.get(name))

    def _allow(self, url):
        host = urlsplit(url).hostname
        if host not in self.domains and len(self.domains) >= self._setting('HUST_MAX_DOMAINS'):
            return False
        return (self.pages < self._setting('HUST_MAX_PAGES')
                and self.per_domain[host] < self._setting('HUST_PER_DOMAIN'))

    def _request(self, url, source, depth=0, callback=None, priority=0):
        normalized = canonical_url(url)
        if not normalized or not self._allow(normalized):
            return None
        host = urlsplit(normalized).hostname
        self.domains.add(host)
        self.per_domain[host] += 1
        self.pages += 1
        return scrapy.Request(normalized, callback=callback or self.parse, priority=priority,
                              meta={'hust_url': normalized, 'hust_source': source,
                                    'hust_depth': depth, 'hust_force': self.force},
                              errback=self.on_error)

    # ---------- start ----------
    async def start(self):  # Scrapy >= 2.13
        for request in self.start_requests():
            yield request

    def start_requests(self):
        seeds = Path(self.settings.get('HUST_SEEDS'))
        lines = seeds.read_text(encoding='utf-8').splitlines() if seeds.exists() else ['https://hust.edu.vn/']
        for line in lines:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            url = line if '://' in line else f'https://{line}/'
            yield from self._host_entry(url, 'seed')

    def _host_entry(self, url, source):
        """Home page of a host plus its sitemap."""
        for request in (self._request(url, source, priority=10),
                        self._request(urljoin(url, '/sitemap.xml'), source, priority=5)):
            if request is not None:
                yield request

    # ---------- parsing ----------
    def parse(self, response):
        mime = response.headers.get('Content-Type', b'').decode('latin-1').split(';')[0].strip().lower()
        url = response.meta['hust_url']
        depth = response.meta['hust_depth']
        body = response.body
        cached = response.meta.get('hust_cached', False)
        if cached:
            # Served from the saved copy: it did not use the download budget.
            self.pages -= 1
            self.per_domain[urlsplit(url).hostname] -= 1
        looks_xml = body.lstrip().startswith(XML_HINTS) or response.url.endswith('.xml.gz')

        if not is_document(response.url, mime) and (('xml' in mime and mime != 'application/xhtml+xml') or looks_xml):
            yield from self.parse_sitemap(response, body)
            return

        document = is_document(response.url, mime)
        if not document and mime not in HTML_TYPES and not (not mime and b'<html' in body[:1024].lower()):
            return  # images, archives, etc.

        if not document:
            # Follow links: same host deeper, other subdomains from their home page.
            for href in response.xpath('//a/@href | //link[@rel="alternate" and '
                                       '(@type="application/rss+xml" or @type="application/atom+xml")]/@href').getall():
                target = canonical_url(href, response.url)
                if not target:
                    continue
                host = urlsplit(target).hostname
                if host not in self.domains:
                    yield from self._host_entry(f'https://{host}/', url)
                if depth < self._setting('DEPTH_LIMIT'):
                    request = self._request(target, url, depth + 1,
                                            priority=4 if is_document(target) else 8 - depth)
                    if request is not None:
                        yield request

        if cached:
            return  # unchanged / not due: stored record stays as it is
        yield PageItem(
            url=url, final_url=response.url, source_url=response.meta['hust_source'], depth=depth,
            status=response.status, mime=mime,
            encoding=getattr(response, 'encoding', None) if not document else None,
            etag=response.headers.get('ETag', b'').decode('latin-1') or None,
            last_modified=response.headers.get('Last-Modified', b'').decode('latin-1') or None,
            body=body, is_document=document, record=None)

    def parse_sitemap(self, response, body):
        if body.startswith(b'\x1f\x8b'):
            body = gzip.decompress(body)
        try:
            links = sitemap_links(body)
        except Exception as error:
            self.logger.debug('Not a sitemap %s: %s', response.url, error)
            return
        for link in links:
            request = self._request(urljoin(response.url, link.strip()), response.meta['hust_url'], 0, priority=3)
            if request is not None:
                yield request

    def on_error(self, failure):
        request = failure.request
        self.logger.info('Fetch failed %s: %s', request.url, failure.value)
