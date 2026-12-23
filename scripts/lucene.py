"""Build and run the Java Lucene CLI without a global Maven installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / '.tools' / 'lucene' / 'lib'
CLASSES = ROOT / '.tools' / 'lucene' / 'classes'
SOURCE = ROOT / 'lucene-search' / 'src' / 'HustSearch.java'
SOURCES = sorted((ROOT / 'lucene-search' / 'src').glob('*.java'))
ARTIFACTS = [(f'org/apache/lucene/{name}/9.12.3', f'{name}-9.12.3.jar')
             for name in ('lucene-core', 'lucene-analysis-common', 'lucene-queryparser',
                          'lucene-queries', 'lucene-sandbox', 'lucene-suggest')]
ARTIFACTS += [(f'com/fasterxml/jackson/core/{name}/2.18.3', f'{name}-2.18.3.jar')
              for name in ('jackson-core', 'jackson-databind', 'jackson-annotations')]


def jdk():
    candidates = [os.environ.get('JAVA_HOME'), shutil.which('javac')]
    candidates += [Path('C:/Program Files/Android/Android Studio/jbr')]
    candidates += sorted((Path.home() / '.jdks').glob('*'), reverse=True)
    suffix = '.exe' if os.name == 'nt' else ''
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        home = path.parent.parent if path.name in ('javac', 'javac.exe') else path
        if (home / 'bin' / ('javac' + suffix)).is_file():
            return home / 'bin' / ('java' + suffix), home / 'bin' / ('javac' + suffix)
    raise RuntimeError('Khong tim thay JDK 11+. Hay dat JAVA_HOME tro den thu muc JDK.')


def setup():
    LIB.mkdir(parents=True, exist_ok=True)
    for directory, name in ARTIFACTS:
        target = LIB / name
        if target.exists():
            continue
        url = f'https://repo.maven.apache.org/maven2/{directory}/{name}'
        print('Downloading ' + name, flush=True)
        expected = None
        for algorithm in ('sha512', 'sha256', 'sha1'):
            try:
                with urllib.request.urlopen(url + '.' + algorithm, timeout=60) as response:
                    expected = response.read().decode('ascii').split()[0].lower()
                break
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
        if expected is None:
            raise RuntimeError('No published checksum: ' + name)
        temporary = target.with_suffix('.part')
        digest = hashlib.new(algorithm)
        with urllib.request.urlopen(url, timeout=60) as response, temporary.open('wb') as output:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != expected:
            temporary.unlink(missing_ok=True)
            raise RuntimeError('Checksum mismatch: ' + name)
        temporary.replace(target)
    compile_java()


def compile_java():
    java, javac = jdk()
    jars = [LIB / name for _, name in ARTIFACTS]
    if not all(p.is_file() for p in jars):
        raise RuntimeError('Chua co thu vien. Chay: python scripts/lucene.py setup')
    class_file = CLASSES / 'HustSearch.class'
    marker = CLASSES / '.compiled'
    if not class_file.exists() or not marker.exists() or any(p.stat().st_mtime > marker.stat().st_mtime for p in SOURCES):
        CLASSES.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(javac), '--release', '11', '-encoding', 'UTF-8',
                        '-cp', str((LIB / '*').relative_to(ROOT)),
                        '-d', str(CLASSES.relative_to(ROOT)), *[str(p.relative_to(ROOT)) for p in SOURCES]],
                       cwd=ROOT, check=True)
        marker.touch()
    return java


def main():
    p = argparse.ArgumentParser(description='Lucene index/search/export for extracted HUST documents')
    p.add_argument('command', choices=['setup', 'index', 'search', 'stats', 'serve'])
    args, rest = p.parse_known_args()
    if args.command == 'setup':
        if rest:
            p.error('setup takes no additional arguments')
        setup()
        return
    java = compile_java()
    # A UTF-8 JSON argument file avoids Windows native launcher code-page loss
    # for Vietnamese queries and paths, even when the JDK launcher uses ACP.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json',
                                     dir=CLASSES.parent, delete=False) as stream:
        json.dump([args.command, *rest], stream, ensure_ascii=False)
        argument_file = Path(stream.name)
    try:
        nlp_jar = ROOT / '.tools' / 'vncorenlp' / 'VnCoreNLP-1.2.jar'
        classpath = [str(CLASSES.relative_to(ROOT)), str((LIB / '*').relative_to(ROOT))]
        if nlp_jar.is_file():
            classpath.append(str(nlp_jar.relative_to(ROOT)))
        code = subprocess.call([str(java), '-Xmx2g', '-Dfile.encoding=UTF-8', '-cp',
                                os.pathsep.join(classpath),
                                'HustSearch', '--args-file', str(argument_file.relative_to(ROOT))], cwd=ROOT)
    finally:
        argument_file.unlink(missing_ok=True)
    raise SystemExit(code)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
