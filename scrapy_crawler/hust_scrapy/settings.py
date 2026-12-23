"""Scrapy settings for the HUST collector."""
from hust_scrapy import PROJECT_ROOT

BOT_NAME = 'hust_scrapy'
SPIDER_MODULES = ['hust_scrapy.spiders']
NEWSPIDER_MODULE = 'hust_scrapy.spiders'

USER_AGENT = 'HustCourseCrawler/1.0 (+Scrapy)'

# Politeness: obey robots.txt, adapt the delay to server latency.
ROBOTSTXT_OBEY = True
DOWNLOAD_DELAY = 2
RANDOMIZE_DOWNLOAD_DELAY = True
CONCURRENT_REQUESTS = 8
CONCURRENT_REQUESTS_PER_DOMAIN = 1
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 2
AUTOTHROTTLE_MAX_DELAY = 30
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0

DOWNLOAD_TIMEOUT = 20
DOWNLOAD_MAXSIZE = 20 * 1024 * 1024
RETRY_TIMES = 2
REDIRECT_MAX_TIMES = 5
DEPTH_LIMIT = 6
DEPTH_PRIORITY = 1  # breadth-first: shallow pages (lists, home pages) first
SCHEDULER_DISK_QUEUE = 'scrapy.squeues.PickleFifoDiskQueue'
SCHEDULER_MEMORY_QUEUE = 'scrapy.squeues.FifoMemoryQueue'

# Crawl limits (same meaning as hust_collect --max-pages / --per-domain / --max-domains).
HUST_MAX_PAGES = 300
HUST_PER_DOMAIN = 20
HUST_MAX_DOMAINS = 150
HUST_REVISIT_HOURS = 24

# Storage and extraction.
HUST_DATA_DIR = str(PROJECT_ROOT / 'data' / 'scrapy')
HUST_SEEDS = str(PROJECT_ROOT / 'seeds.txt')
HUST_EXTRACTORS = str(PROJECT_ROOT / 'extractors.json')
HUST_MIN_CHARS = 200
HUST_TIKA_URL = None  # e.g. 'http://127.0.0.1:9998'
HUST_TIKA_TIMEOUT = 120

DOWNLOADER_MIDDLEWARES = {
    # Conditional GET (ETag / Last-Modified) for periodic re-crawls.
    'hust_scrapy.middlewares.ConditionalGetMiddleware': 560,
}
ITEM_PIPELINES = {
    'hust_scrapy.pipelines.ExtractPipeline': 300,
    'hust_scrapy.pipelines.StorePipeline': 800,
}

LOG_LEVEL = 'INFO'
REQUEST_FINGERPRINTER_IMPLEMENTATION = '2.7'
FEED_EXPORT_ENCODING = 'utf-8'
