import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # cho phep chay tu bat ky thu muc nao

from hust_collect.enrich import build_extract_new, describe

ROOT = Path(__file__).resolve().parents[1]


def page(url, *links, **fields):
    return {'url': url, 'title': fields.pop('title', url), 'content': fields.pop('content', 'nội dung'),
            'olinks': [{'atext': a, 'dest': d, 'etext': e} for a, d, e in links], **fields}


class ExtractNewTests(unittest.TestCase):
    def test_describe_prefers_atext_then_short_etext(self):
        self.assertEqual(describe('Học bổng KKHT', 'Học bổng KKHT'), ('Học bổng KKHT', 'atext'))
        self.assertEqual(describe('Next Next post: Kinh nghiệm thi TOEIC', ''), ('Kinh nghiệm thi TOEIC', 'atext'))
        self.assertEqual(describe('Xem thêm', 'Hạn nộp hồ sơ học bổng 20/12. Xem thêm'),
                         ('Hạn nộp hồ sơ học bổng 20/12. Xem thêm', 'etext'))
        self.assertEqual(describe('', 'x' * 301), ('', 'none'))
        self.assertEqual(describe('Chi tiết', 'Chi tiết'), ('', 'none'))

    def test_existing_destination_gets_blink_and_desc(self):
        target = 'https://hust.edu.vn/hoc-bong'
        rows, stats = build_extract_new([
            page('https://hust.edu.vn/a', ('Học bổng KKHT', 'http://www.hust.edu.vn/hoc-bong/', 'Đọc: Học bổng KKHT'),
                 ('Xem thêm', target, 'Xem thêm')),
            page('https://soict.hust.edu.vn/b', ('học bổng kkht', target + '#muc', 'học bổng kkht')),
            page(target),
        ])
        self.assertEqual(len(rows), 3)  # no new record
        row = rows[2]
        self.assertEqual(row['desc'], 'Học bổng KKHT')  # variants merged, "Xem thêm" dropped
        self.assertEqual([b['src'] for b in row['blink']],
                         ['https://hust.edu.vn/a', 'https://hust.edu.vn/a', 'https://soict.hust.edu.vn/b'])
        self.assertEqual(row['blink'][0]['etext'], 'Đọc: Học bổng KKHT')
        self.assertEqual(rows[0]['desc'], '')  # fields exist on every record
        self.assertEqual(rows[0]['blink'], [])
        self.assertEqual(stats['records_added'], 0)

    def test_missing_destination_becomes_new_record_with_empty_fields(self):
        rows, stats = build_extract_new([
            page('https://hust.edu.vn/a', ('Lịch thi cuối kỳ', 'https://hust.edu.vn/lich-thi?utm_source=x', ''),
                 ('Facebook', 'https://facebook.com/hust', ''), ('Ảnh', 'https://hust.edu.vn/a.png', '')),
            page('https://hust.edu.vn/b', ('Lịch thi', 'https://hust.edu.vn/lich-thi', '')),
        ])
        self.assertEqual(stats['records_added'], 1)  # external site and image are not added
        new = rows[-1]
        self.assertEqual(new['url'], 'https://hust.edu.vn/lich-thi')
        self.assertEqual((new['title'], new['content'], new['olinks']), ('', '', []))
        self.assertEqual(new['desc'], 'Lịch thi cuối kỳ | Lịch thi')  # ties keep first-seen order
        self.assertEqual(len(new['blink']), 2)

    def test_redirect_alias_and_menu_links(self):
        pages = [page(f'https://sme.hust.edu.vn/tin-{i}', ('Giới thiệu', 'https://sme.hust.edu.vn/old', 'Giới thiệu'))
                 for i in range(30)]
        pages.append(page('https://sme.hust.edu.vn/old', final_url='https://sme.hust.edu.vn/gioi-thieu'))
        rows, _ = build_extract_new(pages)
        target = rows[-1]
        self.assertEqual(len(rows), 31)
        self.assertEqual(target['desc'], 'Giới thiệu')
        self.assertEqual(len(target['blink']), 30)
        self.assertTrue(all(b['template'] for b in target['blink']))

    def test_cli_writes_json_array(self):
        records = [page('https://hust.edu.vn/a', ('Học bổng', 'https://hust.edu.vn/b', ''))]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, 'all.json')
            source.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
            subprocess.run([sys.executable, '-m', 'hust_collect', '--data-dir', tmp, 'extract-new',
                            '--input', source], cwd=ROOT, check=True, capture_output=True)
            rows = json.loads(Path(tmp, 'extract-new.json').read_text(encoding='utf-8'))
            self.assertEqual([r['url'] for r in rows], ['https://hust.edu.vn/a', 'https://hust.edu.vn/b'])
            self.assertEqual(rows[1]['desc'], 'Học bổng')


if __name__ == '__main__':
    unittest.main()
