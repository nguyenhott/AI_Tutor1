# Benchmark TutorFlow bằng k6

Benchmark chạy trên Windows với [k6 mã nguồn mở](https://grafana.com/docs/k6/latest/set-up/install-k6/), không cần tài khoản cloud. Script chỉ gọi `http://127.0.0.1`, không dùng Google Sign-In, Google Calendar hay upload. Nó mô phỏng yêu cầu HTTP, không đo tốc độ render trong trình duyệt và không kiểm thử 2.000 tài khoản riêng biệt.

## 1. Chuẩn bị

Cài k6 bằng `winget install k6 --source winget`, hoặc dùng bộ cài/bản `.exe` từ [Grafana](https://grafana.com/docs/k6/latest/set-up/install-k6/#windows). Mở terminal PowerShell mới và kiểm tra `k6 version`.

Nếu đã có bản portable trong `.tools\k6`, chạy từ thư mục gốc của project để dùng `k6` trong terminal hiện tại mà không cần cài lại:

```powershell
$k6Exe = Get-ChildItem -LiteralPath .\.tools\k6 -Recurse -Filter k6.exe | Select-Object -First 1
Set-Alias -Name k6 -Value $k6Exe.FullName
k6 version
```

Trong terminal dành cho backend:

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
$env:LEARNING_DB_PATH = "$PWD\data\performance\tutorflow.sqlite"
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-access-log
```

Benchmark dùng SQLite riêng, nhưng giữ bộ tài liệu và chỉ mục RAG hiện có; không upload, xóa hoặc reindex tài liệu trong lúc đo. Nên dừng backend demo khác để chúng không tranh tài nguyên. Không dùng `--reload` và không cần `npm start`. Kiểm tra `http://127.0.0.1:8001/health` trả `{"status":"ok"}`. Nếu cổng bận, đổi cổng backend và thêm `-e PORT=<cong>` vào các lệnh k6.

## 2. Đo web và API

Mở terminal khác:

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo
k6 run -e SMOKE=1 .\performance\tutorflow.k6.js
k6 run -e USERS=100 --summary-export=.\performance\web-100.json .\performance\tutorflow.k6.js
```

Smoke test thử toàn bộ route một lần để xác nhận phản hồi đúng, không áp ngưỡng p95 cho một mẫu. Mỗi bài test tải tăng dần trong 30 giây, giữ mức tải trong 120 giây (đổi với `-e HOLD_SECONDS=...`), rồi giảm tải. Khi mức hiện tại đạt mục tiêu, chạy lại dòng thứ hai cho từng mốc **250, 500, 1.000, 2.000**, và đổi tên file JSON tương ứng. Không cần chạy mức cao hơn khi mức trước đã lỗi hoặc máy phát tải đã hết tài nguyên.

Mỗi VU tải HTML, JS, CSS một lần, rồi luân phiên gọi API danh sách môn, tài liệu, tiến độ và study plan, nghỉ 3–7 giây giữa các thao tác. Đây là một giả định về hành vi, không phải lưu lượng quan sát từ người dùng thực. 2.000 VU không phải 2.000 request/giây; nếu sau này cần giữ cố định số thao tác/giây ngay cả khi server chậm, dùng [arrival-rate executor](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/ramping-arrival-rate/).

### Xuất biểu đồ cho buổi demo web

Sau khi các mốc nhỏ đã đạt, dùng PowerShell trong thư mục `demo` ở bước 2. Giữ nguyên backend đang chạy trên cổng 8001. Lệnh dưới đây tạo báo cáo HTML xem được offline và số liệu JSON để đối chiếu:

```powershell
$env:K6_WEB_DASHBOARD = "true"
$env:K6_WEB_DASHBOARD_PORT = "-1"
$env:K6_WEB_DASHBOARD_PERIOD = "3s"
$env:K6_WEB_DASHBOARD_EXPORT = "$PWD\performance\web-2000.html"
k6 run -e MODE=web -e USERS=2000 -e HOLD_SECONDS=120 --summary-export=.\performance\web-2000.json .\performance\tutorflow.k6.js
```

Mở `performance\web-2000.html`, chụp đường **VUs** trong đoạn giữ tải cùng với **HTTP Request Failed** và **HTTP Request Duration (p95)**. Chụp thêm phần **THRESHOLDS** ở terminal. Ghi rõ đây là lượt đo sau smoke test (cache đã được làm nóng). Khi chạy bài khác, đổi tên file export để không ghi đè báo cáo.

## 3. Đo AI riêng

Cần Ollama đang chạy, các model chat/quiz/embedding đã cài và có tài liệu được gán cho `C Programming`. Chạy smoke từng chức năng trước:

```powershell
k6 run -e MODE=chat -e SMOKE=1 .\performance\tutorflow.k6.js
k6 run -e MODE=quiz -e SMOKE=1 .\performance\tutorflow.k6.js
k6 run -e MODE=chat -e USERS=1 --summary-export=.\performance\chat-1.json .\performance\tutorflow.k6.js
```

Chạy tiếp từng mức **2, 5, 10**, tối đa **20** nếu đạt; đổi `MODE=quiz` để đo sinh hai câu trắc nghiệm. Đây là hai lượt đo độc lập, không phải bài test tải hỗn hợp. Chat đo đến lúc API trả toàn bộ câu trả lời, giới hạn chờ 90 giây như frontend. Quiz HTTP 200 nhưng `generation_failed`, không sinh đủ câu hoặc dùng fallback vẫn tính là lỗi nội dung. Chat sẽ ghi hội thoại vào SQLite benchmark; dùng file DB mới cho mỗi nhóm thử nghiệm khi cần so sánh cùng một trạng thái ban đầu.

## 4. Đọc kết quả

- `http_reqs/s`: thông lượng; `p(95)` và `p(99)`: thời gian phản hồi của 95% và 99% request, xem riêng theo route. Bản tóm tắt gộp cả các đoạn tăng, giữ và giảm tải.
- `http_req_failed`: tỷ lệ lỗi HTTP/kết nối; `checks`: xác nhận phản hồi đúng nội dung. Mục tiêu ban đầu: lỗi HTTP dưới 1%, trên 99% kiểm tra nội dung đạt, p95 dưới 1 giây cho mỗi route web, dưới 30 giây cho chat và 60 giây cho quiz. Đây là mục tiêu thử nghiệm, không phải kết quả đã đo hay SLA.
- Theo dõi CPU/RAM của k6 và Uvicorn, GPU/VRAM và hàng đợi của Ollama. Nếu k6 và backend chạy cùng một máy thì kết quả đo cả sự tranh tài nguyên; muốn kết luận cho triển khai thật, cần kiểm thử lại trên staging với máy phát tải riêng và dữ liệu giả tương đương.
- Bảng báo cáo gợi ý: **bài test | VU | req/s | p95 | p99 | % lỗi HTTP | % lỗi nội dung | CPU/RAM/GPU**. Ghi thêm cấu hình máy, phiên bản model và thời gian giữ tải.

Không trỏ bài test tải cao vào Colab hoặc `trycloudflare.com`: [Quick Tunnels giới hạn 200 yêu cầu đang xử lý](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/#limitations), không phải 200 tài khoản, và [Colab không bảo đảm tài nguyên](https://research.google.com/colaboratory/faq.html#resource-limits). Dùng localhost hoặc môi trường staging riêng mà bạn được phép kiểm thử.
