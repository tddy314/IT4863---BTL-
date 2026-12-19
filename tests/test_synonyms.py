import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # cho phep chay tu bat ky thu muc nao

from hust_collect.synonyms import abbreviations, build_synonyms, iter_records

ROOT = Path(__file__).resolve().parents[1]


def page(title, content='', desc=''):
    return {'url': 'https://hust.edu.vn/' + title, 'title': title, 'content': content, 'desc': desc}


class SynonymTests(unittest.TestCase):
    def test_abbreviation_patterns(self):
        pairs = abbreviations('Sinh viên ở Ký túc xá (KTX) học ngành Công nghệ Thông tin (CNTT). '
                              'KTX (Ký túc xá) mới. Đại học Bách khoa Hà Nội (ĐHBKHN). Hust (HUST). '
                              'Phòng Đào tạo (PĐT xem thêm). Mã (AB12).')
        self.assertEqual(pairs, {('KTX', 'ký túc xá'), ('CNTT', 'công nghệ thông tin'),
                                 ('ĐHBKHN', 'đại học bách khoa hà nội')})

    def test_defined_abbreviations_need_three_documents_and_a_main_meaning(self):
        rows = [page(f'a{i}', 'Đăng ký Ký túc xá (KTX) cho sinh viên.') for i in range(3)]
        rows += [page('b', 'Hội Sinh viên (HSV).'), page('c', 'Hội Sinh viên (HSV).')]  # only 2 documents
        # "TS": two meanings with similar counts -> ambiguous, dropped.
        rows += [page(f't{i}', 'Tiến sĩ (TS) và ' + ('Thạc sĩ (TS)' if i % 2 else 'Tiến sĩ (TS)')) for i in range(6)]
        rows += [page(f's{i}', 'Thạc sĩ (TS) mới') for i in range(4)]
        groups = {tuple(g['terms']): g for g in build_synonyms(rows)['groups']}
        self.assertEqual(groups[('KTX', 'ký túc xá')]['source'], 'abbreviation')
        self.assertEqual(groups[('KTX', 'ký túc xá')]['docs'], 3)
        self.assertFalse(any(t[0] in ('HSV', 'TS') for t in groups))

    def test_cooccurrence_and_ordinary_words(self):
        # Never defined in "(...)", but CNTT and "công nghệ thông tin" share documents.
        rows = [page(f'c{i}', f'Ngành công nghệ thông tin tuyển sinh. Sinh viên CNTT năm {i}.') for i in range(4)]
        rows += [page('x', 'CNTT khác')]
        # "LA" (capitals) vs "là": the ordinary word is more frequent -> no synonym.
        rows += [page(f'l{i}', 'Learning Agreement (LA) là văn bản. Đây là mẫu, đó là quy định.') for i in range(3)]
        rows += [page(f'm{i}', 'Đây là trang thứ ' + str(i)) for i in range(5)]
        result = build_synonyms(rows)
        groups = {tuple(g['terms']): g for g in result['groups']}
        self.assertEqual(groups[('CNTT', 'công nghệ thông tin')]['source'], 'abbreviation_cooccurrence')
        self.assertEqual(groups[('CNTT', 'công nghệ thông tin')]['docs'], 4)
        self.assertFalse(any(t[0] == 'LA' for t in groups))
        self.assertGreaterEqual(result['stats']['ordinary_word_abbreviations_dropped'], 1)

    def test_i_y_spellings_with_tone(self):
        rows = [page(f'a{i}', 'Thạc sĩ và kĩ sư') for i in range(3)]
        rows += [page(f'b{i}', 'Thạc sỹ, kỹ sư, tai và tay, mi và my') for i in range(3)]
        rows += [page('c', 'quí'), page('d', 'quý')]  # fewer than 3 documents each
        terms = {tuple(g['terms']) for g in build_synonyms(rows)['groups'] if g['source'] == 'i_y'}
        self.assertEqual(terms, {('sĩ', 'sỹ'), ('kĩ', 'kỹ')})

    def test_streamed_array_and_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'extract-new.json'
            rows = [page(f'a{i}', 'Ký túc xá (KTX) mở đăng ký.') for i in range(3)]
            source.write_text('[\n' + ',\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n]\n', encoding='utf-8')
            self.assertEqual(len(list(iter_records(source))), 3)
            pretty = Path(temp) / 'pretty.json'
            pretty.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
            self.assertEqual(len(list(iter_records(pretty))), 3)
            out = Path(temp) / 'synonyms.json'
            subprocess.run([sys.executable, '-m', 'hust_collect', '--data-dir', temp, 'synonyms',
                            '--input', str(source), '--output', str(out)], cwd=ROOT, check=True, capture_output=True)
            data = json.loads(out.read_text(encoding='utf-8'))
            self.assertEqual(data['groups'][0]['terms'], ['KTX', 'ký túc xá'])
            self.assertEqual(data['stats']['groups'], 1)


if __name__ == '__main__':
    unittest.main()
