# Giải thích chi tiết báo cáo hệ thống tìm kiếm `hust.edu.vn` (`main (3).pdf`)

Tài liệu này tổng hợp và giải thích toàn bộ kiến thức từ nền tảng công nghệ đến chi tiết cài đặt trong báo cáo **`main (3).pdf`** của đồ án xây dựng hệ thống tìm kiếm tập trung trên miền `hust.edu.vn` và các miền con. Nội dung được trình bày theo đúng luồng xử lý dữ liệu từ khâu thu thập đến giao diện người dùng, trong đó đi sâu phân tích các thành phần do **Đoàn Xuân Công Đạt (MSSV: 20235030)** phụ trách nhằm phục vụ công tác ôn tập và bảo vệ đồ án.

---

## 1. Tổng quan bài toán và kiến trúc đường ống hệ thống

Hệ thống website của Đại học Bách khoa Hà Nội phân tán trên cổng thông tin chính `hust.edu.vn` cùng hàng chục website con của các trường, khoa, viện, phòng ban và trung tâm. Tài nguyên học vụ như tin tức, thông báo, quy chế và tệp đính kèm (PDF, Word, Excel, PowerPoint) nằm rải rác trên nhiều cấu trúc trang khác nhau, khiến việc tìm kiếm thủ công tốn nhiều thời gian. Để giải quyết bài toán này, nhóm thực hiện thiết kế hệ thống theo mô hình đường ống (*pipeline*) nối tiếp, trong đó đầu ra của khối xử lý trước làm đầu vào cho khối kế tiếp.

Trước khi đi vào từng thuật toán cụ thể, bảng dưới đây tóm tắt vai trò của các công nghệ cốt lõi được sử dụng xuyên suốt hệ thống nhằm giúp người đọc nắm rõ bức tranh kỹ thuật tổng thể.

| Công nghệ / Thư viện | Bản chất và vai trò dễ hiểu trong hệ thống |
| :--- | :--- |
| **Python 3 (`requests`, `lxml`)** | Ngôn ngữ lập trình xây dựng bộ thu thập (*crawler*). `requests` gửi yêu cầu HTTP để tải mã nguồn trang web, còn `lxml` đọc cây thẻ HTML/XML để tách tiêu đề, nội dung chính và liên kết. |
| **SQLite** | Hệ quản trị cơ sở dữ liệu gọn nhẹ lưu toàn bộ bảng biểu vào một tệp duy nhất trên đĩa, dùng để quản lý danh sách miền, hàng đợi URL, trạng thái tải và kho tài liệu đã bóc tách. |
| **Apache Tika Server 3.4.0** | Đóng vai trò "máy đọc đa năng" giúp bóc tách văn bản và siêu dữ liệu từ các tệp nhị phân có cấu trúc khác nhau như PDF, DOC/DOCX, XLS/XLSX và PPT/PPTX. |
| **`pypdf`** | Thư viện Python chuyên đọc tệp PDF, được tích hợp làm phương án dự phòng khi Apache Tika gặp lỗi với một tệp PDF cụ thể. |
| **VnCoreNLP 1.2** | Công cụ xử lý ngôn ngữ tự nhiên tiếng Việt giúp tách đúng ranh giới từ ghép tiếng Việt (ví dụ nối `"học"` và `"bổng"` thành `"học_bổng"`) cả khi lập chỉ mục lẫn khi xử lý truy vấn. |
| **Apache Lucene 9.12.3** | Thư viện Java mã nguồn mở đóng vai trò "trái tim" của máy tìm kiếm: xây dựng chỉ mục ngược có vị trí, thực thi truy vấn, tính điểm xếp hạng Okapi BM25 và cung cấp bộ gợi ý từ khóa. |
| **Java (HTTP/JSON) & Web** | Dịch vụ Java chạy ngầm nhận truy vấn qua giao thức HTTP từ trình duyệt, truy vấn chỉ mục Lucene rồi đóng gói kết quả thành JSON trả về cho giao diện demo **Ôrêka!** (HTML, CSS, JavaScript). |

Đội ngũ thực hiện phân chia công việc theo năm mảng nối tiếp nhau: **Phạm Công Phúc** (thu thập dữ liệu, khám phá miền con, cập nhật định kỳ), **Nguyễn Lương Thứ** (bóc tách HTML, tích hợp Apache Tika), **Nguyễn Tùng Dương** (dữ liệu liên kết, văn bản ba phần), **Hoàng Thùy Linh** (xử lý tiếng Việt, lập chỉ mục và xếp hạng với Lucene) và **Đoàn Xuân Công Đạt** (gợi ý sửa lỗi, gợi ý từ khóa, dịch vụ và giao diện tìm kiếm).

---

## 2. Thu thập dữ liệu Web và bóc tách nội dung (Chương 2)

Quá trình thu thập dữ liệu bắt đầu từ việc tự động phát hiện phạm vi tên miền con của `hust.edu.vn` kết hợp cơ chế hàng đợi ưu tiên và lịch thiệp khi gửi yêu cầu mạng. Nhờ sự kết hợp giữa kiểm tra điều kiện HTTP và bộ bóc tách đa định dạng, bộ thu thập vừa đảm bảo độ phủ tài liệu, vừa giữ được tính cập nhật định kỳ mà không gây quá tải cho các máy chủ của nhà trường.

### 2.1 Khám phá miền con, tính lịch thiệp và vòng lặp thu thập

Hệ thống không dựa vào một danh sách miền cố định mà tự động mở rộng danh sách miền con từ ba nguồn: tra cứu nhật ký chứng chỉ TLS công khai qua dịch vụ `crt.sh`, phát hiện liên kết trỏ sang miền con mới trong quá trình phân tích trang, và đọc tệp `robots.txt` cùng sitemap trong lần đầu làm việc với mỗi miền. Các cơ chế kiểm soát và vòng lặp thu thập được thiết kế theo những nguyên tắc sau:

* **Chuẩn hóa và lọc phạm vi URL:** Mọi URL mới đều được ghép thành dạng tuyệt đối, chuyển giao thức và tên miền về chữ thường, loại bỏ phần sau dấu `#`, loại tham số theo dõi quảng cáo và sắp xếp các tham số còn lại theo chữ cái. Hệ thống loại bỏ các URL dài quá `2048` ký tự, có quá 5 tham số, hoặc trỏ tới ảnh, âm thanh, video, tệp nén, trang đăng nhập, tìm kiếm và lịch.
* **Tính lịch thiệp và `robots.txt`:** Mỗi website chỉ đọc tệp `robots.txt` một lần; nếu máy chủ trả về mã `401` hoặc `403`, toàn bộ website đó bị coi là cấm thu thập, còn nếu gặp `429` hoặc lỗi `5xx` thì tạm hoãn `5` phút. Giữa hai yêu cầu liên tiếp tới cùng một máy chủ, bộ thu thập luôn chờ ít nhất `2` giây (hoặc lâu hơn nếu `robots.txt` khai báo `Crawl-delay`), đồng thời giới hạn độ sâu tối đa `6`, chuyển hướng tối đa `6` bước, thời gian chờ mỗi yêu cầu `20` giây và bỏ qua phản hồi lớn hơn `20 MiB`.
* **Yêu cầu có điều kiện và chu kỳ 24 giờ:** Bộ thu thập gửi yêu cầu HTTP có điều kiện để tiết kiệm băng thông. Nếu nhận mã `304`, hệ thống giữ lại bản gốc cũ; nếu nhận mã `410` thì đánh dấu gỡ ngay, mã `404` đánh dấu gỡ sau `3` lần liên tiếp, còn lỗi mạng khác chuyển sang chờ thử lại với thời gian chờ tăng dần tối đa `24` giờ. Với mã `200`, hệ thống lưu bản gốc, phân loại tệp để bóc tách và so mã băm nhằm nhận biết trang là mới, giữ nguyên hay có cập nhật. Toàn bộ vòng thu thập định kỳ chạy cách nhau `24` giờ.

### 2.2 Bóc tách nội dung và thống kê thu thập thực tế

Trang web thực tế chứa nhiều thành phần điều hướng gây nhiễu như thanh menu, thanh bên và chân trang. Để tránh làm sai lệch chỉ mục, thư viện `lxml` bóc tách phần văn bản chính trên trang HTML theo thứ tự ưu tiên gồm các khối thân bài thường gặp, thẻ bài viết ngữ nghĩa và khối có đoạn văn. Trong khi đó, các tài liệu đính kèm như PDF, Word, Excel và PowerPoint được gửi qua Apache Tika Server (kèm `pypdf` dự phòng cho PDF) để trích xuất toàn bộ chữ và siêu dữ liệu.

Bảng thống kê dưới đây tổng hợp kết quả vận hành thực tế của bộ thu thập trong giai đoạn từ ngày `02/11/2026` đến `11/11/2026` theo Bảng 11, 12 và 13 của báo cáo.

| Nhóm chỉ số | Chỉ số cụ thể | Giá trị ghi nhận |
| :--- | :--- | :--- |
| **Hiệu năng vận hành** | Số lần chạy / Tổng thời gian | `13` lần / khoảng `8,2` giờ |
| **Hiệu năng vận hành** | Số URL đã kiểm tra / Tốc độ trung bình | `21.438` URL / khoảng `2.600` URL/giờ |
| **Phạm vi và hàng đợi** | Miền con phát hiện / Tổng URL hàng đợi | `130` miền con / `37.636` URL |
| **Trạng thái xử lý URL** | Đã tải và xử lý / Đang chờ tải | `20.009` URL / `16.198` URL |
| **Trạng thái lỗi** | Bị gỡ (`404`) / Chờ thử lại / Lỗi bóc tách | `853` / `531` / `45` URL |
| **Kho tài liệu hoạt động** | Tổng tài liệu hoạt động / Số miền có tài liệu | `10.413` tài liệu / `39` miền |
| **Phân bố loại tệp** | HTML / PDF / DOC(X) / XLS(X) / PPTX | `9.592` / `698` / `80` / `39` / `4` |
| **Phương pháp bóc tách** | Khối thân bài / Thẻ bài viết / Khối có đoạn văn | `4.377` / `3.227` / `1.982` |
| **Phương pháp bóc tách** | Apache Tika / `pypdf` | `825` / `2` |

Từ kho dữ liệu thu thập được, bước tiếp theo chuyển trọng tâm sang khai thác mối liên kết giữa các trang nhằm làm giàu ngữ nghĩa cho tài liệu trước khi đưa vào chỉ mục.

---

## 3. Khai thác dữ liệu liên kết và chống trùng lặp ba lớp (Chương 3)

Nhiều tài liệu trên web trường là tệp PDF quét ảnh hoặc trang chưa tải được nội dung trực tiếp, nhưng lại được các trang tin tức khác mô tả rõ ràng thông qua văn bản của liên kết (*anchor text*) trỏ tới chúng. Khai thác dữ liệu liên kết giúp hệ thống biến các mô tả phân tán này thành một trường thông tin độc lập gọi là **Giới thiệu**, bổ sung bên cạnh **Tiêu đề** và **Nội dung**.

### 3.1 Quy trình năm bước bổ sung văn bản liên kết

Dữ liệu liên kết được trích xuất từ cả các tài liệu đã bóc tách lẫn bản gốc của các trang HTML chuyên mục và trang chủ. Hệ thống xử lý và gắn văn bản liên kết vào trang đích qua năm bước tuần tự sau:

1. **Chuẩn hóa URL và gộp chuyển hướng:** Đưa URL trang nguồn và trang đích về dạng chuẩn, đồng thời thay thế các URL cũ bị chuyển hướng bằng URL đích cuối cùng.
2. **Gom cạnh liên kết:** Tạo các cạnh nối có hướng từ nguồn tới đích, loại bỏ cạnh trùng lặp và loại bỏ các liên kết tự trỏ về chính trang nguồn.
3. **Chọn văn bản đại diện và gán nhãn chất lượng:** Ưu tiên lấy văn bản nằm trong thẻ liên kết; nếu văn bản này rỗng hoặc là cụm chung chung (như *"xem thêm"*, *"tại đây"*), hệ thống dùng văn bản ngữ cảnh bao quanh (độ dài `10–600` ký tự) để thay thế. Sau đó từng liên kết được lọc theo phương pháp loại trừ để gán một trong bốn nhãn: `Rỗng`, `Điều hướng` (nằm trong menu, đầu trang, chân trang, thanh bên hoặc đường dẫn breadcrumb), `Chung chung` (cụm từ chung chung, chỉ gồm số/ký hiệu, là URL hoặc dài quá `2.000` ký tự) và `Hữu ích` (các trường hợp còn lại).
4. **Nhóm theo trang đích:** Loại bỏ trùng lặp trong tập văn bản nhãn `Hữu ích` và ghép lại thành phần **Giới thiệu** cho trang đích, trong đó mỗi văn bản liên kết đóng vai trò một đoạn riêng biệt.
5. **Tạo bản ghi cho trang đích thiếu nội dung:** Các trang đích chưa tải được hoặc lỗi bóc tách vẫn được cấp một bản ghi chỉ có phần Giới thiệu để người dùng vẫn có thể tìm thấy qua từ khóa mô tả.

### 3.2 Cơ chế chống trùng lặp ba lớp và thống kê liên kết

Một thông báo học bổng hay quy chế đào tạo thường xuất hiện đồng thời trên cổng chính của trường và website của nhiều khoa, viện. Để tránh hiển thị lặp lại cùng một nội dung trên trang kết quả, hệ thống triển khai cơ chế chống trùng lặp ở ba lớp:

* **Lớp 1 (lúc thu thập):** Chuẩn hóa URL và gộp các URL chuyển hướng thành một đường dẫn thống nhất.
* **Lớp 2 (lúc lập chỉ mục):** Mỗi URL chỉ được phép đưa vào chỉ mục Lucene đúng một lần.
* **Lớp 3 (lúc trả kết quả):** Khi truy vấn, các tài liệu có cùng khóa nội dung trùng — tính bằng mã băm **SHA-256** của nội dung sau khi chuẩn hóa Unicode NFC, chuyển chữ thường và chỉ giữ chữ cái cùng chữ số — được gộp chung thành một kết quả duy nhất. Bản đại diện cho nhóm trùng được chọn theo thứ tự ưu tiên: điểm xếp hạng cao nhất, giao thức HTTPS, ít tham số URL hơn, ưu tiên trang web hơn tệp đính kèm, và URL ngắn hơn.

Bảng dưới đây ghi nhận các số liệu thống kê thực tế của bước xử lý dữ liệu liên kết và chống trùng lặp theo Bảng 14 của báo cáo.

| Chỉ số dữ liệu liên kết và gộp trùng | Giá trị thống kê |
| :--- | :--- |
| Số liên kết ra đã đọc / Số trang nguồn đã xử lý | `2.264.539` liên kết / `17.998` trang |
| Số cạnh liên kết sau khi bỏ lọc, tự trỏ và bỏ trùng | `1.184.891` cạnh |
| Số bản ghi đầu ra / Số bản ghi rỗng bị loại | `35.632` bản ghi / `8.480` bản ghi |
| Số tài liệu đưa vào chỉ mục / Số miền | `27.150` tài liệu / `95` miền |
| Số tài liệu có phần giới thiệu / Chỉ có liên kết | `24.341` tài liệu / `17.236` tài liệu |
| Số kết quả riêng biệt sau khi gộp trùng (Lớp 3) | `24.667` kết quả (đã gộp `2.483` bản trùng) |

Sau khi có kho văn bản ba phần sạch sẽ và đã khử trùng, hệ thống chuyển sang chuẩn hóa đặc thù tiếng Việt và xây dựng cấu trúc chỉ mục ngược.

---

## 4. Xử lý văn bản tiếng Việt và chỉ mục ngược Apache Lucene (Chương 4 & Mục 5.1)

Tiếng Việt có hai đặc thù lớn ảnh hưởng trực tiếp đến độ chính xác của máy tìm kiếm: cùng một chữ có dấu có thể được mã hóa theo hai chuẩn Unicode khác nhau (dựng sẵn hoặc tổ hợp), và ranh giới từ không trùng với dấu cách vì nhiều từ ghép gồm hai hoặc nhiều âm tiết. Để giải quyết triệt để, toàn bộ tài liệu đầu vào và câu truy vấn của người dùng đều đi qua cùng một đường ống chuẩn hóa và tách từ thống nhất.

### 4.1 Chuẩn hóa Unicode NFC, hai luồng dấu và tách từ VnCoreNLP

Mọi văn bản từ lúc bóc tách cho tới lúc lập chỉ mục và nhận truy vấn đều được chuẩn hóa về **Unicode dựng sẵn NFC**, xóa ký tự rỗng, gộp khoảng trắng liên tiếp và chuyển về chữ thường. Tiếp đó, hệ thống duy trì song song **bản giữ dấu** và **bản xóa dấu** (bỏ dấu thanh, dấu phụ và chuyển `đ` thành `d`) để người dùng gõ không dấu vẫn tìm ra đúng tập tài liệu nhưng tài liệu khớp đúng dấu được cộng thêm điểm.

Đối với bước tách từ tiếng Việt, văn bản chuẩn hóa NFC được chia thành các khúc dài tối đa `8.000` ký tự (ưu tiên cắt tại cuối câu rồi đến dấu cách gần nhất) để đưa qua **VnCoreNLP 1.2**. Công cụ này nối các âm tiết thuộc cùng một từ ghép bằng dấu gạch dưới (như `học_bổng`) và loại bỏ từ chỉ gồm dấu câu. Kết quả tách từ được lưu vào bộ đệm nhằm tái sử dụng cho các văn bản không đổi ở những lần lập chỉ mục kế tiếp.

### 4.2 Cấu trúc chỉ mục ngược có vị trí đa trường

Apache Lucene cài đặt **chỉ mục ngược có vị trí**, trong đó mỗi từ trong từ điển trỏ tới danh sách thẻ định vị chứa mã tài liệu, tần suất và danh sách vị trí xuất hiện của từ đó. Việc lưu vị trí là điều kiện bắt buộc để kiểm tra các từ có đứng cạnh nhau và đúng thứ tự khi xử lý truy vấn nguyên câu. Riêng các đoạn trong phần *Giới thiệu* được đặt cách nhau một khoảng vị trí là `100` để truy vấn nguyên câu chỉ khớp bên trong từng đoạn riêng lẻ, tránh khớp nhầm vắt ngang từ cuối đoạn giới thiệu trước sang đầu đoạn giới thiệu sau.

Bảng sau tóm tắt các nhóm trường và quy mô chỉ mục Lucene thực tế được báo cáo ở Bảng 13 và Bảng 15.

| Nhóm trường / Chỉ số chỉ mục | Vai trò và giá trị thống kê |
| :--- | :--- |
| **Âm tiết xóa dấu** | Lập chỉ mục và lưu giá trị cho tiêu đề, nội dung, từng đoạn giới thiệu; quyết định tập tài liệu khớp bất kể gõ có dấu hay không. |
| **Âm tiết có dấu** | Lập chỉ mục giữ nguyên dấu cho cả ba phần nhằm tăng điểm tài liệu khớp đúng dấu thanh tiếng Việt. |
| **Từ (`VnCoreNLP`)** | Lập chỉ mục các từ ghép đã tách và xóa dấu để tăng điểm cho tài liệu khớp đúng nghĩa từ vựng tiếng Việt. |
| **Cặp âm tiết** | Lập chỉ mục các cặp hai âm tiết đứng liền kề và giữ nguyên dấu (`2.283.489` cặp khác nhau) làm dữ liệu ngữ cảnh cho bộ gợi ý. |
| **Kích thước bộ từ vựng** | Nội dung: `413.310` từ; Tiêu đề: `5.670` từ; Giới thiệu: `11.102` từ. |
| **Tài nguyên chỉ mục** | Tổng `27.150` tài liệu; dung lượng chỉ mục khoảng `196 MB`; thời gian lập chỉ mục khoảng `193` giây (khi đã có bộ đệm tách từ). |

Khi chỉ mục ngược đã sẵn sàng, hệ thống sử dụng cấu trúc đa trường này làm nền tảng để tính điểm xếp hạng kết quả cho từng câu truy vấn.

---

## 5. Xếp hạng Okapi BM25 và xử lý truy vấn (Mục 5.2 – 5.3)

Khi nhận câu truy vấn từ người dùng, dịch vụ tìm kiếm chuẩn hóa NFC, thống nhất các kiểu dấu ngoặc kép và phân tách cấu trúc truy vấn thành hai chế độ chính: truy vấn văn bản tự do và truy vấn nguyên câu. Cả hai chế độ đều sử dụng mô hình xếp hạng xác suất **Okapi BM25** mặc định của Apache Lucene.

### 5.1 Công thức và ý nghĩa các tham số Okapi BM25

Điểm liên quan giữa tài liệu $d$ và truy vấn $q$ trên từng trường được tính theo công thức chuẩn của BM25 với hai tham số mặc định của Lucene là $k_1 = 1{,}2$ và $b = 0{,}75$:

$$\text{score}(d, q) = \sum_{t \in q} \text{idf}(t) \cdot \frac{tf_{t,d} \cdot (k_1 + 1)}{tf_{t,d} + k_1 \cdot \left(1 - b + b \cdot \frac{L_d}{L_{\text{ave}}}\right)}$$

trong đó thành phần nghịch đảo tần suất tài liệu $\text{idf}(t)$ đo lường độ hiếm của từ khóa $t$ trên tổng số $N$ tài liệu của chỉ mục (với $df_t$ là số tài liệu chứa $t$):

$$\text{idf}(t) = \ln\left(1 + \frac{N - df_t + 0{,}5}{df_t + 0{,}5}\right)$$

Công thức này cân bằng ba yếu tố cốt lõi trong xếp hạng thông tin:

* **Độ hiếm của từ (`idf`):** Từ khóa xuất hiện ở càng ít tài liệu ($df_t$ nhỏ) thì mang lại đóng góp điểm càng lớn.
* **Độ bão hòa tần suất (`tf` và $k_1$):** Từ xuất hiện nhiều lần trong bài giúp tăng điểm, nhưng tham số $k_1 = 1{,}2$ giới hạn mức tăng để tránh hiện tượng một văn bản lặp lại từ khóa quá nhiều lần làm lệch xếp hạng.
* **Chuẩn hóa độ dài trường ($L_d / L_{\text{ave}}$ và $b$):** Tham số $b = 0{,}75$ chia chuẩn hóa theo tỷ lệ độ dài của tài liệu $L_d$ so với độ dài trung bình $L_{\text{ave}}$, đảm bảo các bài viết dài không mặc định chiếm ưu thế hơn các thông báo ngắn gọn nhưng đúng trọng tâm.

### 5.2 Cấu trúc truy vấn văn bản tự do và truy vấn nguyên câu

Đối với **truy vấn văn bản tự do**, hệ thống không tìm trên một trường đơn lẻ mà tổ hợp điểm BM25 từ một mệnh đề bắt buộc và ba mệnh đề tăng điểm:

* **Mệnh đề bắt buộc:** Tìm trên trường *âm tiết xóa dấu* với trọng số phân tầng theo tầm quan trọng ngữ nghĩa là **Tiêu đề ($\times 3$)**, **Nội dung ($\times 1$)** và **Giới thiệu ($\times 0{,}5$)**. Mặc định các từ nối bằng phép toán `AND` (*Chứa tất cả các từ*), hoặc `OR` khi người dùng chọn chế độ *Chứa ít nhất một từ*.
* **Các mệnh đề tăng điểm:** Cộng thêm điểm xếp hạng khi tài liệu khớp **cụm từ liền kề đúng thứ tự** ($\times 2$), khớp **âm tiết có dấu** (từng từ $\times 1{,}5$, cả cụm $\times 2$), hoặc khớp **từ ghép do VnCoreNLP tách** ($\times 0{,}4$).

Đối với **truy vấn nguyên câu**, hệ thống kiểm tra tính hợp lệ của các cặp dấu ngoặc kép sau khi thống nhất kiểu ký tự. Nếu số lượng dấu ngoặc kép là lẻ, hệ thống báo lỗi thiếu dấu ngoặc kép đóng cụm từ. Khi số lượng là chẵn, các đoạn nằm trong dấu ngoặc kép được chuyển thành truy vấn cụm từ (*phrase query*) kiểm tra các từ đứng liền kề đúng thứ tự dựa trên vị trí lưu trong chỉ mục ngược, còn các từ nằm ngoài ngoặc được xử lý như truy vấn tự do rồi kết hợp xếp hạng theo BM25.

---

## 6. Trọng tâm phần phụ trách của Đoàn Xuân Công Đạt (Mục 5.4, 5.5 và 6.3 – 6.4)

Phần phụ trách của **Đoàn Xuân Công Đạt** tập trung vào toàn bộ lớp tương tác thông minh và trải nghiệm người dùng cuối, bao gồm: gợi ý sửa lỗi chính tả và thêm dấu tiếng Việt, gợi ý từ khóa khi đang gõ (*autocomplete*), đo lường tốc độ truy vấn thực tế và xây dựng giao diện tìm kiếm **Ôrêka!**.

### 6.1 Gợi ý sửa lỗi chính tả và thêm dấu theo ngữ cảnh (Mục 5.4)

Trong thực tế tìm kiếm tiếng Việt, người dùng thường gõ không dấu hoặc gõ sai chính tả bàn phím (ví dụ `"hộc bổng"` thay vì `"học bổng"`). Nếu chỉ kiểm tra cô lập từng từ bằng khoảng cách soạn thảo Levenshtein đơn thuần, hệ thống không thể phát hiện các lỗi mà từ gõ sai vẫn là một từ tiếng Việt có nghĩa (như `"sử lý"` và `"xử lý"`). Vì vậy, hệ thống sử dụng phương pháp **kiểm tra trong ngữ cảnh** dựa hoàn toàn vào dữ liệu thực tế trích xuất từ chính chỉ mục của trường học thay vì từ điển bên ngoài:

* **Nguồn tri thức ngữ cảnh:** Hệ thống xây dựng một từ điển biến thể (gom các từ có dấu có cùng dạng không dấu) kết hợp với bảng thống kê tần suất xuất hiện của các **cặp âm tiết giữ dấu đứng liền kề** trong toàn kho tài liệu. Nhờ thống kê cặp từ này, hệ thống nhận biết được `"học bổng"` xuất hiện rất phổ biến còn `"hộc bổng"` gần như không tồn tại.
* **Quy trình gợi ý thêm dấu:** Khi nhận truy vấn gõ hoàn toàn không dấu, hệ thống tra cứu các biến thể có dấu trong từ điển và chọn ra dãy từ có **điểm cặp từ cao nhất**. Để tránh đưa ra gợi ý sai lệch, kết quả chỉ được kích hoạt khi **đủ bằng chứng**: đối với truy vấn nhiều từ, mọi cặp từ liền kề trong dãy có dấu phải xuất hiện trong ít nhất `3` tài liệu; đối với truy vấn một từ, biến thể phổ biến nhất phải xuất hiện trong ít nhất `5` tài liệu và nhiều gấp `3` lần biến thể đứng thứ hai.
* **Tác dụng kép và thứ tự ưu tiên:** Khi đủ bằng chứng, dạng có dấu được sử dụng trực tiếp để tăng điểm xếp hạng tài liệu đồng thời hiển thị dòng gợi ý trên giao diện. Chẳng hạn với truy vấn `"hong hoc"` (Hình 24), giao diện trả về `Khoảng 767 kết quả (0,02 giây)` kèm dòng *"Tìm với từ khóa có dấu: **hỏng hóc**"*. Trong trường hợp xuất hiện đồng thời cả gợi ý sửa lỗi chính tả và gợi ý thêm dấu, **gợi ý sửa lỗi luôn được ưu tiên**.

### 6.2 Gợi ý từ khóa khi đang gõ — Autocomplete (Mục 5.5)

Chức năng gợi ý từ khóa giúp người dùng nhanh chóng chọn được cụm từ chuẩn xác ngay từ những ký tự đầu tiên. Quy trình xây dựng và tra cứu bộ gợi ý được thiết kế thành sáu bước liên hoàn như sau:

1. **Thu thập nguồn ứng viên:** Lấy tiêu đề của toàn bộ tài liệu và các văn bản liên kết ngắn có độ dài từ `2` đến `6` âm tiết.
2. **Tách từ và sinh n-gram chuẩn nghĩa:** Tiêu đề được tách từ bằng VnCoreNLP (tận dụng lại bộ đệm từ bước lập chỉ mục) rồi gióng với âm tiết gốc để sinh ra các n-gram gồm `1` đến `3` từ liên tiếp, tổng độ dài từ `2` đến `6` âm tiết, với điều kiện **hai đầu cụm đều phải là thực từ** (loại bỏ các cụm cụt nghĩa kiểu *"học bổng của"*).
3. **Tính trọng số chống lặp nội dung:** Trọng số của mỗi cụm được tính bằng số tài liệu có **nội dung khác nhau** (dựa theo khóa nội dung trùng SHA-256) chứa cụm đó, ngăn việc một bài thông báo đăng chéo ở nhiều khoa làm đội trọng số ảo. Chỉ các cụm có trọng số từ `3` trở lên mới được giữ lại.
4. **Tra cứu khớp giữa chuỗi không dấu:** Các cụm từ hợp lệ được nạp vào **bộ gợi ý khớp giữa chuỗi** trên RAM sử dụng bộ phân tích xóa dấu. Nhờ vậy, khi người dùng gõ không dấu (như `"hoc b"`), hệ thống vẫn tìm được các cụm có dấu chứa các từ đã gõ, trong đó từ cuối cùng được khớp theo tiền tố.
5. **Sắp xếp kết quả theo bốn bậc ưu tiên:** Danh sách trả về tối đa `8` gợi ý và được sắp xếp theo bốn bậc giảm dần: (1) trùng hoàn toàn với phần đã gõ sau khi xóa dấu, (2) bắt đầu bằng phần đã gõ, (3) chứa phần đã gõ ở giữa chuỗi, và (4) các trường hợp còn lại. Trong cùng một bậc, cụm nào có trọng số lớn hơn sẽ đứng trước.
6. **Cập nhật ngầm không gián đoạn:** Bộ gợi ý được dựng trên một luồng nền khi máy chủ khởi động và tự động dựng lại trong khoảng `5–7` giây mỗi khi có bản cập nhật chỉ mục mới, trong khi bộ gợi ý cũ vẫn tiếp tục phục vụ bình thường.

### 6.3 Kết quả đo tốc độ truy vấn và giao diện demo `Ôrêka!` (Mục 6.3 – 6.4)

Bảng 16 trong báo cáo đo lường thực tế số lượng kết quả và thời gian xử lý của `12` truy vấn đại diện cho cả truy vấn có dấu, không dấu, sai chính tả và nguyên câu.

| Truy vấn thử nghiệm | Loại truy vấn | Số kết quả | Thời gian xử lý (ms) |
| :--- | :--- | :--- | :--- |
| `học bổng` | Có dấu, tự do | `1.405` | `118` |
| `hoc bong` | Không dấu, tự do | `1.405` | `55` |
| `hộc bổng` | Sai chính tả | `1.405` | `25` |
| `học phí` | Có dấu, tự do | `1.242` | `46` |
| `đồ án tốt nghiệp` | Có dấu, tự do | `1.103` | `44` |
| `hong hoc` | Không dấu (gợi ý thêm dấu) | `767` | `38` |
| `trí tuệ nhân tạo` | Có dấu, tự do | `717` | `40` |
| `ký túc xá` | Có dấu, tự do | `602` | `23` |
| `lịch thi cuối kỳ` | Có dấu, tự do | `464` | `53` |
| `tuyển sinh 2025` | Có dấu kèm số | `341` | `35` |
| `“quy chế đào tạo”` | Truy vấn nguyên câu | `87` | `15` |
| `“thực tập doanh nghiệp”` | Truy vấn nguyên câu | `62` | `8` |

Đáng chú ý ở ba truy vấn đầu tiên: dù người dùng gõ chuẩn (`học bổng`), gõ không dấu (`hoc bong`) hay gõ nhầm dấu (`hộc bổng`), hệ thống đều trả về cùng tập `1.405` kết quả nhờ mệnh đề bắt buộc trên trường âm tiết xóa dấu, với tốc độ phản hồi chỉ từ `8` đến `118 ms`.

Về mặt hiển thị, giao diện demo **Ôrêka!** được tinh gọn tập trung vào trải nghiệm tìm kiếm nhanh với bốn thành phần minh họa trực quan trong báo cáo:

* **Trang chủ:** Thiết kế tối giản với logo **Ôrêka!** trên nền hình Archimedes, thanh tìm kiếm ở trung tâm và nút **Nạp dữ liệu** ở góc trên bên phải.
* **Danh sách gợi ý khi gõ:** Hiển thị ngay bên dưới thanh tìm kiếm tối đa `8` cụm từ phù hợp, phần chữ được bổ sung thêm so với phần người dùng đã gõ được **in đậm** để dễ nhận biết.
* **Trang kết quả tìm kiếm:** Hiển thị số kết quả ước lượng và thời gian xử lý tính bằng giây (chẳng hạn `Khoảng 1.405 kết quả (0,03 giây)` với `"học bổng"`), tên miền, đường dẫn phân cấp, tiêu đề, ngày đăng (nếu có), đoạn trích tô đậm từ khóa và dòng gợi ý thêm dấu khi gõ không dấu.
* **Thanh phân trang:** Cho phép điều hướng qua các trang kết quả (`< Trước 1 2 3 ... 10 Sau >`) nằm ở cuối danh sách.

---

## 7. Bộ câu hỏi vấn đáp trọng tâm phục vụ bảo vệ

Phần tổng hợp dưới đây gồm các câu hỏi lý thuyết và kỹ thuật thường gặp khi bảo vệ đồ án, bao quát cả kiến thức nền tảng của hệ thống lẫn phần chuyên sâu về gợi ý và giao diện.

1. **Tại sao hệ thống không dùng truy vấn `LIKE` trong SQLite để tìm kiếm mà phải tích hợp thêm Apache Lucene?**
   Truy vấn `LIKE` trong cơ sở dữ liệu quan hệ phải quét tuần tự toàn bộ nội dung văn bản nên rất chậm khi kho tài liệu lớn, đồng thời không hỗ trợ tách từ tiếng Việt, không có cơ chế xếp hạng độ liên quan BM25 và không hỗ trợ tìm kiếm cụm từ hay gợi ý từ khóa như cấu trúc chỉ mục ngược có vị trí của Apache Lucene.

2. **Tại sao đã có `lxml` lại cần sử dụng thêm Apache Tika Server và `pypdf`?**
   Thư viện `lxml` chỉ phân tích được cây thẻ văn bản của các trang HTML, trong khi hệ thống website trường học chứa rất nhiều tài liệu đính kèm ở định dạng nhị phân như PDF, Word, Excel và PowerPoint. Apache Tika Server đảm nhận bóc tách văn bản và siêu dữ liệu từ các định dạng này, còn `pypdf` đóng vai trò phương án dự phòng riêng cho tệp PDF.

3. **Tại sao trong chỉ mục Lucene phải đặt khoảng cách vị trí `100` giữa các đoạn giới thiệu?**
   Phần giới thiệu của một trang được ghép từ nhiều văn bản liên kết độc lập trỏ tới từ các trang khác nhau. Đặt khoảng trống `100` vị trí giữa các đoạn đảm bảo khi người dùng thực hiện truy vấn nguyên câu, các từ chỉ được khớp bên trong từng đoạn riêng lẻ mà không bị khớp nhầm vắt ngang giữa cuối đoạn này và đầu đoạn kế tiếp.

4. **Tại sao bộ gợi ý sửa lỗi không chỉ dùng khoảng cách Levenshtein thuần túy mà phải kết hợp thống kê cặp âm tiết?**
   Khoảng cách Levenshtein thuần túy kiểm tra từng từ một cách cô lập nên không phát hiện được lỗi sai ngữ cảnh khi từ bị gõ nhầm vẫn là một từ tiếng Việt hợp lệ (như `"hộc bổng"` hoặc `"sử lý"`). Kết hợp tần suất cặp âm tiết liền kề trích từ chính chỉ mục trường học giúp hệ thống chấm điểm theo ngữ cảnh cả cụm từ để chọn phương án sửa đúng nghĩa nhất.

5. **Tại sao bộ gợi ý từ khóa lại tính trọng số theo "khóa nội dung trùng" thay vì đếm số lượng URL chứa cụm từ?**
   Trên hệ thống website trường học, một thông báo quan trọng thường được đăng lại y nguyên trên cổng chính và nhiều website khoa, viện. Tính trọng số theo số tài liệu có nội dung khác nhau (khóa SHA-256) ngăn việc một bài viết lặp lại làm thổi phồng trọng số của cụm từ gợi ý.

6. **Khi người dùng gõ truy vấn hoàn toàn không dấu, điều kiện nào quyết định hệ thống có bật gợi ý thêm dấu hay không?**
   Hệ thống chỉ kích hoạt gợi ý thêm dấu và dùng dạng có dấu để xếp hạng khi có đủ bằng chứng thống kê trong chỉ mục: với truy vấn nhiều từ thì mọi cặp từ liền kề phải xuất hiện trong ít nhất `3` tài liệu; với truy vấn một từ thì biến thể phổ biến nhất phải xuất hiện trong ít nhất `5` tài liệu và có số tài liệu nhiều gấp `3` lần biến thể đứng thứ hai. Nếu có cả gợi ý sửa lỗi chính tả và gợi ý thêm dấu, gợi ý sửa lỗi được ưu tiên.
