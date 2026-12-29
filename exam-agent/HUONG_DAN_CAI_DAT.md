# Hướng dẫn cài đặt và vận hành Exam Agent (Chuẩn hóa 3 môn: Hóa, Vật lí, Lịch sử)

## 1. Cấu trúc thư mục đã tạo
- `standardized-webs/` — 3 file `index.html` chuẩn hóa cho 3 repo:
  - `standardized-webs/hoaV2/index.html` (Hóa học 12 — giữ nguyên bản chuẩn hiện tại)
  - `standardized-webs/vatli12/index.html` (Vật lí 12 — từ `VATLY/index_vat_li_12.html`)
  - `standardized-webs/Lich-su/index.html` (Lịch sử 12 — đã nâng cấp thêm hiển thị ảnh `data/images/` + đọc được cả 2 định dạng `question_bank` và `bank`, giữ nguyên giao diện đỏ-vàng)
- `exam-agent/` — Bộ Agent trung tâm dùng chung:
  - `config/subjects.json`: Cấu hình tất cả môn, phân loại chính/phụ, ngày bắt đầu chương, ngày thi, chỉ tiêu, nguồn tin cậy.
  - `core/scheduler.py`: Tính giai đoạn hiện tại, giới hạn **tối đa 1 đề/web/ngày**, dừng khi đủ chỉ tiêu, cảnh báo trước hạn thi 14 ngày.
  - `core/crawler.py`: Tìm theo từ khóa giai đoạn (Tavily) + trang nguồn, tôn trọng `robots.txt`.
  - `core/extractor.py`: Đọc `.pdf`, `.doc/.docx` (qua LibreOffice + trích xuất ảnh `word/media/`), `.txt`/HTML, ảnh; lọc mã HTML lạ.
  - `core/llm.py`: Gọi Gemini (`gemini-3-flash-preview`), giải kiểm tra chéo lần 2 và gắn nhãn `(Đáp án do AI giải)` nếu đề thiếu đáp án.
  - `core/validator.py`: Chuẩn hóa `level` (`nb/th/vd/vdc`), chống trùng lặp câu/đề, xuất JSON chuẩn `exams` và `question_bank`.
  - `core/publisher.py`: Cập nhật `data/exams/`, `data/bank/`, `data/images/`, `data/manifest.json` và push sang repo từng môn.
  - `.github/workflows/daily_agent.yml`: Tự chạy hằng ngày lúc 08:00 (giờ VN).

---

## 2. Các bước cài đặt lên GitHub

### Bước 1: Đồng bộ 3 file web chuẩn lên GitHub
1. Copy `standardized-webs/Lich-su/index.html` đè lên `index.html` trong repo `riwiku/Lich-su`.
2. Đảm bảo repo `riwiku/vatli12` đã tồn tại và chứa `standardized-webs/vatli12/index.html` đổi tên thành `index.html` (cùng thư mục `data/`).
3. Repo `riwiku/hoaV2` giữ nguyên `index.html` hiện tại.

### Bước 2: Đưa thư mục `exam-agent` lên repo GitHub `riwiku/exam-agent`
Tạo repo mới tên `exam-agent` trên GitHub (có thể để Private) và đẩy toàn bộ nội dung trong thư mục `exam-agent/` lên nhánh `main` (lưu ý giữ nguyên thư mục ẩn `.github/workflows/daily_agent.yml`).

### Bước 3: Tạo GitHub Personal Access Token (`GH_PAT`)
Vì Agent cần ghi dữ liệu sang **nhiều repo** (`hoaV2`, `vatli12`, `Lich-su`, ...):
1. Vào GitHub → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** (hoặc Classic token).
2. Cấp quyền **Read and Write** mục **Contents** cho các repo: `exam-agent`, `hoaV2`, `vatli12`, `Lich-su` (và các repo môn bạn thêm sau này).
3. Copy chuỗi token vừa tạo.

### Bước 4: Khai báo GitHub Secrets trong repo `exam-agent`
Vào repo `riwiku/exam-agent` → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**, thêm 3 secret:
- `GEMINI_API_KEY`: Lấy miễn phí tại [Google AI Studio](https://aistudio.google.com/).
- `TAVILY_API_KEY`: Lấy miễn phí (1.000 credits/tháng) tại [Tavily](https://tavily.com/).
- `GH_PAT`: Token đã tạo ở Bước 3.

### Bước 5: Chạy thử 1 đề trên GitHub Actions trước khi mở rộng
1. Vào tab **Actions** trong repo `riwiku/exam-agent` → chọn **Daily Exam Agent** → bấm **Run workflow**.
2. Nhập `hoa` vào ô **Chạy riêng 1 môn** để test 1 môn trước.
3. Kiểm tra log chạy trong GitHub Actions và kiểm tra repo `riwiku/hoaV2` xem file JSON mới + `data/manifest.json` đã xuất hiện chưa. Nếu ổn, bỏ trống ô môn để chạy cho cả 3 môn hằng ngày.

---

## 3. Chạy thử trên máy tính Windows (Dry-run)
```powershell
cd "d:\----------------------Webhoctap---------------------------\exam-agent"
$env:GEMINI_API_KEY = "YOUR_KEY"
# Chạy thử 1 đề cho môn Hóa ở chế độ không push GitHub:
py main.py --subject hoa --dry-run
```
- Để thêm môn mới sau này (Toán, Tiếng Anh, Công nghệ, Tin học...), bạn chỉ cần thêm một khối cấu hình tương tự vào danh sách `subjects` trong `config/subjects.json` mà không cần sửa code Python.
