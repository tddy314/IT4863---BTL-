"""Run the UTF-8 sample queries and export JSON/CSV results from the Lucene index."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    queries = json.loads((ROOT / 'lucene-search/demo_queries.json').read_text(encoding='utf-8'))
    output = ROOT / 'data/hust/search-output'
    examples = []
    for item in queries:
        path = output / (item['filename'] + '.json')
        result = subprocess.run([sys.executable, 'scripts/lucene.py', 'search',
                                 '--query', item['query'], '--top', '10', '--output', str(path)],
                                cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(result.stderr)
        data = json.loads(path.read_text(encoding='utf-8'))
        if data['query'] != item['query']:
            raise RuntimeError('Query encoding mismatch')
        examples.append(data)
        print(json.dumps({'query': data['query'], 'total_hits': data['total_hits'],
                          'returned': data['returned'],
                          'top_titles': [r['title'] for r in data['results'][:3]]}, ensure_ascii=True))
    (output / 'demo_results.json').write_text(json.dumps(examples, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
