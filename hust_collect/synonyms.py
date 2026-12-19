"""Synonym dictionary built offline from the collected pages (no external thesaurus).

Two sources, both read from title + desc + the first CONTENT_CHARS characters of content:

(a) Abbreviations defined in the text itself:
    "Ký túc xá (KTX)", "Công nghệ thông tin (CNTT)"  -> words then (ABBR)
    "KTX (Ký túc xá)"                                 -> ABBR then (words)
    ABBR is 2-8 capital letters; the initials of the N words (accents removed, Đ -> D)
    must spell ABBR. A pair is kept when it occurs in at least MIN_DOCS documents; an
    abbreviation with several meanings keeps only a meaning with at least MIN_SHARE of
    its documents (CHỜ XÁC NHẬN).
    Abbreviations never defined in "(...)" are taken from co-occurrence: ABBR in capitals and a
    word sequence with the same initials in the same document ("KTX" ... "ký túc xá"); the best
    sequence must be in COOC_MIN_SHARE of the ABBR's documents and MIN_SHARE of its candidates.
    An ABBR that is also an ordinary word more often than an abbreviation ("LA"/"là") is dropped.
(b) Spelling variants i/y: syllables that differ only by a final i <-> y with the same tone
    (sĩ/sỹ, kĩ/kỳ, lí/lý, mĩ/mỹ, quí/quý ...), when both forms occur in MIN_DOCS documents.

Output (JSON): {"groups": [{"terms": [...], "source": "abbreviation"|"i_y", "docs": n}], "stats": {...}}
The search server expands queries with these groups at query time (no re-indexing).
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import unicodedata

from .anchors import read_records
from .processing import fold_text

MIN_DOCS = 3          # CHỜ XÁC NHẬN
MIN_SHARE = .6        # CHỜ XÁC NHẬN
COOC_MIN_SHARE = .05  # share of the ABBR's documents that also contain the expansion (CHỜ XÁC NHẬN)
CONTENT_CHARS = 20000
MAX_ABBR = 8

WORD = r'[^\W\d_]+'
# Words immediately before "(ABBR)" (up to MAX_ABBR words, separated by spaces or hyphens).
BEFORE = re.compile(r'((?:' + WORD + r'[ \t\-–]+){1,%d})\(\s*([A-ZĐ]{2,%d})\s*\)' % (MAX_ABBR - 1, MAX_ABBR))
AFTER = re.compile(r'(?<![^\W_])([A-ZĐ]{2,%d})\s*\(\s*([^()\n]{3,100}?)\s*\)' % MAX_ABBR)

ONSETS = ['ngh', 'ng', 'nh', 'ch', 'gh', 'kh', 'ph', 'qu', 'th', 'tr',
          'b', 'c', 'd', 'đ', 'g', 'h', 'k', 'l', 'm', 'n', 'p', 'r', 's', 't', 'v', 'x']
I_FORMS, Y_FORMS = 'iíìỉĩị', 'yýỳỷỹỵ'
# Tone-marked forms only: "mi/my", "hi/hy" without tone are too often other words.
IY = re.compile(r'(?<![^\W\d_])(' + '|'.join(ONSETS) + r')([' + I_FORMS[1:] + Y_FORMS[1:] + r'])(?![^\W\d_])')


def nfc(text: str) -> str:
    return unicodedata.normalize('NFC', text or '')


def initials(words: list[str]) -> str:
    return ''.join(fold_text(w)[:1] for w in words).upper()


def abbreviations(text: str) -> set[tuple[str, str]]:
    """(ABBR, expansion) pairs defined in one text; expansion is lower case, accents kept."""
    pairs = set()
    for m in BEFORE.finditer(text):
        abbr = fold_text(m.group(2)).upper()
        words = re.findall(WORD, m.group(1))
        if len(words) >= len(abbr) and initials(words[-len(abbr):]) == abbr:
            pairs.add((m.group(2), ' '.join(words[-len(abbr):]).lower()))
    for m in AFTER.finditer(text):
        abbr = fold_text(m.group(1)).upper()
        words = re.findall(WORD, m.group(2))
        # The whole parenthesis must be the expansion (no extra words).
        if len(words) == len(abbr) and initials(words) == abbr and not re.search(r'\d', m.group(2)):
            pairs.add((m.group(1), ' '.join(words).lower()))
    # "ABBR" made of the same letters as its expansion, e.g. "Hust (HUST)", is no synonym.
    return {(a, e) for a, e in pairs if fold_text(e).replace(' ', '') != fold_text(a)}


def document_text(record: dict) -> str:
    return '\n'.join([nfc(record.get('title') or ''), nfc(record.get('desc') or ''),
                      nfc((record.get('content') or '')[:CONTENT_CHARS])])


def iter_records(path: Path):
    """Large JSON arrays written one record per line are streamed; other inputs use read_records."""
    streamed = True
    with path.open(encoding='utf-8-sig') as stream:
        if stream.readline().strip() != '[':
            streamed = False
        else:
            count = 0
            for line in stream:
                line = line.strip().rstrip(',')
                if not line or line == ']':
                    continue
                try:
                    if not line.startswith('{'):
                        raise ValueError(line[:40])
                    record = json.loads(line)
                except ValueError:
                    if count:
                        raise
                    streamed = False
                    break
                count += 1
                yield record
    if not streamed:
        # Pretty-printed array or JSONL: the generic reader.
        yield from read_records(path)


UPPER = re.compile(r'[A-ZĐ]{2,%d}' % MAX_ABBR)
# A co-occurring expansion does not start or end with a function word ("sẽ thay đổi", "... and").
EDGE = {'va', 'se', 'cua', 'cac', 'cho', 'la', 'voi', 'thi', 'ma', 'da', 'dang', 'bi', 'duoc', 'nhung',
        'and', 'or', 'of', 'the', 'to', 'in', 'for', 'on', 'with', 'a', 'an', 'by', 'at', 'from'}


def build_synonyms(records) -> dict:
    pair_docs: Counter = Counter()          # (ABBR, folded expansion) defined in "(...)"
    cooc_docs: Counter = Counter()          # (ABBR, folded word sequence) in the same document
    surfaces: dict[tuple[str, str], Counter] = defaultdict(Counter)
    abbr_forms: dict[str, Counter] = defaultdict(Counter)
    upper_docs: Counter = Counter()         # documents with ABBR written in capitals
    other_docs: Counter = Counter()         # documents with the same letters as an ordinary word
    iy_docs: Counter = Counter()
    documents = 0
    for record in records:
        text = document_text(record)
        if not text.strip():
            continue
        documents += 1
        for written, expansion in abbreviations(text):
            abbr = fold_text(written).upper()
            key = (abbr, fold_text(expansion))
            pair_docs[key] += 1
            surfaces[key][expansion] += 1
            abbr_forms[abbr][written] += 1
        iy_docs.update({m.group(0).lower() for m in IY.finditer(text)})
        # (c) Co-occurrence: ABBR and a word sequence with the same initials in one document
        # ("KTX" ... "ký túc xá"), for abbreviations the pages never define explicitly.
        words = re.findall(WORD, text)
        unique = set(words)
        capitals = {w for w in unique if UPPER.fullmatch(w)}
        other_docs.update({w.lower() for w in unique - capitals if len(w) <= MAX_ABBR})
        if not capitals:
            continue
        found = set()
        initials_text = ''.join(fold_text(w[0]).upper() if not UPPER.fullmatch(w) else '#' for w in words)
        for written in capitals:
            abbr = fold_text(written).upper()
            upper_docs[abbr] += 1
            abbr_forms[abbr][written] += 1
            at = initials_text.find(abbr)
            while at >= 0:
                sequence = ' '.join(words[at:at + len(abbr)]).lower()
                key = (abbr, fold_text(sequence))
                edges = key[1].split(' ')
                if key not in found and edges[0] not in EDGE and edges[-1] not in EDGE:
                    found.add(key)
                    surfaces[key][sequence] += 1
                at = initials_text.find(abbr, at + 1)
        cooc_docs.update(found)
    # An abbreviation that is also an ordinary word ("LA"/"là", "THE"/"the", "AI"/"ai") would
    # expand everyday queries: keep it only when the capital form is the more frequent one.
    ordinary: Counter = Counter()
    for word, n in other_docs.items():
        ordinary[fold_text(word).upper()] += n

    def distinct(abbr):
        return upper_docs[abbr] >= ordinary[abbr]

    groups = []
    by_abbr: dict[str, list] = defaultdict(list)
    for (abbr, folded), n in pair_docs.items():
        by_abbr[abbr].append((n, folded))
    ambiguous = ordinary_dropped = 0
    defined = set()
    for abbr, meanings in sorted(by_abbr.items()):
        total = sum(n for n, _ in meanings)
        n, folded = max(meanings)
        if len(meanings) > 1 and n < MIN_SHARE * total:
            ambiguous += 1
            continue
        if n < MIN_DOCS:
            continue
        if not distinct(abbr):
            ordinary_dropped += 1
            continue
        defined.add(abbr)
        expansion = surfaces[(abbr, folded)].most_common(1)[0][0]
        groups.append({'terms': [abbr_forms[abbr].most_common(1)[0][0], expansion], 'source': 'abbreviation', 'docs': n})
    by_abbr = defaultdict(list)
    for (abbr, folded), n in cooc_docs.items():
        by_abbr[abbr].append((n, folded))
    for abbr, meanings in sorted(by_abbr.items()):
        if abbr in defined or upper_docs[abbr] < MIN_DOCS:
            continue
        total = sum(n for n, _ in meanings)
        n, folded = max(meanings)
        # Same document often, and clearly the main reading of these initials (CHỜ XÁC NHẬN).
        if n < MIN_DOCS or n < COOC_MIN_SHARE * upper_docs[abbr] or n < MIN_SHARE * total:
            continue
        if not distinct(abbr):
            ordinary_dropped += 1
            continue
        expansion = surfaces[(abbr, folded)].most_common(1)[0][0]
        groups.append({'terms': [abbr_forms[abbr].most_common(1)[0][0], expansion],
                       'source': 'abbreviation_cooccurrence', 'docs': n, 'abbreviation_docs': upper_docs[abbr]})
    seen = set()
    for word, n in iy_docs.items():
        onset, vowel = word[:-1], word[-1]
        if vowel not in I_FORMS:
            continue
        other = onset + Y_FORMS[I_FORMS.index(vowel)]
        if n >= MIN_DOCS and iy_docs[other] >= MIN_DOCS and word not in seen:
            seen.add(word)
            groups.append({'terms': [word, other], 'source': 'i_y', 'docs': min(n, iy_docs[other]),
                           'docs_each': {word: n, other: iy_docs[other]}})
    groups.sort(key=lambda g: (-g['docs'], g['terms']))
    stats = {'documents_read': documents, 'groups': len(groups),
             'abbreviation_groups': sum(g['source'] == 'abbreviation' for g in groups),
             'abbreviation_cooccurrence_groups': sum(g['source'] == 'abbreviation_cooccurrence' for g in groups),
             'i_y_groups': sum(g['source'] == 'i_y' for g in groups),
             'abbreviation_pairs_seen': len(pair_docs), 'ambiguous_abbreviations_dropped': ambiguous,
             'ordinary_word_abbreviations_dropped': ordinary_dropped,
             'min_docs': MIN_DOCS, 'min_share': MIN_SHARE, 'cooccurrence_min_share': COOC_MIN_SHARE,
             'examples': [' = '.join(g['terms']) for g in groups[:20]]}
    return {'groups': groups, 'stats': stats}


def write_synonyms(input_path, output_path) -> dict:
    result = build_synonyms(iter_records(Path(input_path)))
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + '.part')
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    temporary.replace(target)
    return {**result['stats'], 'output': str(target)}
