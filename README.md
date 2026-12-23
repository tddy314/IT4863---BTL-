# Thu thập bài viết và tài liệu HUST

## Ứng dụng hoàn chỉnh: HUST Search

Giao diện tiếng Việt tối giản, dùng được trên máy tính và điện thoại. Có tìm kiếm
có dấu/không dấu, gợi ý từ khóa khi gõ, gợi ý sửa chính tả, tô từ khóa, lọc website và HTML/PDF/tài liệu khác, khớp tất cả từ,
ít nhất một từ hoặc đúng cụm từ; phân trang, đọc văn bản trong cửa sổ xem trước,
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
# Tải JAR Lucene (gồm lucene-suggest), VnCoreNLP 1.2 + mô hình wseg, Tika standalone 3.4.0.
# Máy đã setup trước đây cũng cần chạy lại lệnh này một lần để tải lucene-suggest.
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

### Bộ thu thập Scrapy

`scrapy_crawler/` là bản thu thập dùng Scrapy, tái sử dụng `hust_collect`
(chuẩn hóa URL, bóc tách lxml/Tika, `Store` SQLite, `export_data`) nên đầu ra có
cùng định dạng `crawl.sqlite3`, `raw/`, `documents.jsonl`, đi tiếp vào link
enrichment và Lucene như bình thường. Bộ dữ liệu trong `data/hust` được thu thập
bằng crawler `hust_collect`; bản Scrapy mặc định ghi vào `data/scrapy`.

```powershell
cd scrapy_crawler
scrapy crawl hust                                   # theo seeds.txt
scrapy crawl hust -s HUST_MAX_PAGES=1000 -s HUST_TIKA_URL=http://127.0.0.1:9998
scrapy crawl hust -a force=1                        # bỏ qua lịch kiểm tra lại
```

Scrapy lo robots.txt, AutoThrottle, chống trùng URL, retry/redirect, giới hạn độ sâu.
`ConditionalGetMiddleware` gửi `If-None-Match`/`If-Modified-Since` từ SQLite, giúp cập
nhật định kỳ. URL chưa đến hạn (`HUST_REVISIT_HOURS`) hoặc trả 304 được phục vụ từ bản
đã lưu trong `raw/`, không tải lại: spider vẫn đọc liên kết của trang chủ/danh mục để
tìm bài mới như `hust_collect`, nhưng không lưu hay bóc tách lại, và không tính vào
ngân sách `HUST_MAX_PAGES`/`HUST_PER_DOMAIN`.

### Liên kết ngược và nội dung giới thiệu

`python scripts/app.py index` tự xử lý liên kết trước khi xây chỉ mục. Có thể chạy
riêng bước offline này (không HTTP, không bật server):

```powershell
python -m hust_collect.link_enrichment --input data/hust/documents.jsonl --output data/hust/hust-news-v1 --crawl-db data/hust/crawl.sqlite3
```

Đầu ra `data/hust/hust-news-v1/` gồm `documents.jsonl`, `all_extracted_results.json`
và `link_report.json`, `link_sources.jsonl`. Dữ liệu crawl gốc được giữ nguyên. Với mỗi A → B trong
`olinks`, bản ghi B nhận `blink` gồm `source_url`, `text`, `text_source` và trường
`desc` tổng hợp văn bản duy nhất, `desc_parts` giữ từng lời giới thiệu riêng. Ưu tiên
`atext`, dùng `etext` khi anchor rỗng hoặc anchor chung chung có ngữ cảnh cục bộ rõ.
Mỗi backlink có nhãn `quality`: `useful`, `empty`, `generic`, `navigation`; vẫn giữ
bằng chứng đầy đủ nhưng chỉ `useful` đi vào `desc`. Không dùng cả khối trang làm
ngữ cảnh thay thế cho “Xem thêm”. Khi có `--crawl-db`, xử lý thêm HTML đã lưu có
HTTP thành công, kể cả trang danh mục không được nhận là bài viết; không tải Web.
Từng lời giới thiệu được lập chỉ mục như giá trị riêng với khoảng cách vị trí 100,
ngăn cụm từ khớp giả qua ranh giới hai backlink.
Nếu chưa có B, tạo bản ghi `link_only: true`, `title/content` rỗng; vẫn có thể tìm
B bằng `desc`. B có backlink rỗng vẫn được xuất nhưng không vào chỉ mục nếu cả
nội dung chính và giới thiệu đều rỗng. `description` metadata là trường riêng,
không được dùng thay thế `desc`.

Chỉ tạo bản ghi cho HTTP(S) thuộc `hust.edu.vn` và miền con. Outlink ra ngoài vẫn
được giữ trong dữ liệu gốc. Chuẩn hóa hostname/cổng mặc định, bỏ fragment và tham
số tracking, gộp alias chuyển hướng đã biết, bỏ tự liên kết và bằng chứng trùng
theo trang nguồn/đích/văn bản. Không suy đoán hai URL HTTP/HTTPS là một trang nếu
chưa có bằng chứng chuyển hướng. Backlink chỉ phản ánh các trang nguồn đã thu thập.

Ô tìm kiếm nhận `"học bổng"`, `“học bổng”` hoặc `"học bổng" sinh viên`; dấu ngoặc kép yêu cầu
đúng thứ tự token liên tiếp trong một trường, vẫn không phân biệt hoa/thường và
dấu tiếng Việt. Thiếu ngoặc đóng trả lỗi; không diễn giải toán tử Lucene tùy ý
trong giao diện. Gợi ý chính tả xét từ vựng giữ dấu và tần suất cặp từ liền kề trong
trường `spell_context`, kể cả khi truy vấn gốc vẫn có kết quả (như `sinh ven`).
Ứng viên sửa được phạt theo khoảng cách chỉnh sửa và chỉ hiện nếu điểm bằng chứng
cao hơn truy vấn gốc ít nhất 1,8; đây là ngưỡng mặc định đã kiểm thử chức năng,
chưa phải ngưỡng tối ưu trên tập đánh giá độ liên quan. Giữ nguyên cụm đúng dấu có
ít nhất 5 tài liệu hỗ trợ; nếu cụm gốc có ít bằng chứng, cụm đề xuất cần tần suất
nguyên cụm cao ít nhất 3 lần. Từ đơn không có trong từ vựng chỉ được gợi ý khi ứng
viên có ít nhất 3 tài liệu hỗ trợ. Không sửa số/năm hay mã có chữ số. Gợi ý phải tìm được tài liệu
chứa nguyên cụm gợi ý trong đúng bộ lọc website/loại đang chọn, không tự thay truy vấn, không sửa cụm trong
ngoặc kép; giới hạn 12 token và 200 ứng viên mỗi trường/từ, 8 lựa chọn sửa mỗi token
và 12 chuỗi ứng viên. Gợi ý dựa trên dữ liệu hiện có, không bảo đảm đúng ý người dùng
hay sửa được mọi lỗi.

Nếu không có lỗi chính tả nhưng truy vấn gõ hoàn toàn không dấu (tối đa 6 từ), hệ thống
gợi ý dạng có dấu: `hoc sinh` → “Tìm với từ khóa có dấu: học sinh” (`suggestion_type:
"accent"`; sửa lỗi chính tả là `"spelling"`). Mỗi từ chỉ nhận các dạng có dấu xuất hiện
trong kho; chọn chuỗi có bằng chứng tần suất từ/cặp từ mạnh nhất. Chỉ hiện khi mọi cặp từ
liền kề xuất hiện trong ít nhất 3 tài liệu, hoặc với một từ, dạng phổ biến nhất có ít nhất
5 tài liệu và gấp 3 lần dạng đứng sau; truy vấn mơ hồ không được gợi ý.

Dạng có dấu khôi phục được cũng dùng để xếp hạng (`ranked_with_accents` trong API):
truy vấn không dấu được cộng điểm khớp đúng dấu như khi gõ có dấu, còn phần khớp không
dấu chỉ giữ trọng số 0,25. Tập kết quả không đổi (vẫn tìm theo chữ đã gõ), chỉ thứ tự
thay đổi: `hong hoc` xếp các tài liệu “hỏng hóc” trên các trang tên “Hồng” có chữ “học”.
Đây là phỏng đoán theo dữ liệu; người tìm tên “Hồng” + “học” nên gõ có dấu.

### Gợi ý từ khóa khi gõ

Khi gõ từ 2 ký tự, ô tìm kiếm hiện tối đa 8 gợi ý (`/api/suggest`); chọn bằng chuột
hoặc phím ↑/↓, Enter, Esc. Gợi ý lấy từ chính kho dữ liệu: cụm 1–3 từ (2–6 âm tiết)
trong tiêu đề, tách từ bằng VnCoreNLP để không cắt giữa từ ghép, cùng văn bản liên kết
ngắn của trường giới thiệu. Trọng số là số tài liệu khác nội dung chứa cụm; chỉ giữ cụm
có ít nhất 3 tài liệu và bỏ cụm mở đầu/kết thúc bằng hư từ. Lucene `BlendedInfixSuggester`
(module `lucene-suggest`) khớp mọi từ đã gõ, từ cuối theo tiền tố, ở bất kỳ vị trí nào
của cụm, ưu tiên khớp gần đầu; không phân biệt dấu (`hoc b` → `học bổng`). Bộ gợi ý được
dựng trong bộ nhớ khi server khởi động (vài giây, tái sử dụng cache tách từ của chỉ mục)
và dựng lại khi có commit chỉ mục mới; tìm kiếm không phải chờ. Không gợi ý trong cụm
có ngoặc kép. Khác với gợi ý chính tả “Có phải bạn muốn tìm”, gợi ý từ khóa giúp hoàn
thành truy vấn, không sửa lỗi.

### Tiếng Việt và xếp hạng

Lập chỉ mục ba phần: `title/content/desc` theo token Unicode không dấu, và
`title_words/content_words/desc_words` theo từ VnCoreNLP nối bằng `_` rồi chuyển thường,
gấp dấu. Cùng mô hình được dùng khi truy vấn. Điểm BM25 ưu tiên tiêu đề ×3;
các từ đã tách đóng góp thêm điểm ×0,4. Truy vấn nhiều từ được cộng điểm cụm (×2)
khi các từ đứng liền nhau đúng thứ tự, cả khi gõ không dấu: `hoc sinh` xếp “học sinh”
trên “Sinh học” dù tiêu đề sau chứa cả hai từ. Điều kiện khớp vẫn dựa trên trường
token để truy vấn không dấu không mất kết quả khi mô hình tách từ khác nhau.
Khớp cụm từ và cú pháp CLI dùng trường token để giữ thứ tự/cú pháp chính xác.
Văn bản gốc có dấu vẫn được lưu để hiển thị.

Các trường `title_exact/content_exact/desc_exact` giữ dấu và chữ thường, cộng điểm
cho từ đúng dấu (×1,5) và cụm đúng dấu (×2) khi truy vấn có dấu. Điều kiện lấy ứng
viên vẫn dùng bản bỏ dấu, nên giữ khả năng tìm không dấu. Các trọng số cần đánh giá
thêm trên truy vấn thực tế; không bảo đảm mọi truy vấn đều có kết quả đúng ở đầu.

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

### API cục bộ

| Endpoint GET | Chức năng |
|---|---|
| `/api/health` | Kiểm tra dịch vụ và số tài liệu |
| `/api/stats` | Số tài liệu, danh sách website, ngày lập chỉ mục |
| `/api/search?q=học%20bổng` | Tìm kiếm; tùy chọn `domain`, `type=all/html/pdf/other`, `mode=all/any/phrase`, `page`, `size` |
| `/api/suggest?q=hoc%20b` | Gợi ý từ khóa khi gõ; `size` 1–10 (mặc định 8), `ready=false` khi bộ gợi ý đang dựng |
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
biên dịch và gọi CLI. Mã biên dịch với `--release 11`; toàn bộ luồng (VnCoreNLP, Tika
3.x) cần JDK 17 trở lên như ghi ở đầu README. Công cụ tự tìm `JAVA_HOME`, `javac`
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
`unique_search_results` và `search_duplicates_grouped`. Cần xây lại chỉ mục cũ để
thêm trường giữ dấu, ngữ cảnh chính tả và ranh giới lời giới thiệu (schema 5).
Tiêu đề có trọng số 3, nội dung có trọng số 1, giới thiệu `desc` có trọng số 0,5; xếp hạng BM25. Truy vấn mặc định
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
`data/all_extracted_results.json`, là mảng JSON theo file mẫu, bổ sung mô tả từ nguồn:

```json
[
  {
    "url": "https://ten-mien.hust.edu.vn/bai-viet.html",
    "title": "Tiêu đề bài viết",
    "description": "Mô tả do website cung cấp, nếu có",
    "description_source": "description",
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

### Thu thập mô tả từ dữ liệu đã tải

```powershell
python -m hust_collect --data-dir data/hust descriptions
# Nếu bị gián đoạn, chỉ tiếp tục các bản chưa kiểm tra hoặc bị lỗi:
python -m hust_collect --data-dir data/hust descriptions --missing-only
```

Lệnh này chỉ đọc HTML gốc và metadata tài liệu đã lưu; không tải lại Web, không
chạy Tika, không bóc tách lại nội dung chính. Sau đó cập nhật SQLite và xuất lại
cả `documents.jsonl` lẫn `all_extracted_results.json`. Nếu có nhiều URL chuyển
hướng đến cùng một trang, bản JSON ưu tiên bản ghi có mô tả.

HTML ưu tiên `meta description`, rồi `og:description`, `twitter:description` và
`description` của Article/NewsArticle/BlogPosting trong JSON-LD. Có thể đặt
`description_xpath` theo miền trong `extractors.json`. PDF/Office dùng trường
mô tả/abstract/subject rõ ràng trong metadata đã lưu; PDF dự phòng đọc `/Subject`
từ tệp gốc. Không lấy tiêu đề, từ khóa hay đoạn đầu bài thay mô tả.

- `description`: văn bản mô tả chuẩn hóa Unicode và khoảng trắng; `null` nếu không có.
- `description_source`: tên trường nguồn, ví dụ `description`, `og:description`, `dc:description` hoặc `/Subject`.
- JSONL còn có `description_status`: `found`, `not_provided`, `unavailable`, `error`;
  và `description_checked_at`: thời gian kiểm tra tệp đã lưu, không phải thời gian tải Web.

Các lượt crawl/reprocess tiếp theo cũng tự lấy mô tả. `snippet` của tìm kiếm vẫn
là đoạn trích theo từ khóa, khác với `description` do nguồn cung cấp. Dữ liệu mô tả
`description` được lưu trong các file dữ liệu, không đưa vào chỉ mục; phần giới thiệu được
lập chỉ mục là trường `desc` tạo từ văn bản liên kết (mục “Liên kết ngược”).

## 6. Chạy lại và lịch cập nhật

```powershell
python -m hust_collect crawl --include-discovered --revisit-hours 24
```

Mỗi lượt xử lý URL mới và URL đã tới lịch kiểm tra. Dùng ETag/Last-Modified nếu có;
HTTP 304 tái sử dụng bản tải cũ để khám phá liên kết và xử lý lại. Hash nội dung chính,
tiêu đề, ngày đăng và mô tả nếu có xác định bài có thay đổi; hash tệp gốc lưu riêng.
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
  all_extracted_results.json # Mảng JSON gọn, gồm cả description và nguồn mô tả
```

```powershell
python -m hust_collect export
python -m hust_collect stats
```

`documents.jsonl` tự xuất sau crawl/reprocess; export ghi lại snapshot, không append.
Trường chính: `id`, `url`, `final_url`, `domain`, `source_url`, `title`, `description`,
`description_source`, `description_status`, `content`,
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
