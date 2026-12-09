"""Build extract-new: extracted records + backlinks (blink) + description text (desc).

For every outgoing link a -> b in ``olinks`` (b inside the HUST scope, b != a):
  1. b not yet in the collection: add a record for b with url, desc and blink;
     title/content/olinks are left empty because b was never extracted.
  2. b already in the collection: add the backlink to b.blink and the link's
     description to b.desc.
The description of a link is its anchor text (atext); when the anchor carries no
meaning ("Xem thêm", an empty image link...) the parent text (etext) is used if short.
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .anchors import (TEMPLATE_MIN_PAGES, TEMPLATE_MIN_SOURCES, TEMPLATE_SHARE, anchor_rejection,
                      clean_anchor, link_key, read_records)
from .processing import fold_text, normalize_text

MAX_ETEXT = 300        # longer parent text is a whole block/article, not a description
MAX_DESC_ITEMS = 100   # distinct descriptions kept in desc (blink keeps every source)


def describe(atext: str, etext: str) -> tuple[str, str]:
    """Return (description, kind) for one link; kind is atext, etext or none."""
    cleaned = clean_anchor(atext)
    if anchor_rejection(cleaned) is None:
        return cleaned, 'atext'
    if etext and etext != atext and len(etext) <= MAX_ETEXT and re.search(r'[^\W\d_]', etext) \
            and anchor_rejection(etext) in (None, 'too_long'):
        return etext, 'etext'
    return '', 'none'


def build_extract_new(records) -> tuple[list[dict], dict]:
    from .__main__ import canonical_url
    records = [dict(r) for r in records]
    by_key = {}
    for record in records:
        for alias in (record.get('url'), record.get('final_url')):
            key = link_key(alias or '')
            if key:
                by_key.setdefault(key, record)

    stats = defaultdict(int)
    links = []  # (source url, source key, source host, dest key, dest url, atext, etext)
    host_pages = defaultdict(set)
    for record in records:
        source = record.get('final_url') or record.get('url') or ''
        source_key = link_key(source)
        if not source_key:
            continue
        source_host = urlsplit(source_key).hostname
        for link in record.get('olinks') or []:
            stats['links_read'] += 1
            host_pages[source_host].add(source_key)
            dest_url = canonical_url(link.get('dest') or '', source)
            dest_key = link_key(dest_url) if dest_url else None
            if not dest_key:
                stats['links_out_of_scope_or_invalid'] += 1
                continue
            if dest_key == source_key:
                stats['self_links'] += 1
                continue
            links.append((source, source_key, source_host, dest_key, dest_url,
                          normalize_text(link.get('atext') or ''), normalize_text(link.get('etext') or '')))

    # Menu/header/footer links: present on a large share of the source site's pages.
    pair_pages = defaultdict(set)
    for _, source_key, source_host, dest_key, *_ in links:
        pair_pages[(source_host, dest_key)].add(source_key)
    template = {pair for pair, sources in pair_pages.items()
                if len(host_pages[pair[0]]) >= TEMPLATE_MIN_PAGES
                and len(sources) >= max(TEMPLATE_MIN_SOURCES, TEMPLATE_SHARE * len(host_pages[pair[0]]))}

    added = {}
    blinks = defaultdict(dict)  # dest key -> {(source, atext): blink}
    descs = defaultdict(lambda: defaultdict(lambda: {'forms': defaultdict(int), 'pages': set(), 'editorial': set()}))
    for source, source_key, source_host, dest_key, dest_url, atext, etext in links:
        if dest_key not in by_key:
            if dest_key not in added:
                added[dest_key] = {'url': dest_url, 'title': '', 'content': '', 'olinks': []}
                by_key[dest_key] = added[dest_key]
        stats['links_to_new_records' if dest_key in added else 'links_to_existing_records'] += 1
        is_template = (source_host, dest_key) in template
        owner = id(by_key[dest_key])  # url and final_url aliases share one record
        text, kind = describe(atext, etext)
        stats['desc_from_' + kind] += 1
        blink = {'src': source, 'atext': atext, 'etext': etext if len(etext) <= MAX_ETEXT else etext[:MAX_ETEXT] + '…',
                 'template': is_template}
        blinks[owner].setdefault((source, atext), blink)
        if text:
            entry = descs[owner][re.sub(r'\s+', ' ', fold_text(text)).strip()]
            entry['forms'][text] += 1
            entry['pages'].add(source_key)
            if not is_template:
                entry['editorial'].add(source_key)

    output = records + [added[k] for k in sorted(added)]
    for record in output:
        owner = id(record)
        items = sorted(descs.get(owner, {}).values(),
                       key=lambda e: (-len(e['editorial']), -len(e['pages'])))[:MAX_DESC_ITEMS]
        texts = [max(e['forms'].items(), key=lambda item: item[1])[0] for e in items]
        record['desc'] = ' | '.join(texts)
        record['blink'] = sorted(blinks.get(owner, {}).values(), key=lambda b: (b['template'], b['src']))

    stats.update(records_in=len(records), records_added=len(added), records_out=len(output),
                 template_pairs=len(template),
                 records_with_desc=sum(1 for r in output if r.get('desc')),
                 existing_records_with_blink=sum(1 for r in records if r.get('blink')),
                 blinks=sum(len(r.get('blink') or []) for r in output))
    return output, dict(sorted(stats.items()))


def write_extract_new(input_path, output_path) -> dict:
    rows, stats = build_extract_new(read_records(Path(input_path)))
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    jsonl = target.suffix.lower() == '.jsonl'
    with temporary.open('w', encoding='utf-8', newline='\n') as stream:
        # .json: a JSON array (same layout as all_extracted_results.json), one record per line.
        if not jsonl:
            stream.write('[\n')
        for i, row in enumerate(rows):
            if i and not jsonl:
                stream.write(',\n')
            stream.write(json.dumps(row, ensure_ascii=False))
            if jsonl:
                stream.write('\n')
        if not jsonl:
            stream.write('\n]\n')
    temporary.replace(target)
    stats.update(input=str(input_path), output=str(target))
    return stats
