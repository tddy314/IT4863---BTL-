# Thu thập bài viết và tài liệu HUST

## Ứng dụng hoàn chỉnh: HUST Search

Giao diện tiếng Việt tối giản, dùng được trên máy tính và điện thoại. Có tìm kiếm
có dấu/không dấu, tìm nguyên câu bằng cú pháp `"..."`, gợi ý sửa lỗi chính tả
("Có phải bạn muốn tìm…"), tô từ khóa, lọc website và HTML/PDF/tài liệu khác, khớp tất cả từ
hoặc ít nhất một từ; phân trang, đọc văn bản trong cửa sổ xem trước,
mở website gốc và tải kết quả JSON/CSV. Trạng thái URL được giữ khi tải lại/chia sẻ.

**Chạy ngay với chỉ mục đã có:**

```powershell
python scripts/app.py serve
# Mở http://127.0.0.1:8080
# Hoặc: .\start.ps1
```

Máy cần Python 3.10+ và JDK 17+ cho toàn bộ luồng (khuyến nghị JDK 21).
Ứng dụng phục vụ frontend và API cùng địa chỉ, không cần Node/npm để sử dụng.
Chỉ lắng nghe trên máy cục bộ; Ctrl+C để dừng.

**Thiết lập lần đầu hoặc trên máy mới:**

```powershell
python -m pip install -r requirements.txt
python scripts/app.py setup
# Tải JAR Lucene, VnCoreNLP 1.2 + mô hình wseg, Tika standalone 3.4.0.
# Chỉ setup cần Internet; các thư viện/mô hình nằm trong .tools/ (bỏ qua Git).

# Nếu đã có data/hust/crawl.sqlite3 và các tệp raw:
python scripts/app.py prepare
# Tự khởi động Tika cục bộ, trích xuất lại PDF/Office/TXT, xuất snapshot,
# tạo lại chỉ mục với VnCoreNLP. Không tải lại Web, không sửa HTML đã trích xuất.

# Nếu chỉ có documents.jsonl, tạo chỉ mục trực tiếp:
python scripts/app.py index

python scripts/app.py serve
```

Nếu chưa có dữ liệu, chạy crawler ở các mục bên dưới trước khi `prepare/index`.
`setup` kiểm tra checksum Maven và Git blob của các tệp VnCoreNLP tại commit cố định.
`prepare` cần các bản tải gốc, `index` chỉ cần JSONL. Không cần cài Python wrapper
VnCoreNLP: tách từ cho chỉ mục và truy vấn chạy ngay trong Java.

### Luồng xử lý và cập nhật

```text
Seed / miền con → crawler → SQLite + raw → Tika / lxml
    → documents.jsonl → VnCoreNLP + chuẩn hóa → Lucene → API → giao diện
```

```powershell
# Thu thập URL mới, kiểm tra URL đến hạn, trích xuất bằng Tika, tạo lại chỉ mục.
python scripts/app.py refresh --max-pages 300 --per-domain 20 --max-domains 150

# Chạy lặp lại mỗi 24 giờ; giữ tiến trình này chạy trong một terminal riêng.
python scripts/app.py watch --interval-hours 24

# Có thể dùng bộ dữ liệu/cổng riêng:
python scripts/app.py serve --data-dir data/hust --port 8081
```

`watch` chạy lượt đầu ngay khi khởi động, chờ sau khi lượt đó kết thúc, rồi lặp lại;
không chạy chồng hai lượt. Khi tắt tiến trình/máy thì lịch dừng; đây không phải
một tác vụ tự khởi động cùng Windows. Có thể cấu hình Windows Task Scheduler để
gọi `python scripts/app.py refresh`, với **Start in** là thư mục gốc dự án.
Các lệnh ghi dữ liệu của `app.py` dùng khóa theo thư mục để tránh hai pipeline
chạy đồng thời. Không chạy crawler độc lập ghi cùng bộ dữ liệu khi đang refresh.

Server giữ searcher Lucene dùng chung giữa các yêu cầu, không khởi chạy JVM mỗi
lần tìm kiếm. Nó kiểm tra commit mới tối đa mỗi 3 giây khi có yêu cầu; trang chủ
cập nhật thống kê khi tải lại. Chỉ mục cũ vẫn được phục vụ trong lúc xây lại;
nếu xây lỗi trước commit thì giữ commit cũ. Tệp JSON/CSV báo cáo xuất sau commit,
do đó lỗi xuất báo cáo không đồng nghĩa commit chỉ mục thất bại.

### Tiếng Việt và xếp hạng

Lập chỉ mục hai cặp trường: `title/content` theo token Unicode không dấu, và
`title_words/content_words` theo từ VnCoreNLP nối bằng `_` rồi chuyển thường,
gấp dấu. Cùng mô hình được dùng khi truy vấn. Điểm BM25 ưu tiên tiêu đề ×3, văn bản liên kết ×2;
các từ đã tách đóng góp thêm điểm ×0,4. Điều kiện khớp vẫn dựa trên trường
token để truy vấn không dấu không mất kết quả khi mô hình tách từ khác nhau.
Khớp cụm từ và cú pháp CLI dùng trường token để giữ thứ tự/cú pháp chính xác.
Văn bản gốc có dấu vẫn được lưu để hiển thị.

**Ưu tiên đúng dấu (schema 5).** Vì trường token gấp dấu, "hỏng", "hồng", "hoàng"
đều thành `hong`. Chỉ mục có thêm `title_exact/anchor_exact/content_exact` (chỉ chuyển
chữ thường, **giữ dấu**, không lưu). Việc lọc trang khớp vẫn dùng trường gấp dấu, nên không
mất kết quả. Khi truy vấn có ít nhất một từ có dấu, các từ của truy vấn (và cụm `"..."`) được
tìm thêm trên trường giữ dấu như một mệnh đề cộng điểm, trọng số ×4 (title ×3, desc ×2,
content ×1 bên trong). Truy vấn không dấu giữ nguyên cách xếp hạng cũ. Ví dụ trên bộ
`extract-new`: `hỏng hóc` trước đây xếp "ThS. Phạm Hồng Hạnh", "Hoàng Sĩ Hồng" lên đầu,
nay đứng đầu là văn bản có cụm "hỏng hóc"; các truy vấn đã đúng như `học bổng`, `tuyển sinh`,
`lịch thi` gần như không đổi. Trọng số ×4 chọn sau khi so ×1, ×2, ×4 trên khoảng 15 truy vấn,
**CHỜ XÁC NHẬN**; đổi thử bằng `java -Dhust.accentBoost=2 ...`. Chỉ mục lớn hơn khoảng 44%
(bộ extract-new, không tách từ: 60,8 MB → 87,5 MB). Cần lập chỉ mục lại; chỉ mục cũ vẫn chạy
nhưng không có phần cộng điểm này.

Với tài liệu dài, trường tách từ phụ chỉ dùng 100.000 ký tự đầu để cộng điểm;
trường token vẫn lập chỉ mục **toàn bộ nội dung**, vì vậy vẫn tìm được từ khóa
ở cuối tài liệu. Giới hạn/số tài liệu bị giới hạn được ghi trong báo cáo chỉ mục.
Kết quả tách từ được cache theo hash văn bản trong `search-output/nlp-cache/` để
tái sử dụng giữa những lần xây chỉ mục; không cần tách từ lại nội dung không đổi.

`scripts/app.py index` mặc định yêu cầu mô hình VnCoreNLP; nếu thiếu sẽ báo lỗi.
CLI cũ `scripts/lucene.py index` dùng `--segmentation auto` (có mô hình thì dùng).
Muốn chủ động xây chỉ mục chỉ theo token: `python scripts/app.py index --segmentation none`.
Trường `segmentation` trong JSONL phản ánh bước crawler; có thể vẫn là
`not_applied` vì tách từ được thực hiện lúc lập chỉ mục. Xem `word_segmentation`
trong `index_report.json` và các từ nối `_` trong `terms.csv` để kiểm tra bước này.

### Tìm nguyên câu và gợi ý chính tả (mục 9/12)

**Cú pháp `"..."` trong ô tìm kiếm.** Phần trong dấu ngoặc kép là truy vấn cụm từ
(`PhraseQuery`: đúng thứ tự, các âm tiết liền nhau) trên tiêu đề, giới thiệu và nội dung;
phần ngoài ngoặc vẫn là tìm tự do (BM25, tách từ VnCoreNLP). Nhận cả ngoặc kép "thông minh"
`“…”`; thiếu dấu đóng thì cụm từ kéo đến cuối câu. Có dấu/không dấu đều khớp.

| Ô tìm kiếm | Ý nghĩa |
|---|---|
| `đại học bách khoa` | Tự do: chứa đủ các từ, ở vị trí bất kỳ |
| `"đại học bách khoa"` | Nguyên câu: bốn âm tiết liền nhau, đúng thứ tự |
| `"học bổng" samsung` | Có nguyên cụm "học bổng" và có từ "samsung" |

API cũ `mode=phrase` vẫn hoạt động (cả câu là một cụm từ); giao diện chuyển nó thành `"..."`.
Kết quả trả thêm `phrases` (các cụm đã nhận). Đoạn trích ưu tiên vị trí xuất hiện nguyên cụm.

**Gợi ý chính tả** (`lucene-search/src/SpellSuggester.java`, dùng `DirectSpellChecker`
của Lucene trên từ vựng chỉ mục, không cần từ điển ngoài, không cần lập chỉ mục lại):

1. Âm tiết hiếm (có trong dưới 3 tài liệu): thay bằng từ gần nhất, sai tối đa 2 ký tự
   (Damerau-Levenshtein), cùng chữ cái đầu, phổ biến hơn; trong các ứng viên chọn từ cho
   nhiều kết quả nhất khi đi cùng các từ còn lại. Ví dụ `tuyen sihn` → *tuyển sinh*.
2. Sai dấu: âm tiết có thật nhưng cách bỏ dấu không xuất hiện trong kho, ví dụ
   `hộc bổng` → *học bổng*.
3. Sai theo ngữ cảnh: mọi âm tiết đều có thật nhưng hiếm khi đứng liền nhau (cụm xuất hiện
   trong dưới 50 tài liệu; xét cả câu khi không có ngoặc kép, hoặc từng cụm `"..."`), thử thay
   một âm tiết sai 1 ký tự sao cho cụm mới có trong ít nhất 3 tài liệu **và** nhiều gấp ít nhất
   20 lần cụm gốc. Không yêu cầu cụm gốc bằng 0 vì chính dữ liệu thu thập có lỗi gõ: "sinh vên"
   (3 trang) gấp dấu thành "sinh ven", nên `sinh ven` vẫn được gợi ý *sinh viên*. Ví dụ `trí tuệ nhân tạp` → *trí tuệ nhân tạo*,
   `nghien cuu khao hoc` → *nghiên cứu khoa học*.
4. Dấu của gợi ý được khôi phục từ cách viết ở các tài liệu khớp nhất (cùng âm tiết bên cạnh),
   nếu không có thì lấy cách viết phổ biến nhất trong tiêu đề, giới thiệu và 5.000 ký tự đầu
   nội dung (bảng này dựng một lần khi khởi động server).

Với chỉ mục schema 5, kiểm tra sai dấu dùng trực tiếp trường giữ dấu (cách viết không có
trong tài liệu nào thì coi là sai dấu).

Gợi ý chỉ hiện khi nó cho nhiều kết quả hơn truy vấn gốc (sai dấu: khi có kết quả).
Nếu truy vấn gốc không có kết quả, server tìm luôn theo gợi ý và trả `corrected_from`;
giao diện ghi "Đang hiển thị kết quả cho … Vẫn tìm chính xác …" (gửi `exact=1` để tắt tự sửa).
Các ngưỡng 3 tài liệu, 2 ký tự, 1 ký tự theo ngữ cảnh là giá trị khởi điểm,
**CHỜ XÁC NHẬN** bằng bộ truy vấn sai chính tả thật. Giới hạn: lỗi gõ Telex chưa chuyển
(`truongwf`), lỗi ghép/tách từ (`daihoc`) chưa xử lý.

Bản cài đặt cũ cần tải thêm `lucene-suggest-9.12.3.jar`: chạy lại `python scripts/app.py setup`
(chỉ tải các tệp còn thiếu).

### Từ điển đồng nghĩa, phản hồi giả lập, gợi ý từ khóa (mục 9/9, 11/11)

**Từ điển đồng nghĩa** tổng hợp từ chính dữ liệu thu thập (`hust_collect/synonyms.py`), không cần từ
điển ngoài, không cần lập chỉ mục lại:

```powershell
python -m hust_collect --data-dir data/hust synonyms --input data/hust/extract-new.jsonl
# -> data/hust/synonyms.json; scripts/app.py index/refresh/prepare tự chạy bước này
```

1. Viết tắt được định nghĩa trong văn bản: `Ký túc xá (KTX)`, `KTX (Ký túc xá)`; chữ cái đầu các từ
   (bỏ dấu, Đ→D) phải khớp. Giữ cặp có trong ≥3 tài liệu; viết tắt nhiều nghĩa chỉ giữ nghĩa chiếm ≥60%.
2. Viết tắt không được định nghĩa: cùng xuất hiện trong một tài liệu với cụm từ có cùng chữ cái đầu
   (`CNTT` … `công nghệ thông tin`); cụm này phải có trong ≥5% số tài liệu chứa viết tắt và ≥60% số ứng viên.
3. Bỏ viết tắt trùng một từ thường gặp hơn (`LA`/là, `THE`/the, `TS`).
4. Biến thể i/y có dấu thanh: sĩ/sỹ, kĩ/kỹ, kì/kỳ, lí/lý, quí/quý… (cả hai dạng ≥3 tài liệu).

Trên bộ `extract-new`: 297 nhóm (102 viết tắt định nghĩa, 183 theo đồng xuất hiện, 12 i/y). Server đọc
`synonyms.json` cạnh thư mục chỉ mục (tự nạp lại khi tệp đổi). Khi một từ/cụm của phần tìm tự do thuộc
một nhóm, điều kiện khớp của nó thành (từ đã gõ) HOẶC (cụm đồng nghĩa, tìm nguyên cụm, trọng số ×0,6);
không mở rộng trong `"..."`. API trả `synonyms` (`[{"from":"ktx","to":["ký túc xá"]}]`), `syn=0` để tắt.
Còn nhiễu ở một số nhóm đồng xuất hiện hiếm (ví dụ `STC`, `SCI`); ngưỡng **CHỜ XÁC NHẬN**.

**Phản hồi giả lập** (pseudo-relevance feedback, Rocchio, `lucene-search/src/Feedback.java`): `prf=1`
(giao diện: ô "Mở rộng theo kết quả đầu"). Coi 5 kết quả đầu (sau gộp trùng) là liên quan; vector tf-idf
từ tiêu đề + giới thiệu + 5.000 ký tự đầu (từ VnCoreNLP nếu chỉ mục có), chuẩn hóa độ dài, lấy trọng tâm;
10 từ mới tốt nhất (bỏ từ dừng, từ có trong >10% tài liệu) thêm như mệnh đề tùy chọn trọng số
β·w/max(w), α=1, β=0,5. Truy vấn gốc vẫn bắt buộc nên **số kết quả không đổi, chỉ đổi thứ tự**.
API trả `expansion` (các từ đã thêm). Tham số **CHỜ XÁC NHẬN**.

Đánh giá với phản hồi giả lập theo luật (`lucene-search/eval_queries.json`, 22 truy vấn; một kết quả
"liên quan" nếu tiêu đề/giới thiệu/URL chứa cụm chuẩn, **không phải nhãn của người**):

```powershell
python scripts/app.py serve   # cửa sổ khác
python scripts/evaluate_feedback.py --base http://127.0.0.1:8080
# -> data/hust/search-output/eval_feedback.json / .csv
```

| Cấu hình | P@5 | P@10 | MAP@10 |
|---|---|---|---|
| gốc (`syn=0`) | 0,709 | 0,686 | 0,732 |
| + đồng nghĩa | 0,818 | 0,750 | 0,865 |
| + phản hồi giả lập | 0,709 | 0,686 | 0,749 |
| cả hai | 0,809 | 0,754 | 0,864 |

**Gợi ý từ khóa khi gõ** (`/api/suggest?q=<tiền tố>&size=8`, `KeywordSuggester.java`): từ điển cụm dựng
một lần cho mỗi phiên bản chỉ mục từ tiêu đề, cụm giới thiệu ngắn, cụm 2–4 âm tiết của tiêu đề/giới thiệu
có trong ≥3 tài liệu (bỏ cụm bị cắt dở như "học bách" của "đại học bách khoa") và các từ trong từ điển
đồng nghĩa. So khớp không dấu ở đầu cụm, rồi ở đầu từ bên trong (`ky tuc` → *ký túc xá*); trả `text`,
`documents`, `highlight`. Giao diện: combobox ARIA, ↑/↓, Enter, Esc, chạm/nhấp để tìm.

**Chặn tự sửa sai.** Gợi ý/tự sửa chỉ được dùng khi: số từ bị đổi (khác nhau sau khi bỏ dấu) ≤ một nửa số
từ (tối thiểu 1); truy vấn một từ chỉ khi từ ≥4 ký tự; mỗi từ đổi tối đa 1 ký tự nếu từ ≤4 ký tự, 2 ký tự
nếu dài hơn (Damerau-Levenshtein); tự sửa thêm điều kiện truy vấn sau sửa có ≥3 kết quả. Ví dụ
`qưerty asdf` nay ra 0 kết quả, không gợi ý (trước: tự sửa thành "query adds"); `tuyển sinhh`,
`truog dai hoc` vẫn được tự sửa.

### Văn bản liên kết (anchor text) và liên kết đến

Hai giả thuyết: (1) liên kết từ trang A tới trang B là một "phiếu bầu" cho B;
(2) văn bản trong thẻ a mô tả trang B. Dữ liệu lấy từ `olinks` đã trích
(`atext`, `dest`), không crawl lại:

```powershell
python -m hust_collect --data-dir data/hust anchors --input data/hust/documents.jsonl
python scripts/lucene.py index --input data/hust/documents.jsonl --anchors data/hust/anchors.jsonl
```

`scripts/app.py index/refresh/prepare` tự chạy hai bước này. Xử lý trong `hust_collect/anchors.py`:

- Chuẩn hóa đích bằng `canonical_url` (bỏ `#fragment`, `utm_*`), gộp http/https,
  `www.`, dấu `/` cuối; ánh xạ URL chuyển hướng về URL được lập chỉ mục.
  Bỏ liên kết tự trỏ và đích không có trong bộ dữ liệu.
- Bỏ anchor rỗng, không có chữ, quá dài, là URL/email hoặc thuộc danh sách dừng
  ("xem thêm", "chi tiết", "tại đây", "read more"...). Liên kết ảnh lấy `alt`/`title`
  (áp dụng khi crawl/reprocess lại).
- Liên kết menu/chân trang: cặp (site nguồn, đích) xuất hiện trên ≥10% số trang
  của site (tối thiểu 5 trang, site ≥20 trang) được đánh dấu `template`, không tính
  vào `inlinks_editorial_pages`.
- Mỗi anchor lặp lại trong trường `anchor` một lần cho mỗi site trích dẫn (tối đa 5).

Lucene: trường `anchor` (BM25, boost 2; title 3, content 1) và `anchor_words` khi
có VnCoreNLP; `FeatureField` `inlinks` = số trang trích dẫn ngoài menu, cộng điểm
bão hòa tối đa 1,5 (pivot 5). In-link chỉ sắp xếp lại, không tự làm trang khớp.
Các trọng số là giá trị khởi điểm, chưa được hiệu chỉnh bằng bộ đánh giá.

### Bộ dữ liệu extract-new: trường desc và blink

Với mỗi liên kết đi ra a → b trong `olinks` (b thuộc `hust.edu.vn`, b ≠ a):

1. Nếu b chưa có trong dữ liệu: thêm bản ghi mới cho b với `url`, `desc`, `blink`;
   `title`, `content` để trống, `olinks` là mảng rỗng.
2. Nếu b đã có: thêm liên kết ngược vào `b.blink` và bổ sung mô tả vào `b.desc`.

```powershell
python -m hust_collect --data-dir data/hust extract-new --input data/hust/all_extracted_results.json
# -> data/hust/extract-new.json (mảng JSON, mỗi bản ghi một dòng; đuôi .jsonl thì ghi JSONL)
python scripts/lucene.py index --input data/hust/extract-new.json
```

- `desc` (văn bản mô tả / nội dung giới thiệu): các mô tả khác nhau, nối bằng ` | `,
  xếp theo số trang dẫn tới (ngoài menu) giảm dần, tối đa 100 mục. Mô tả của một liên
  kết là `atext`; nếu `atext` vô nghĩa ("Xem thêm", ảnh không alt...) thì dùng `etext`
  khi `etext` ≤ 300 ký tự. Tiền tố điều hướng như "Next post:" bị bỏ.
- `blink`: mọi trang dẫn tới, mỗi phần tử `{src, atext, etext, template}`;
  `template: true` là liên kết menu/chân trang.
- Lucene: `desc` là trường thứ ba (Tiêu đề ×3, Giới thiệu ×2, Nội dung ×1), được lưu
  và trả về trong API (`desc`), hiển thị "Giới thiệu" trên giao diện. Trang chỉ có
  `desc` (chưa thu thập nội dung) vẫn tìm được. Điểm in-link = số `src` khác nhau
  trong `blink` có `template: false`.
- `scripts/app.py index/refresh/prepare` tự tạo `extract-new.jsonl` rồi lập chỉ mục từ đó.

### API cục bộ

| Endpoint GET | Chức năng |
|---|---|
| `/api/health` | Kiểm tra dịch vụ và số tài liệu |
| `/api/stats` | Số tài liệu, danh sách website, ngày lập chỉ mục |
| `/api/search?q=học%20bổng` | Tìm kiếm; `q` hỗ trợ `"..."`; tùy chọn `domain`, `type=all/html/pdf/other`, `mode=all/any/phrase`, `page`, `size`, `exact=1` (không tự sửa chính tả). Trả thêm `phrases`, `suggestion`, `corrected_from` |
| `/api/document?id=...` | Văn bản và thông tin nguồn của một tài liệu |
| `/api/export?q=...&format=csv` | Xuất kết quả với cùng bộ lọc, `format=csv/json` |

Truy vấn tối đa 300 ký tự; trang 1–1.000, mỗi trang 1–50 kết quả. Xuất tối đa
1.000 kết quả đầu tiên, JSON báo `export_truncated` nếu còn nữa; giao diện ghi rõ
giới hạn. Nội dung xem trước tối đa 200.000 ký tự; có thông báo khi rút gọn.
Website nguồn được kiểm tra phạm vi HUST, nội dung được hiển thị như văn bản,
không thực thi HTML/script thu thập được. Các trường CSV có dấu mở đầu công thức
được escape để mở bằng Excel. Server không cung cấp API điều khiển crawl hay ghi tệp.

### Kiểm thử sản phẩm

```powershell
python -m unittest discover -s tests -v
# Gồm crawler, Lucene thực và API HTTP cục bộ.

# Tùy chọn cho người phát triển; cần Node/npm và Microsoft Edge:
npm install --prefix .tools/ui --no-audit --no-fund playwright @axe-core/playwright
# Khởi động ứng dụng trước khi chạy:
node tests/web.smoke.cjs
```

Kiểm thử trình duyệt kiểm tra máy tính/điện thoại, tìm kiếm, xem trước, phân trang,
lọc PDF, xuất dữ liệu, tải lại URL, trạng thái rỗng/lỗi/thử lại và axe WCAG AA.
Ảnh chụp và báo cáo được lưu trong `data/ui-check/`, không đưa lên Git.
Tài liệu giải thích LaTeX/PDF riêng nằm trong `local-reports/`, cũng được bỏ qua Git.

### Giới hạn còn lại

Không cam kết thu thập toàn bộ HUST. Trang cần JavaScript/đăng nhập không được
render. Tika xử lý tệp có văn bản; OCR cho PDF scan chưa được cấu hình. Chưa có
bộ nhãn độ liên quan để đo Precision/Recall/MAP. Ứng dụng hiện dành cho chạy và
trình diễn cục bộ; chưa triển khai hosting công khai.

Nguồn tích hợp: [VnCoreNLP](https://github.com/vncorenlp/VnCoreNLP),
[Apache Tika](https://tika.apache.org/), [Apache Lucene](https://lucene.apache.org/).
VnCoreNLP: Thanh Vu và cộng sự, *VnCoreNLP: A Vietnamese Natural Language Processing
Toolkit*, NAACL 2018; Dat Quoc Nguyen và cộng sự, *A Fast and Accurate Vietnamese
Word Segmenter*, LREC 2018. Giấy phép mô hình/thư viện nằm trong `.tools/vncorenlp/LICENSE.md`.

## Tạo chỉ mục Lucene và xuất kết quả tìm kiếm

Công cụ Java dùng Apache Lucene 9.12.3; Python chỉ đảm nhiệm tải thư viện,
biên dịch và gọi CLI. Cần JDK 11 trở lên. Công cụ tự tìm `JAVA_HOME`, `javac`
trong PATH, JDK của Android Studio hoặc các JDK trong `~/.jdks`.
Chạy các lệnh từ thư mục gốc dự án; đường dẫn tương đối được tính từ đây.

```powershell
# Chỉ lần đầu cần mạng. JAR được lưu tại .tools/lucene, kiểm tra checksum từ Maven Central.
python scripts/lucene.py setup

# Tạo lại chỉ mục từ dữ liệu đã extract, không chạy crawler.
python scripts/lucene.py index --input data/hust/documents.jsonl

# Tìm kiếm và xuất đồng thời JSON + CSV UTF-8 (mở được bằng Excel).
python scripts/lucene.py search --query "học bổng" --top 10 --output data/hust/search-output/hoc-bong.json
python scripts/lucene.py search --query "tuyen sinh" --domain hust.edu.vn --output data/hust/search-output/tuyen-sinh.json

# Cú pháp Lucene (AND/OR/NOT, cụm từ trong dấu ngoặc kép...).
python scripts/lucene.py search --query '"trí tuệ nhân tạo"' --syntax --top 10

# Xem thống kê chỉ mục đang dùng.
python scripts/lucene.py stats

# Chạy ba truy vấn minh họa trong lucene-search/demo_queries.json và xuất kết quả.
python scripts/export_search_examples.py

# Kiểm thử tích hợp, không truy cập mạng sau setup.
python -m unittest discover -s tests -p test_lucene.py -v
```

`index` cũng đọc được mảng JSON mẫu:

```powershell
python scripts/lucene.py index --input data/hust/all_extracted_results.json
```

Mặc định chỉ mục ở `data/hust/lucene-index/`; đổi bằng `--index DUONG_DAN`.
Lệnh `index` xây dựng lại toàn bộ chỉ mục và chỉ commit khi đọc thành công đầu vào.
Nếu đầu vào lỗi trước commit, commit cũ vẫn được giữ. Chạy lại `index` sau khi
crawl để đồng bộ thêm/sửa/xóa; phiên bản này chưa thực hiện cập nhật từng tài liệu.
Không chạy hai lệnh `index` cùng ghi một thư mục.

Các file xuất mặc định trong `data/hust/search-output/`:

- `index_report.json`: số bản ghi đầu vào, số tài liệu lập chỉ mục, số URL chuyển
  hướng trùng bị gộp, số nội dung trùng còn giữ, số miền, số từ và dung lượng chỉ mục.
- `indexed_documents.jsonl`: danh sách ID, URL, tiêu đề, miền và ngày đăng của các
  tài liệu trong chỉ mục; không lặp lại toàn bộ nội dung.
- `terms.csv`: từ vựng cho `title`, `content` và các trường `*_words` khi dùng VnCoreNLP, kèm document frequency
  (số tài liệu chứa từ) và total term frequency (tổng số lần xuất hiện).
- `TEN_TRUY_VAN.json` và `.csv`: thứ hạng, điểm BM25, tiêu đề, URL, miền, ngày đăng
  và đoạn trích liên quan của mỗi kết quả. `total_hits` đếm chính xác số tài liệu khớp;
  `--top` chỉ giới hạn số kết quả được xuất, từ 1 đến 1.000.

Lập chỉ mục theo URL cuối sau chuyển hướng, bỏ URL ngoài HUST và nội dung rỗng.
Giữ các bản cùng nội dung nhưng khác URL, đồng thời thống kê chúng trong báo cáo.
Khi tìm kiếm, các bản có cùng nội dung sau chuẩn hóa NFC, chữ thường, khoảng trắng
và dấu câu được gộp thành một kết quả. Số và dấu tiếng Việt được giữ để phân biệt
nội dung; không gộp chỉ dựa trên tiêu đề. Áp dụng bộ lọc website/loại tệp trước,
sau đó gộp bản sao, rồi mới đếm, phân trang và xuất JSON/CSV. Bản đại diện có điểm
liên quan cao nhất; nếu bằng điểm thì ưu tiên URL bài thường, HTTPS và ít tham số.
Dữ liệu gốc và các URL khác vẫn được giữ trong SQLite/JSONL/chỉ mục.
`total_hits` là số nhóm bài không lặp; `matched_documents` là số bản khớp trước khi
gộp, `duplicates_hidden` là số bản đã ẩn. `duplicate_count` cho biết số bản khớp
trong nhóm. Trang chủ dùng `unique_documents`; báo cáo chỉ mục có
`unique_search_results` và `search_duplicates_grouped`. Trang chỉ có giới thiệu (nội dung
rỗng) dùng khóa nhóm theo URL, không bị gộp với nhau (trước đây ~10.000 trang như vậy của
`extract-new` bị gộp nhầm thành một kết quả).

**Chống trùng lặp khi lập chỉ mục** (`lucene-search/src/Dedup.java`, lượt đọc thứ nhất
trước khi ghi chỉ mục):

1. *URL khác nhau của cùng một trang*: khóa URL chuẩn hóa bỏ qua http/https, `www.`,
   dấu `/` cuối, `index.php`/`index.html`, cổng mặc định, tham số `utm_*`/session và thứ tự
   tham số. Mỗi khóa chỉ lập chỉ mục một bản: ưu tiên bản có nội dung, HTTPS, nội dung dài
   hơn, URL ngắn hơn. Báo cáo: `url_variants_skipped` (extract-new: 90).
2. *Bài gần giống*: hai trang **cùng tiêu đề** (sau chuẩn hóa) có độ tương đồng Jaccard trên
   các cụm 3 âm tiết ≥ 0,9 (ước lượng bằng MinHash bottom-128, chính xác với văn bản ngắn)
   được gán chung `duplicate_key`, nên khi tìm kiếm được gộp như bản sao ("Đã gộp N bản trùng").
   Tiêu đề dùng chung cho hơn 5 trang (như "Trường Cơ khí" của 139 trang cán bộ, "export")
   bị bỏ qua vì là tiêu đề chung của khuôn trang. Báo cáo: `near_duplicate_pairs`,
   `near_duplicate_groups` (extract-new: 91 cặp, 72 nhóm; ví dụ cùng bài đăng ở hai chuyên mục,
   trang cán bộ bản tiếng Anh/tiếng Việt). SimHash 64 bit đã được thử trước nhưng bỏ sót bài
   ngắn (hai bản tin lệch 23 ký tự cách nhau 6 bit). Không gộp chỉ dựa trên nội dung giống vì
   có các bài khác nhau thật ("Lịch thi lần 59/lần 62", lịch tuần khác nhau).
3. *Nội dung y hệt*: như trước, gộp khi tìm kiếm theo nội dung chuẩn hóa.

Không xóa dữ liệu: các bản gộp vẫn nằm trong chỉ mục/JSONL. Các ngưỡng 0,9 và 5 trang là
giá trị khởi điểm, **CHỜ XÁC NHẬN**. Cần xây lại chỉ mục cũ để
thêm khóa nhóm nội dung (schema 3).
Tiêu đề có trọng số 3 và nội dung có trọng số 1; xếp hạng BM25. Truy vấn mặc định
yêu cầu đủ các từ (AND); `--domain` lọc chính xác một hostname, không bao gồm các
miền con của hostname đó.

Văn bản và truy vấn được chuẩn hóa NFC, tách token Unicode, chuyển chữ thường và
gấp dấu (ví dụ `Đại học` và `dai hoc` cùng khớp). Khi cài mô hình qua `app.py setup`,
chỉ mục mới có thêm trường tách từ VnCoreNLP như mô tả ở trên. Không tự loại từ dừng.
Nội dung gốc được giữ nguyên để hiển thị kết quả có dấu. Kết quả kiểm thử và truy
vấn minh họa chỉ kiểm tra chức năng; chưa phải bộ đánh giá độ liên quan Precision/Recall.

Công cụ Python khám phá các hostname thuộc `hust.edu.vn`, đi theo liên kết,
đọc sitemap/RSS, bóc tách nội dung và xuất JSONL để đưa vào Lucene.
Chạy từ thư mục gốc của dự án, Python 3.10 trở lên.

## 1. Cài đặt

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Các ví dụ bên dưới dùng `python`; nếu chưa kích hoạt môi trường, thay bằng
`.\.venv\Scripts\python.exe`.

## 2. Tìm miền con

Nhập danh sách hostname/URL (mỗi dòng một mục) từ Subfinder hoặc danh sách tự khảo sát:

```powershell
subfinder -d hust.edu.vn -all -silent -o subfinder.txt
python -m hust_collect discover --input subfinder.txt
```

Hoặc truy vấn Certificate Transparency qua crt.sh:

```powershell
python -m hust_collect discover --crtsh
```

Không cần cài Subfinder nếu dùng crt.sh hoặc danh sách tự tạo. crt.sh có thể lỗi,
timeout hoặc giới hạn truy cập. Script ghi lỗi và giữ các miền đã nhập thành công.
Wildcard `*.hust.edu.vn` không được coi là một hostname cụ thể. Miền trong chứng chỉ
có thể đã ngừng hoạt động. Danh sách phát hiện được không phải tổng số miền của HUST.
Kết quả nhập được lưu trong SQLite và `data/subdomains.txt`; tệp này là ảnh chụp ở
lần chạy `discover`, còn SQLite có thêm các miền phát hiện khi crawl.

## 3. Thu thập thử

Chỉnh `seeds.txt`: thêm trang chủ và các URL danh mục đã khảo sát, mỗi dòng một URL.

```powershell
python -m hust_collect crawl --include-discovered --max-pages 100 --per-domain 10 --max-domains 20
python -m hust_collect stats
```

Nếu đã có file mẫu `all_extracted_results.json` (mảng bản ghi gồm `url`, `title`,
`content`, `olinks`), dùng các URL của nó và các hostname trong `olinks` làm mầm:

```powershell
python -m hust_collect crawl --reference-json "D:\duong-dan\all_extracted_results.json" --max-pages 300 --per-domain 30
```

Lệnh này **không sao chép** `title`/`content` cũ vào kết quả mới. Chỉ khi tải và bóc
tách thành công, tài liệu mới được xuất. Mọi lượt crawl/reprocess/export sinh thêm
`data/all_extracted_results.json`, là mảng JSON có đúng cấu trúc file mẫu:

```json
[
  {
    "url": "https://ten-mien.hust.edu.vn/bai-viet.html",
    "title": "Tiêu đề bài viết",
    "content": "Nội dung chính đã làm sạch",
    "olinks": [
      {"atext": "Văn bản liên kết", "dest": "https://ten-mien.hust.edu.vn/tai-lieu.pdf", "etext": "Văn bản quanh liên kết"}
    ]
  }
]
```

`atext` là chữ trong thẻ liên kết; `dest` là URL tuyệt đối; `etext` là văn bản của
phần tử cha trực tiếp. Giữ thứ tự, liên kết lặp và fragment. Lưu cả liên kết HTTP(S)
ngoài HUST làm bằng chứng, nhưng chỉ theo liên kết trong phạm vi HUST khi crawl.
Không lưu mailto/javascript hoặc URL chứa thông tin đăng nhập. Tài liệu đính kèm
có `olinks: []`. Nội dung chính được làm sạch; không tái tạo phần tin liên quan/menu
bị lẫn trong nội dung của file mẫu. File JSON mẫu đầu vào được giữ nguyên.
Trong mảng JSON, `url` là địa chỉ cuối sau chuyển hướng; các URL cũ cùng chuyển
đến một địa chỉ chỉ xuất một lần. JSONL chi tiết vẫn giữ URL yêu cầu và `final_url`
để theo dõi cập nhật. Do đó số dòng JSONL có thể lớn hơn số bản ghi trong mảng JSON.

- `--include-discovered`: đưa trang chủ các miền trong SQLite vào hàng đợi.
- Crawler tự tìm miền mới qua liên kết trong HTML, kể cả liên kết ở menu/chân trang.
- `--max-pages`: số URL hàng đợi được xử lý mỗi lượt; không phải số bài viết thành công.
  Yêu cầu robots.txt và các chặng chuyển hướng là yêu cầu bổ sung.
- `--per-domain`: giới hạn URL hàng đợi mỗi hostname trong một lượt.
- `--max-domains`: giới hạn số hostname được đưa vào hàng đợi. Các miền vượt giới hạn
  vẫn được ghi nhận để khảo sát sau. Không phải giới hạn tổng hostname phát hiện.
- `--max-depth 6`: giới hạn số bước đi theo liên kết HTML tính từ URL mầm.
- `--max-urls 50000`: giới hạn tổng số URL lưu trong hàng đợi của bộ dữ liệu này.
- `--delay 2`: tối thiểu 2 giây giữa các yêu cầu tới cùng hostname; tăng theo
  `Crawl-delay`/`Request-rate` nếu robots.txt công bố.
- `--max-bytes 20971520`: giới hạn 20 MiB cho mỗi phản hồi sau giải nén HTTP và sitemap gzip.
- `--timeout 20`: timeout kết nối/đọc mỗi yêu cầu, không phải hạn mức toàn bộ lượt chạy.

Mặc định chạy tuần tự, tuân thủ robots.txt, kiểm tra phạm vi ở từng chặng redirect,
không theo đăng nhập/tìm kiếm/lịch và không tải ảnh, video, file nén. Sitemap được
lấy từ robots.txt và thử `/sitemap.xml`. Script đọc cả sitemap index, sitemap gzip,
RSS và Atom khi các nguồn này được phát hiện/được thêm vào seeds.

Chạy thử một bài công khai với giới hạn nhỏ:

```powershell
python -m hust_collect --data-dir data/smoke crawl --seeds tests/smoke_seeds.txt --max-pages 3 --per-domain 3 --timeout 10
```

`--data-dir` là tùy chọn toàn cục, phải đặt **trước** tên lệnh.
Nhấn Ctrl+C để dừng; URL đã xử lý và các bản tải xong được lưu để dùng tiếp.
Không chạy nhiều tiến trình `crawl`/`reprocess` đồng thời trên cùng thư mục dữ liệu.

## 4. Bóc tách tài liệu bằng Tika

HTML được bóc tách trực tiếp bằng lxml. Nếu không cấu hình Tika, PDF dùng pypdf,
TXT đọc trực tiếp; Office được tải và giữ ở trạng thái `parse_error` để xử lý sau.
Để xử lý tài liệu bằng Tika, khởi động Tika Server đã cài và truyền địa chỉ:

```powershell
python -m hust_collect crawl --include-discovered --tika-url http://127.0.0.1:9998
python -m hust_collect reprocess --tika-url http://127.0.0.1:9998
```

Có thể khởi động Tika bằng JAR tải từ Apache:

```powershell
java -jar "duong-dan-den-tika-server-standard.jar" --host 127.0.0.1 --port 9998
```

Thay bằng tên JAR thực tế và dùng Java tương thích với phiên bản Tika đã chọn.
Script dùng endpoint `PUT /rmeta/text`, nhận nội dung và metadata JSON.
PDF scan cần OCR; bản này không tự cấu hình OCR hay tải mô hình OCR.
Lỗi trích xuất không xóa bản nội dung tốt trước đó.

## 5. Nội dung HTML và tiếng Việt

Script ưu tiên khối bài viết như `#bodytext`, `[itemprop=articleBody]`, `.article-body`,
sau đó thử `article`, `main` và heuristic dựa trên độ dài, đoạn văn, tỷ lệ liên kết.
Loại script, style, menu, header, footer, form và sidebar trong khối nội dung.
Trang danh mục vẫn được duyệt để tìm liên kết nhưng chỉ xuất khi vượt bộ lọc bài viết.
Heuristic có thể lấy thiếu nội dung hoặc nhận nhầm: cần kiểm tra mẫu từng miền.

Sau khi Inspect HTML, thêm XPath vào `extractors.json`, ví dụ:

```json
{
  "ten-mien-thuc-te.hust.edu.vn": {
    "title_xpath": "//h1",
    "content_xpath": "//*[@id='article-content']",
    "date_xpath": "//time/@datetime"
  }
}
```

Đây là ví dụ cấu hình, không phải selector đã xác nhận cho một miền cụ thể.
Sau khi sửa, chạy `reprocess` để bóc tách lại tệp đã tải mà không tải lại Web.
Ngày đăng không lấy được để `null`, không thay bằng ngày tải.

Mặc định tạo văn bản Unicode NFC, chuẩn hóa khoảng trắng, bản chữ thường và bản
không dấu. Không xóa dấu khỏi nội dung gốc, không tự bỏ từ dừng.
**Chuẩn hóa không đồng nghĩa tách từ**: `segmentation=not_applied` nếu chưa cấu hình.
Muốn tách từ, tự cài `py_vncorenlp`, Java và mô hình VnCoreNLP rồi chạy:

```powershell
python -m hust_collect reprocess --vncorenlp-dir "D:\models\vncorenlp" --tika-url http://127.0.0.1:9998
```

Mô hình phải có sẵn; script không tự tải. Áp dụng cùng cách xử lý cho truy vấn
khi tích hợp Lucene, bảo toàn các token nhiều âm tiết đã nối bằng dấu gạch dưới.

## 6. Chạy lại và lịch cập nhật

```powershell
python -m hust_collect crawl --include-discovered --revisit-hours 24
```

Mỗi lượt xử lý URL mới và URL đã tới lịch kiểm tra. Dùng ETag/Last-Modified nếu có;
HTTP 304 tái sử dụng bản tải cũ để khám phá liên kết và xử lý lại. Hash nội dung chính,
tiêu đề và ngày đăng xác định bài có thay đổi; hash tệp gốc lưu riêng.
Mỗi URL chỉ có một bản ghi hiện tại; đây không phải kho lịch sử mọi phiên bản.
404 được đánh dấu gỡ sau 3 lượt kiểm tra, 410 ngay lập tức; lỗi tạm thời thử lại
theo backoff, không xóa tài liệu. Bộ xuất chỉ ghi tài liệu còn active.

Dùng Windows Task Scheduler gọi Python của môi trường với các đối số trên,
đặt **Start in** là thư mục dự án. Mỗi lịch chạy có thể chỉ xử lý một phần hàng đợi
do giới hạn; tăng ngân sách theo kết quả quan sát, không đặt mục tiêu quét hết ngay.

## 7. Đầu ra và tích hợp Lucene

```text
data/
  crawl.sqlite3       # Miền, hàng đợi, trạng thái, bản ghi tài liệu hiện tại
  raw/<sha256>.bin     # Bytes gốc; tra MIME/URL tương ứng trong SQLite
  subdomains.txt      # Danh sách miền ở lần chạy discover
  documents.jsonl     # Bản xuất hiện tại, UTF-8, một tài liệu mỗi dòng
  all_extracted_results.json # Mảng JSON bốn trường theo file mẫu
```

```powershell
python -m hust_collect export
python -m hust_collect stats
```

`documents.jsonl` tự xuất sau crawl/reprocess; export ghi lại snapshot, không append.
Trường chính: `id`, `url`, `final_url`, `domain`, `source_url`, `title`, `content`,
`normalized_content`, `folded_content`, `segmented_content`, `segmentation`,
`published_at`, `fetched_at`, `first_seen_at`, `updated_at`, `file_type`,
`extraction_method`, `content_hash`, `duplicate_group`.
Timestamps hệ thống dùng UTC/ISO 8601; ngày đăng giữ định dạng nguồn.
`source_url` là nguồn khám phá đầu tiên, có thể là URL bài chứa tệp, sitemap hoặc nhãn seed.
`duplicate_group` là hash nội dung chuẩn hóa: nhận biết trùng tuyệt đối, chưa có MinHash
cho gần trùng. Giữ các URL nguồn để truy vết, không tự gộp chúng.
Khi nạp snapshot vào Lucene: update theo `id`; xóa các ID không còn trong snapshot
hoặc xây lại chỉ mục. Chỉ update các dòng đang có sẽ không loại được tài liệu đã gỡ.

## 8. Kiểm tra

```powershell
python -m unittest discover -s tests -v
```

Tests chạy offline bằng phản hồi HTTP giả lập: phạm vi URL/redirect, robots.txt,
miền mới và sitemap, Unicode, lọc danh mục, HTTP 304, cập nhật không trùng bản ghi,
giữ tệp khi bóc tách lỗi, chạy tiếp và xử lý tài liệu gỡ.

Giới hạn crawler: không render JavaScript, không truy cập đăng nhập, không bảo đảm
tìm hết miền con hoặc thu thập đủ mọi bài. Dịch vụ và giao diện tìm kiếm được mô tả
ở đầu README này.

Tài liệu tham khảo:
- https://docs.python.org/3/library/urllib.robotparser.html
- https://lxml.de/parsing.html
- https://cwiki.apache.org/confluence/spaces/TIKA/pages/148639291/TikaServer
- https://docs.projectdiscovery.io/opensource/subfinder/usage
"# IT4863---BTL-" 
