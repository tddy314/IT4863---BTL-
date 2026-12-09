"""Anchor text and in-link counts, built offline from extracted ``olinks``.

Hypothesis 1: a link from page A to page B is a vote for B (counted as in-links).
Hypothesis 2: the anchor text inside <a> describes B (collected per destination).

Input: documents.jsonl or the sample JSON array (url/final_url, olinks[atext,dest]).
Output: one JSON line per destination document that receives at least one link.
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from .processing import fold_text, normalize_text

# Compared after fold_text(): lowercase, accents removed, "đ" -> "d".
STOP_ANCHORS = {
    'xem them', 'xem chi tiet', 'chi tiet', 'tai day', 'bam vao day', 'nhan vao day', 'click vao day',
    'xem tiep', 'doc tiep', 'doc them', 'tiep theo', 'tro ve', 'quay lai', 'quay ve', 'xem tat ca',
    'tat ca', 'trang truoc', 'trang sau', 'trang dau', 'trang cuoi', 'dau trang', 'len dau trang',
    'nhay toi noi dung', 'chuyen den noi dung', 'tai ve', 'tai xuong', 'download', 'tai file',
    'link', 'lien ket', 'here', 'click here', 'read more', 'more', 'see more', 'view more', 'next',
    'previous', 'prev', 'back', 'skip to content', 'top', 'back to top', 'xem', 'tai', 'detail', 'details',
    'facebook', 'youtube', 'twitter', 'zalo', 'linkedin', 'instagram', 'email', 'print', 'in', 'share',
    'chia se', 'in bai viet', 'gui email', 'dang nhap', 'dang ky', 'login', 'logout', 'en', 'vi',
    'english', 'tieng viet', 'vietnamese', 'rss', 'first', 'last', 'older', 'newer', 'xem them tin',
}
MIN_CHARS, MAX_CHARS, MAX_WORDS = 2, 120, 20
REPEAT_CAP = 5  # how many citing sites can repeat one anchor in the indexed field
# A (source host, destination) pair present on this share of the host's pages
# is a menu/header/footer link: it counts once, not once per page.
TEMPLATE_SHARE, TEMPLATE_MIN_PAGES, TEMPLATE_MIN_SOURCES = .1, 20, 5


def link_key(value: str, base: str = '') -> str | None:
    """Comparable key for a link destination or a document URL.

    Reuses the crawler's canonical_url (HUST scope, no fragment/tracking), then
    merges http/https, a leading "www." and a trailing slash.
    """
    from .__main__ import canonical_url  # late import: __main__ imports processing only
    url = canonical_url(value, base)
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname.removeprefix('www.')
    path = parts.path.rstrip('/') or '/'
    return urlunsplit(('https', host, path, parts.query, ''))


# Navigation prefixes put before a real title, e.g. WordPress "Next Next post: <title>".
NAV_PREFIX = re.compile(r'^(?:(?:previous|next|prev|older|newer)(?:\s+(?:previous|next|prev))?\s+(?:post|article|entry)'
                        r'|bài\s+(?:viết\s+)?(?:trước|sau|tiếp theo)|tin\s+(?:trước|sau|tiếp theo))\s*[:：»>-]\s*', re.I)


def clean_anchor(text: str) -> str:
    return NAV_PREFIX.sub('', normalize_text(text)).strip()


def anchor_rejection(text: str) -> str | None:
    """Return why an anchor text carries no description, or None to keep it."""
    if not text:
        return 'empty'
    folded = re.sub(r'[^\w ]+', ' ', fold_text(text)).strip()
    folded = re.sub(r'\s+', ' ', folded)
    if len(text) < MIN_CHARS or not re.search(r'[^\W\d_]', text):
        return 'no_letters_or_too_short'
    if len(text) > MAX_CHARS or len(text.split()) > MAX_WORDS:
        return 'too_long'
    if re.match(r'(?i)^(https?://|www\.)', text) or re.fullmatch(r'\S+@\S+', text):
        return 'url_or_email'
    if folded in STOP_ANCHORS or re.fullmatch(r'(trang|page) \d+', folded):
        return 'stop_anchor'
    return None


def read_records(path: Path):
    """Yield records from a JSON array or JSONL file."""
    with path.open(encoding='utf-8-sig') as stream:
        head = stream.read(1)
        while head and head.isspace():
            head = stream.read(1)
        stream.seek(0)
        if head == '[':
            yield from json.load(stream)
            return
        for line in stream:
            if line.strip():
                yield json.loads(line)


def build_anchors(records) -> tuple[list[dict], dict]:
    records = list(records)
    # Map every alias of an indexed document (url and final_url) to the URL Lucene stores.
    documents = {}
    for record in records:
        target = record.get('final_url') or record.get('url') or ''
        for alias in (record.get('url'), record.get('final_url')):
            key = link_key(alias or '')
            if key and target:
                documents.setdefault(key, target)

    stats = defaultdict(int)
    links = []  # (source key, source host, destination key, anchor text)
    host_pages = defaultdict(set)  # source host -> its documents that have links
    for record in records:
        source = record.get('final_url') or record.get('url') or ''
        source_key = link_key(source)
        if not source_key:
            continue
        source_host = urlsplit(source_key).hostname
        for link in record.get('olinks') or []:
            stats['links_read'] += 1
            host_pages[source_host].add(source_key)
            dest_key = link_key(link.get('dest') or '', source)
            if not dest_key or dest_key not in documents:
                stats['dest_not_in_collection'] += 1
                continue
            if dest_key == source_key:
                stats['self_links'] += 1
                continue
            stats['links_to_collection'] += 1
            links.append((source_key, source_host, dest_key, clean_anchor(link.get('atext') or '')))

    pair_pages = defaultdict(set)
    for source_key, source_host, dest_key, _ in links:
        pair_pages[(source_host, dest_key)].add(source_key)
    template = {pair for pair, sources in pair_pages.items()
                if len(host_pages[pair[0]]) >= TEMPLATE_MIN_PAGES
                and len(sources) >= max(TEMPLATE_MIN_SOURCES, TEMPLATE_SHARE * len(host_pages[pair[0]]))}

    pages = defaultdict(set)      # destination -> all source pages
    editorial = defaultdict(set)  # destination -> source pages outside menus/footers
    hosts = defaultdict(set)      # destination -> source hosts
    # (destination, folded anchor) -> display variants, source hosts, editorial pages, template use
    anchors = defaultdict(lambda: {'forms': defaultdict(int), 'hosts': set(), 'pages': set(), 'template': False})
    for source_key, source_host, dest_key, text in links:
        is_template = (source_host, dest_key) in template
        stats['template_links' if is_template else 'editorial_links'] += 1
        # Hypothesis 1: the link itself is a vote, whatever its text says.
        pages[dest_key].add(source_key)
        hosts[dest_key].add(source_host)
        if not is_template:
            editorial[dest_key].add(source_key)
        reason = anchor_rejection(text)
        if reason:
            stats['anchor_rejected_' + reason] += 1
            continue
        stats['anchors_kept'] += 1
        folded = re.sub(r'\s+', ' ', fold_text(text).strip())
        entry = anchors[(dest_key, folded)]
        entry['forms'][text] += 1
        entry['hosts'].add(source_host)
        if is_template:
            entry['template'] = True
        else:
            entry['pages'].add(source_key)

    by_dest = defaultdict(list)
    for (dest_key, _), entry in anchors.items():
        text = max(entry['forms'].items(), key=lambda item: (item[1], item[0]))[0]
        by_dest[dest_key].append({'text': text, 'editorial_pages': len(entry['pages']),
                                  'template': entry['template'], 'source_hosts': len(entry['hosts'])})

    rows = []
    for dest_key in sorted(pages):
        dest_host = urlsplit(dest_key).hostname
        items = sorted(by_dest.get(dest_key, []),
                       key=lambda a: (-a['editorial_pages'], -a['source_hosts'], a['text']))
        # One repetition per citing site (capped): pages of one site often share
        # "latest news" blocks, so extra pages of the same site add no new evidence.
        field = ' | '.join(' | '.join([a['text']] * min(a['source_hosts'], REPEAT_CAP)) for a in items)
        rows.append({
            'url': documents[dest_key],
            'anchor_text': field,
            'anchors': items,
            'inlinks_pages': len(pages[dest_key]),
            'inlinks_editorial_pages': len(editorial[dest_key]),
            'inlinks_hosts': len(hosts[dest_key]),
            'inlinks_external_hosts': len(hosts[dest_key] - {dest_host}),
        })
    stats.update(documents=len(records), documents_with_inlinks=len(rows), template_pairs=len(template),
                 documents_with_editorial_inlinks=sum(1 for r in rows if r['inlinks_editorial_pages']),
                 documents_with_anchor_text=sum(1 for r in rows if r['anchors']),
                 distinct_destination_anchors=len(anchors))
    return rows, dict(sorted(stats.items()))


def write_anchors(input_path, output_path) -> dict:
    rows, stats = build_anchors(read_records(Path(input_path)))
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    with temporary.open('w', encoding='utf-8', newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    temporary.replace(target)
    stats.update(input=str(input_path), output=str(target))
    return stats
