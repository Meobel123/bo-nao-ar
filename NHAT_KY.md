# Nhật ký dự án

## Trạng thái hiện tại

- Giai đoạn: 0 (chuẩn bị) đã xong. Chờ trả lời các câu hỏi bên dưới và chờ người dùng giao giai đoạn 1.
- Việc tiếp theo: giai đoạn 1, trò chuyện cơ bản qua WebSocket (hợp đồng giao tiếp, `contract.json`, `persona.yaml` tạm, lớp `LLMClient`, cổng kiểm tra đầu ra, bộ nhớ ngắn hạn, test).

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
