"""One entry point for local setup, preparation, search and recurring refresh."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import lucene

NLP_COMMIT = '62bbc58fe5d113c898eae112656be97dcf50b3a0'
NLP_FILES = ['VnCoreNLP-1.2.jar', 'models/wordsegmenter/vi-vocab',
             'models/wordsegmenter/wordsegmenter.rdr', 'LICENSE.md']
# 3.4.0 is distributed as a standalone executable JAR (4.x needs a lib/ tree).
TIKA_VERSION = '3.4.0'
TIKA = ROOT / '.tools/tika' / f'tika-server-standard-{TIKA_VERSION}.jar'
TIKA_URL = 'http://127.0.0.1:9998'


def fetch(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'HustCourseProject/1.0'}), timeout=120)


def download(url, target, expected, algorithm='sha256', git_blob=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    def valid(path):
        if not path.is_file():
            return False
        value = hashlib.new(algorithm)
        if git_blob:
            value.update(f'blob {path.stat().st_size}\0'.encode())
        with path.open('rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                value.update(chunk)
        return value.hexdigest() == expected
    if valid(target):
        return
    print('Downloading ' + target.name, flush=True)
    tmp = target.with_suffix(target.suffix + '.part')
    try:
        with fetch(url) as response, tmp.open('wb') as out:
            while chunk := response.read(1024 * 1024):
                out.write(chunk)
        if not valid(tmp):
            raise RuntimeError('Checksum mismatch: ' + target.name)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def setup():
    lucene.setup()
    with fetch(f'https://api.github.com/repos/vncorenlp/VnCoreNLP/git/trees/{NLP_COMMIT}?recursive=1') as response:
        tree = {item['path']: item['sha'] for item in json.load(response)['tree'] if item['type'] == 'blob'}
    for name in NLP_FILES:
        download(f'https://raw.githubusercontent.com/vncorenlp/VnCoreNLP/{NLP_COMMIT}/{name}',
                 ROOT / '.tools/vncorenlp' / name, tree[name], 'sha1', git_blob=True)
    url = f'https://repo.maven.apache.org/maven2/org/apache/tika/tika-server-standard/{TIKA_VERSION}/{TIKA.name}'
    for algorithm in ('sha512', 'sha256', 'sha1'):
        try:
            with fetch(url + '.' + algorithm) as response:
                checksum = response.read().decode('ascii').split()[0].lower()
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    else:
        raise RuntimeError('No upstream checksum for Tika.')
    download(url, TIKA, checksum, algorithm)
    print('Setup complete: Lucene, VnCoreNLP (wseg), Apache Tika.', flush=True)


def run(*args):
    subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, check=True)


@contextmanager
def pipeline_lock(data):
    """OS lock is released on exit/crash; only one app.py writer per dataset."""
    data.mkdir(parents=True, exist_ok=True)
    with (data / '.pipeline.lock').open('a+b') as stream:
        stream.seek(0)
        if not stream.read(1):
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('Another preparation/refresh is running for this dataset.') from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def tika_ready(url):
    try:
        with urllib.request.urlopen(url.rstrip('/') + '/version', timeout=2) as r:
            return r.status == 200 and b'Tika' in r.read(1000)
    except (OSError, ValueError):
        return False


@contextmanager
def tika_server(data, url):
    if tika_ready(url):
        yield url
        return
    if url != TIKA_URL:
        raise RuntimeError('Cannot connect to the supplied Tika server: ' + url)
    if not TIKA.exists():
        raise RuntimeError('Missing Tika. Run: python scripts/app.py setup')
    java, _ = lucene.jdk()
    with (data / 'tika.log').open('ab') as log:
        process = subprocess.Popen([str(java), '-Xmx1g', '-jar', str(TIKA.relative_to(ROOT)),
                                    '--host', '127.0.0.1', '--port', '9998', '--noFork'],
                                   cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError('Tika did not start. See ' + str(data / 'tika.log'))
                if tika_ready(url):
                    break
                time.sleep(.5)
            else:
                raise RuntimeError('Tika startup timeout. See ' + str(data / 'tika.log'))
            yield url
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()


def build(data, segmentation):
    source = data / 'documents.jsonl'
    if not source.exists():
        raise RuntimeError('No documents.jsonl. Crawl/export your dataset first.')
    # desc (description text) + blink (backlinks) from olinks; adds linked pages
    # that were never extracted. No network access.
    enriched = data / 'extract-new.jsonl'
    run('-m', 'hust_collect', '--data-dir', data, 'extract-new', '--input', source, '--output', enriched)
    # Synonym dictionary (abbreviations, i/y spellings), read by the server at query time.
    run('-m', 'hust_collect', '--data-dir', data, 'synonyms', '--input', enriched, '--output', data / 'synonyms.json')
    run('scripts/lucene.py', 'index', '--input', enriched,
        '--index', data / 'lucene-index', '--output', data / 'search-output',
        '--segmentation', segmentation)


def update(args, data):
    with pipeline_lock(data), tika_server(data, args.tika_url) as url:
        if args.command in ('refresh', 'watch'):
            run('-m', 'hust_collect', '--data-dir', data, 'crawl', '--include-discovered',
                '--max-pages', args.max_pages, '--per-domain', args.per_domain,
                '--max-domains', args.max_domains, '--tika-url', url)
        else:
            run('-m', 'hust_collect', '--data-dir', data, 'reprocess', '--documents-only', '--tika-url', url)
        build(data, 'vncorenlp')
        print('Dataset prepared and search index committed.', flush=True)


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['setup', 'prepare', 'index', 'serve', 'refresh', 'watch'])
    p.add_argument('--data-dir', type=Path, default=Path('data/hust'))
    p.add_argument('--port', type=int, default=8080)
    p.add_argument('--segmentation', choices=['auto', 'none', 'vncorenlp'], default='vncorenlp')
    p.add_argument('--tika-url', default=TIKA_URL)
    p.add_argument('--interval-hours', type=float, default=24)
    p.add_argument('--max-pages', type=int, default=300)
    p.add_argument('--per-domain', type=int, default=20)
    p.add_argument('--max-domains', type=int, default=150)
    args = p.parse_args()
    if args.interval_hours <= 0 or not 1 <= args.port <= 65535 or min(args.max_pages, args.per_domain, args.max_domains) <= 0:
        p.error('Numeric options must be positive; port must be between 1 and 65535.')
    os.chdir(ROOT)
    data = args.data_dir.resolve()
    if args.command == 'setup':
        setup()
    elif args.command == 'serve':
        run('scripts/lucene.py', 'serve', '--index', data / 'lucene-index', '--port', args.port)
    elif args.command == 'index':
        with pipeline_lock(data):
            build(data, args.segmentation)
    elif args.command == 'watch':
        while True:
            try:
                update(args, data)
            except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
                print('Refresh failed; keeping current search index: ' + str(exc), file=sys.stderr, flush=True)
            print(f'Next refresh in {args.interval_hours} hours. Ctrl+C to stop.', flush=True)
            time.sleep(args.interval_hours * 3600)
    else:
        update(args, data)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nStopped.')
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
