# Bộ não AI cho nhân vật đồng hành AR

## Về dự án

- Đây là server Python làm "bộ não" cho một nhân vật AR. Ứng dụng Unity trên điện thoại Android (do chủ dự án làm) nối vào server qua WebSocket.
- Đặc tả đầy đủ nằm ở `docs/BAN_GIAO_VIEC.md`. Đọc kỹ trước khi làm bất cứ việc gì.
- Hợp đồng giao tiếp với Unity không được tự ý đổi. Nếu buộc phải đổi, hỏi người dùng trước, cập nhật `PROTOCOL.md` và nhắc người dùng báo chủ dự án.
- Tiến độ và việc tiếp theo nằm ở `NHAT_KY.md`. Đọc file này ở đầu mỗi phiên.

## Về người dùng

- Người dùng không biết lập trình. Giải thích bằng tiếng Việt đơn giản. Khi buộc phải dùng thuật ngữ, giải thích nó trong một câu.
- Làm từng giai đoạn một theo `NHAT_KY.md`. Không làm sang giai đoạn sau khi chưa được yêu cầu.
- Xong mỗi việc, nói rõ người dùng cần làm gì để tự thử (từng bước, lệnh nào thì đưa sẵn để chép), và kết quả đúng trông như thế nào.
- Hỏi trước khi làm việc khó đảo ngược: xóa file, đổi cấu trúc thư mục, đổi hợp đồng giao tiếp, cài phần mềm ngoài thư mục dự án.

## Quy ước kỹ thuật

- Python 3.12, quản lý bằng uv. Commit `pyproject.toml`, `uv.lock` và `.python-version`. Không cài thư viện bằng pip trực tiếp.
- FastAPI cho WebSocket, pydantic để kiểm tra khuôn JSON, httpx để gọi API, pytest để kiểm thử.
- Gọi LLM qua một lớp `LLMClient`, để đổi nhà cung cấp hoặc mô hình chỉ cần đổi cấu hình.
- Mọi file văn bản đọc và ghi với `encoding="utf-8"`.
- Đường dẫn tính tương đối từ thư mục dự án. Không viết cứng đường dẫn kiểu `/Users/...`, vì dự án sẽ được chuyển sang máy khác để chạy.
- Cấu hình nằm trong `contract.json` và thư mục `config/` (`persona.yaml`, `location.yaml`, `devices.yaml`), không viết cứng trong code.
- Bí mật (API key, mã truy cập) chỉ nằm trong `.env`. Có `.env.example` liệt kê tên biến, để trống giá trị. Không bao giờ đọc, in ra, ghi log hay commit giá trị trong `.env`.
- `.gitignore` phải loại: `.env`, `.venv/`, `__pycache__/`, `logs/`, `data/` (file SQLite ký ức), `nhac/` (file mp3).
- Server lắng nghe trên `0.0.0.0`, cổng đọc từ `.env` (mặc định 8000), để điện thoại cùng mạng Wi-Fi nối vào được.
- Mỗi tính năng có test tự động. Chạy `uv run pytest` và báo kết quả trước khi nói là xong.
- Cách chạy server ghi trong `README.md` bằng tiếng Việt, chỉ một lệnh.

## Cuối mỗi phiên

- Cập nhật `NHAT_KY.md`: đã làm gì, kết quả thử, việc còn dở, bước tiếp theo.
