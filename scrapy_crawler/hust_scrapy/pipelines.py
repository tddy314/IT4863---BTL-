"""Extraction (lxml / Tika) and storage, reusing hust_collect."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from scrapy.exceptions import DropItem

from hust_collect.__main__ import Store, export_data
from hust_collect.processing import (digest, extract_document, extract_html,
                                     fold_text, normalize_text)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class ExtractPipeline:
    """Turn raw bytes into a record: title, content, description, olinks."""

    def __init__(self, settings):
        path = Path(settings.get('HUST_EXTRACTORS'))
        self.config = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        self.min_chars = settings.getint('HUST_MIN_CHARS')
        self.tika_url = settings.get('HUST_TIKA_URL')
        self.tika_timeout = settings.getfloat('HUST_TIKA_TIMEOUT')

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings)

    def process_item(self, item, spider):
        final_url = item['final_url']
        if item['is_document']:
            try:
                record = extract_document(item['body'], final_url, item['mime'],
                                          self.tika_url, self.tika_timeout)
            except Exception as error:  # keep raw file, record the failure
                spider.logger.warning('Extraction failed %s: %s', final_url, error)
                item['record'] = None
                return item
        else:
            config = self.config.get(urlsplit(final_url).hostname, {})
            record = extract_html(item['body'], final_url, config, self.min_chars, item['encoding'])
        if record is not None:
            # Same normalization as hust_collect: keep the original Vietnamese text.
            record['normalized_content'] = normalize_text(record['content']).lower()
            record['folded_content'] = fold_text(record['normalized_content'])
            record['duplicate_group'] = digest(record['normalized_content'].encode('utf-8'))
            record['segmented_content'] = None
            record['segmentation'] = 'not_applied'  # word segmentation happens at index time
            if record.get('description_status'):
                record['description_checked_at'] = utc_now()
            record.update(domain=urlsplit(final_url).hostname, source_url=item['source_url'],
                          final_url=final_url, fetched_at=utc_now(), collector='scrapy')
        item['record'] = record
        return item


class StorePipeline:
    """Persist raw bytes, URL state and documents into crawl.sqlite3; export JSONL at the end."""

    def __init__(self, data_dir, revisit_hours):
        self.data_dir = data_dir
        self.revisit = revisit_hours * 3600
        self.store = None
        self.counts = {'new': 0, 'updated': 0, 'unchanged': 0, 'not_article': 0}

    @classmethod
    def from_crawler(cls, crawler):
        s = crawler.settings
        return cls(s.get('HUST_DATA_DIR'), s.getfloat('HUST_REVISIT_HOURS'))

    def open_spider(self, spider):
        self.store = Store(self.data_dir)

    def process_item(self, item, spider):
        store = self.store
        url = item['url']
        host = urlsplit(url).hostname
        store.discover(host, item['source_url'] or 'seed')
        store.db.execute('INSERT OR IGNORE INTO urls(url,host,source_url,depth,priority) VALUES (?,?,?,?,?)',
                         (url, host, item['source_url'], item['depth'], 8))
        raw_hash, raw_path = store.raw(item['body'])
        store.update(url, state='done', checked_at=utc_now(), http_status=item['status'],
                     etag=item['etag'], last_modified=item['last_modified'],
                     raw_hash=raw_hash, raw_path=raw_path, mime=item['mime'],
                     encoding=item['encoding'], final_url=item['final_url'],
                     next_fetch=time.time() + self.revisit, error=None)
        record = item['record']
        if record is None:
            self.counts['not_article'] += 1
            store.db.commit()
            raise DropItem(f'no article/document text: {url}')
        result = store.document(url, record)
        self.counts[result] += 1
        store.db.commit()
        return {'url': url, 'title': record['title'], 'status': result}

    def close_spider(self, spider):
        self.store.db.commit()
        summary = export_data(self.store)
        spider.logger.info('Documents: %s | export: %s', self.counts, summary)
        self.store.db.close()
