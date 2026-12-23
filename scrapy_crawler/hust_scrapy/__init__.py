"""Scrapy-based collector for hust.edu.vn and its subdomains.

Reuses the extraction and storage code of ``hust_collect`` so the output
(``crawl.sqlite3``, ``raw/``, ``documents.jsonl``) has the same format as the
custom crawler and feeds the same link-enrichment / Lucene pipeline.
"""
import sys
from pathlib import Path

# Make the project root importable so ``hust_collect`` can be reused.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
