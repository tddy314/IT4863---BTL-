import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # cho phep chay tu bat ky thu muc nao

from hust_collect.anchors import anchor_rejection, build_anchors, link_key, write_anchors
from hust_collect.processing import outgoing_links, tree_for

ROOT = Path(__file__).resolve().parents[1]


def page(url, *links, final_url=None):
    record = {'url': url, 'title': url, 'content': 'nội dung',
              'olinks': [{'atext': text, 'dest': dest, 'etext': text} for text, dest in links]}
    if final_url:
        record['final_url'] = final_url
    return record


class AnchorTests(unittest.TestCase):
    def test_link_key_merges_url_variants(self):
        self.assertEqual(link_key('http://www.hust.edu.vn/tin/'), 'https://hust.edu.vn/tin')
        self.assertEqual(link_key('https://hust.edu.vn/tin#muc-1?utm_source=x'), 'https://hust.edu.vn/tin')
        self.assertEqual(link_key('/b?utm_source=x&id=2', 'https://soict.hust.edu.vn/a/'),
                         'https://soict.hust.edu.vn/b?id=2')
        self.assertIsNone(link_key('https://example.org/'))
        self.assertIsNone(link_key('mailto:a@hust.edu.vn'))

    def test_meaningless_anchors_are_rejected(self):
        for text in ('', 'Xem thêm', 'XEM THÊM »', 'Chi tiết', 'tại đây', 'Read more', '12/05/2026',
                     '»', 'https://hust.edu.vn/a', 'a@hust.edu.vn', 'Trang 2', 'x' * 121):
            self.assertIsNotNone(anchor_rejection(text), text)
        for text in ('Học bổng KKHT', 'Tuyển sinh 2026', 'Trang chủ', 'AI'):
            self.assertIsNone(anchor_rejection(text), text)

    def test_groups_anchor_text_and_inlinks_by_destination(self):
        target = 'https://hust.edu.vn/hoc-bong'
        rows, stats = build_anchors([
            page('https://hust.edu.vn/a', ('Học bổng KKHT', 'http://www.hust.edu.vn/hoc-bong/'),
                 ('Xem thêm', target), ('chính mình', 'https://hust.edu.vn/a#top')),
            page('https://hust.edu.vn/b', ('học bổng kkht', target + '#dieu-kien')),
            page('https://soict.hust.edu.vn/c', ('Thông tin học bổng', target),
                 ('ngoài bộ dữ liệu', 'https://hust.edu.vn/khong-co')),
            page(target),
        ])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['url'], target)
        self.assertEqual(row['inlinks_pages'], 3)  # "Xem thêm" is still a vote
        self.assertEqual(row['inlinks_hosts'], 2)
        self.assertEqual(row['inlinks_external_hosts'], 1)
        texts = {a['text']: a['editorial_pages'] for a in row['anchors']}
        self.assertEqual(len(texts), 2)  # case/accent variants merged, "Xem thêm" dropped
        self.assertEqual(texts['Thông tin học bổng'], 1)
        self.assertEqual(sum(texts.values()), 3)
        self.assertNotIn('Xem thêm', row['anchor_text'])
        self.assertEqual(stats['self_links'], 1)
        self.assertEqual(stats['dest_not_in_collection'], 1)
        self.assertEqual(stats['anchor_rejected_stop_anchor'], 1)

    def test_redirect_alias_maps_to_indexed_url(self):
        rows, _ = build_anchors([
            page('https://hust.edu.vn/old', final_url='https://hust.edu.vn/new'),
            page('https://hust.edu.vn/x', ('Trang mới', 'https://hust.edu.vn/old')),
        ])
        self.assertEqual(rows[0]['url'], 'https://hust.edu.vn/new')

    def test_menu_links_count_once_not_per_page(self):
        pages = [page(f'https://sme.hust.edu.vn/tin-{i}', ('Giới thiệu', 'https://sme.hust.edu.vn/gioi-thieu'),
                      ('Bài liên quan', f'https://sme.hust.edu.vn/tin-{(i + 1) % 30}'))
                 for i in range(30)]
        pages.append(page('https://sme.hust.edu.vn/gioi-thieu'))
        rows = {r['url']: r for r in build_anchors(pages)[0]}
        menu = rows['https://sme.hust.edu.vn/gioi-thieu']
        self.assertEqual(menu['inlinks_pages'], 30)
        self.assertEqual(menu['inlinks_editorial_pages'], 0)
        self.assertEqual(menu['anchor_text'], 'Giới thiệu')
        self.assertTrue(menu['anchors'][0]['template'])
        self.assertEqual(rows['https://sme.hust.edu.vn/tin-1']['inlinks_editorial_pages'], 1)

    def test_anchor_text_repeats_once_per_citing_site(self):
        target = 'https://hust.edu.vn/t'
        hosts = ['hust.edu.vn', 'soict.hust.edu.vn', 'sme.hust.edu.vn', 'seee.hust.edu.vn',
                 'scls.hust.edu.vn', 'fami.hust.edu.vn', 'sep.hust.edu.vn']
        pages = [page(f'https://{host}/s{i}', ('Lịch thi', target)) for host in hosts for i in range(2)]
        row = build_anchors(pages + [page(target)])[0][0]
        self.assertEqual(row['anchors'][0]['editorial_pages'], 14)
        self.assertEqual(row['anchor_text'].count('Lịch thi'), 5)  # 7 sites, capped at 5
        same_site = [page(f'https://hust.edu.vn/s{i}', ('Lịch thi', target)) for i in range(8)]
        self.assertEqual(build_anchors(same_site + [page(target)])[0][0]['anchor_text'], 'Lịch thi')

    def test_image_link_uses_alt_text(self):
        body = ('<html><body><a href="/x"><img src="a.png" alt="Logo SOICT"></a>'
                '<a href="/y" aria-label="Trang chủ"><i class="icon"></i></a></body></html>').encode()
        links = outgoing_links(tree_for(body), 'https://hust.edu.vn/')
        self.assertEqual([link['atext'] for link in links], ['Logo SOICT', 'Trang chủ'])

    def test_cli_reads_json_array_and_jsonl(self):
        records = [page('https://hust.edu.vn/a', ('Học bổng', 'https://hust.edu.vn/b')), page('https://hust.edu.vn/b')]
        with tempfile.TemporaryDirectory() as tmp:
            array, lines = Path(tmp, 'all.json'), Path(tmp, 'documents.jsonl')
            array.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
            lines.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records), encoding='utf-8')
            self.assertEqual(write_anchors(array, Path(tmp, 'a.jsonl'))['anchors_kept'], 1)
            subprocess.run([sys.executable, '-m', 'hust_collect', '--data-dir', tmp, 'anchors'],
                           cwd=ROOT, check=True, capture_output=True)
            row = json.loads(Path(tmp, 'anchors.jsonl').read_text(encoding='utf-8'))
            self.assertEqual(row['anchor_text'], 'Học bổng')


if __name__ == '__main__':
    unittest.main()
