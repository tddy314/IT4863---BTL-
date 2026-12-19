"""Compare synonym expansion and pseudo-relevance feedback on simulated judgements.

Calls the running search API (python scripts/app.py serve) for each query in
lucene-search/eval_queries.json with four settings:
    base      syn=0 prf=0   (what was typed only)
    synonyms  syn=1 prf=0
    feedback  syn=0 prf=1   (Rocchio pseudo-relevance feedback)
    both      syn=1 prf=1
and computes P@5, P@10 and MAP@10. Relevance is SIMULATED by rules (phrases in title,
desc or URL, or a website), not by human judgement. AP@10 is normalised by the number of
relevant results found in the pooled top 10 of all four settings (at most 10).
Output: data/hust/search-output/eval_feedback.json and .csv
"""
from __future__ import annotations
import argparse
import csv
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlencode, unquote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = {'base': {'syn': '0', 'prf': '0'}, 'synonyms': {'syn': '1', 'prf': '0'},
           'feedback': {'syn': '0', 'prf': '1'}, 'both': {'syn': '1', 'prf': '1'}}


def fold(text: str) -> str:
    text = unicodedata.normalize('NFD', (text or '').lower().replace('đ', 'd').replace('Đ', 'd'))
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def contains(haystack: str, phrase: str) -> bool:
    return f' {fold(phrase)} ' in f' {haystack} '


def relevant(item: dict, rule: dict) -> bool:
    if item.get('domain') in rule.get('hosts', []):
        return True
    text = fold(' '.join([item.get('title') or '', item.get('desc') or '', unquote(item.get('url') or '')]))
    if not any(contains(text, p) for p in rule['any']):
        return False
    return all(any(contains(text, p) for p in group) for group in rule.get('all', []))


def search(base: str, query: str, settings: dict) -> dict:
    with urlopen(base + '/api/search?' + urlencode({'q': query, 'size': 10, 'exact': '1', **settings}), timeout=60) as r:
        return json.load(r)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--base', default='http://127.0.0.1:8080')
    p.add_argument('--queries', default=str(ROOT / 'lucene-search/eval_queries.json'))
    p.add_argument('--output', default=str(ROOT / 'data/hust/search-output/eval_feedback'))
    args = p.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    spec = json.loads(Path(args.queries).read_text(encoding='utf-8'))
    rows, details = [], []
    for rule in spec['queries']:
        runs = {name: search(args.base, rule['query'], s) for name, s in CONFIGS.items()}
        judged = {name: [relevant(item, rule) for item in data['results'][:10]] for name, data in runs.items()}
        pool = {item['id'] for name, data in runs.items() for item, ok in zip(data['results'], judged[name]) if ok}
        for name, data in runs.items():
            marks = judged[name]
            hits, total = 0, 0.0
            for rank, ok in enumerate(marks, 1):
                if ok:
                    hits += 1
                    total += hits / rank
            row = {'query': rule['query'], 'config': name, 'total_hits': data['total_hits'],
                   'p_at_5': sum(marks[:5]) / 5, 'p_at_10': sum(marks) / 10,
                   'ap_at_10': total / min(len(pool), 10) if pool else 0.0,
                   'synonyms': '; '.join(f"{s['from']}→{', '.join(s['to'])}" for s in data.get('synonyms', [])),
                   'expansion': ', '.join(data.get('expansion', []))}
            rows.append(row)
            details.append({**row, 'top10': [{'title': r['title'], 'url': r['url'], 'relevant': ok}
                                             for r, ok in zip(data['results'], marks)]})
    summary = {}
    for name in CONFIGS:
        mine = [r for r in rows if r['config'] == name]
        summary[name] = {k: round(sum(r[k] for r in mine) / len(mine), 4) for k in ('p_at_5', 'p_at_10', 'ap_at_10')}
        summary[name]['map_at_10'] = summary[name].pop('ap_at_10')
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix('.json').write_text(json.dumps({'note': spec.get('note'), 'configs': CONFIGS, 'summary': summary,
                                                    'queries': details}, ensure_ascii=False, indent=2), encoding='utf-8')
    with out.with_suffix('.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)
    print(f"{'cấu hình':10} {'P@5':>7} {'P@10':>7} {'MAP@10':>7}")
    for name, m in summary.items():
        print(f"{name:10} {m['p_at_5']:7.3f} {m['p_at_10']:7.3f} {m['map_at_10']:7.3f}")
    print('Ghi:', out.with_suffix('.json'), out.with_suffix('.csv'))


if __name__ == '__main__':
    main()
