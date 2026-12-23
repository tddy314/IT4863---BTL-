import scrapy


class PageItem(scrapy.Item):
    """A downloaded page or attachment, before text extraction."""
    url = scrapy.Field()          # canonical URL that was requested
    final_url = scrapy.Field()    # URL after redirects
    source_url = scrapy.Field()   # page where the URL was discovered
    depth = scrapy.Field()
    status = scrapy.Field()
    mime = scrapy.Field()
    encoding = scrapy.Field()
    etag = scrapy.Field()
    last_modified = scrapy.Field()
    body = scrapy.Field()         # raw bytes
    is_document = scrapy.Field()  # PDF / Office / TXT
    record = scrapy.Field()       # filled by ExtractPipeline
