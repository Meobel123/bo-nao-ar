# Nhật ký dự án

## Trạng thái hiện tại

- Giai đoạn: 1 (khung WebSocket theo hợp đồng, trả lời cố định, chưa gọi AI) đã xong, chưa commit.
- Kho GitHub: `Meobel123/bo-nao-ar`, nhánh `main`.
- Quyết định tạm (ghi trong `PROTOCOL.md`, chờ chủ dự án chốt): đường `/ws`, cổng 8000; `ping` chỉ ghi log, không trả lời; `interrupt` và `music_ended` chỉ ghi log.
- Việc tiếp theo (khi được giao): nối AI thật qua lớp `LLMClient`, `persona.yaml` tạm, cổng kiểm tra đầu ra (sửa cảm xúc/hành động lạ, làm sạch text, thử lại khi JSON hỏng), bộ nhớ ngắn hạn, timeout 15 giây. Khi đó thêm `httpx` để gọi API.

## Câu hỏi đang chờ chủ dự án trả lời

1. Đường dẫn và cổng WebSocket mà Unity sẽ nối vào (đề xuất `ws://<địa chỉ máy>:8000/ws`).
2. Khi Unity gửi `ping`, server có cần trả lời không, và trả bằng tin gì (đề xuất `{"type": "pong"}`)?
3. Tin server tự gửi mà không trả lời câu nào (ví dụ gửi `action: idle` sau `music_ended`, vốn không có `id`): dùng `type` gì, `id` để trống hay bỏ hẳn?
4. Nối lại sau khi rớt mạng: đặc tả muốn giữ phiên 5 phút, nhưng hợp đồng chưa có trường nào để nhận ra "đây là cùng một người vừa rớt mạng". Có thêm trường (ví dụ `session_id`) không, hay tạm coi chỉ có một người dùng nên cứ nối lại là cùng phiên?
5. `contract.json` "dùng chung": Unity có đọc cùng file này không? Bản gốc nằm ở kho của ai?
6. Danh sách cảm xúc "có thể đổi trước khi chốt": khi nào chốt?
7. Danh sách mã lỗi trong `error` (hiện có `llm_timeout`, `rate_limited`, `offline`): Unity có xử lý riêng từng mã không, hay chỉ đọc `text`?
8. Tên nhân vật, cách xưng hô (đặc tả có chỗ dùng "mình", có chỗ dùng "em") và nội dung thật của `persona.yaml`.
9. Ai tạo khóa API Gemini, và dùng gói miễn phí khi thử nghiệm có được không (gói miễn phí cho phép Google dùng nội dung trò chuyện)?
10. Nơi mặc định cho thời tiết (`location.yaml`): thành phố nào? (Cần ở giai đoạn thời tiết, hỏi sớm cho tiện.)

## Lịch sử

- 2026-12-13: Khởi tạo thư mục dự án với `CLAUDE.md`, `NHAT_KY.md` và `docs/BAN_GIAO_VIEC.md`.
- 2026-12-13: Giai đoạn 0. Máy đã có git 2.50.1; cài uv 0.13.15 vào `~/.local/bin`; cài Python 3.12.16 qua uv và ghim bằng `.python-version`. Khởi tạo kho git (nhánh `main`, chưa commit). Tạo `.gitignore`, `.env.example`, `.env` (giá trị trống, git bỏ qua đúng), `README.md`, `pyproject.toml` tối thiểu (chưa có thư viện) và `uv.lock`. Chưa viết code server, chưa có test.
- 2026-12-13: Đã commit và đẩy giai đoạn 0 lên GitHub (commit `Giai đoạn 0`).
- 2026-12-13: Giai đoạn 1. Thêm thư viện fastapi, uvicorn, pydantic, python-dotenv; nhóm dev: pytest, httpx2 (Starlette khuyên dùng thay httpx cho TestClient). Tạo `contract.json`, `PROTOCOL.md` (chép nguyên văn mục hợp đồng + mục quyết định tạm), gói `bo_nao/` (`contract.py` khuôn tin lên/xuống, `app.py` server, `log.py`, `__main__.py`), trang thử `web/index.html`, `.claude/launch.json` (cấu hình xem thử trong app Claude). Kết quả: `uv run pytest` 51 test qua. Thử bằng trình duyệt: gửi câu nhận status `thinking` rồi reply đúng id; ping và tin sai khuôn không làm ngắt kết nối, log ghi đủ. Lưu ý nhỏ: chạy test cũng ghi vào `logs/server.log`.
