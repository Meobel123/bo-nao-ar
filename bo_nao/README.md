# bo_nao/ — mã nguồn server

Gói Python chứa toàn bộ "bộ não". Chạy server: `uv run python -m bo_nao`.

**Đường đi của một câu nói:** `app.py` nhận tin từ Unity → `turn_queue.py` xếp lượt → `brain.py` ghép lời nhắc (`prompt.py`), gọi AI (`llm.py`), gọi công cụ nếu cần (`tools/`) → `gate.py` kiểm tra đầu ra → `app.py` gửi `reply` (kèm giọng đọc từ `giong.py`).

| File | Làm gì |
|---|---|
| `__main__.py` | Chạy server, lắng nghe trên `0.0.0.0`, cổng lấy từ `PORT` trong `.env` (mặc định 8000) |
| `app.py` | Server FastAPI: đường WebSocket `/ws` theo `PROTOCOL.md`, trang thử `/`, file giọng `/giong/`, nhạc `/nhac/`, hai đường thử `/nghe`, `/noi` |
| `turn_queue.py` | Hàng chờ lượt của mỗi kết nối: chạy từng câu theo thứ tự, hủy lượt khi Unity gửi `interrupt` |
| `contract.py` | Đọc `contract.json`, định nghĩa khuôn mọi tin gửi và nhận (pydantic) |
| `brain.py` | Một lượt suy nghĩ: lời nhắc, gọi AI, gọi công cụ, thử lại khi đầu ra hỏng, nhớ, quên |
| `prompt.py` | Ghép lời nhắc hệ thống theo đúng 5 phần của bản giao việc |
| `llm.py` | Lớp `LLMClient`: mọi lời gọi AI đi qua đây. `GeminiClient`, và `FallbackLLMClient` tự đổi sang mô hình dự phòng |
| `gate.py` | Cổng kiểm tra 6 bước: đầu ra sai khuôn, hành động lạ hay cắt ngang việc đang làm, chữ quá dài, lệnh sai đều bị sửa hoặc bỏ |
| `state.py` | Trạng thái nhân vật: đang đứng, ngồi hay nhảy; có nhạc hay không |
| `memory.py` | Bộ nhớ ngắn hạn của một cuộc trò chuyện (tóm tắt khi dài) |
| `ky_uc.py` | Bộ nhớ dài hạn (SQLite trong `data/`). Xem danh sách: `uv run python -m bo_nao.ky_uc` |
| `giong.py` | Nghe giọng thành chữ (whisper) và đọc chữ thành giọng (VieNeu). Tải mô hình: `uv run python -m bo_nao.giong tai` |
| `config.py` | Đọc `config/` và `.env` |
| `log.py` | Ghi `logs/server.log` và `logs/turns.jsonl` (mỗi lượt một dòng) |
| `chat_cli.py` | Trò chuyện bằng dòng lệnh, không cần Unity: `uv run python -m bo_nao.chat_cli` |
| `cau_thu.py` | Chạy bộ 20 câu thử qua AI thật, so nhiều mô hình: `uv run python -m bo_nao.cau_thu` |
| `tools/` | Các công cụ AI được gọi: thời tiết, tra internet, nhạc, quên (xem `tools/README.md`) |

Không viết cứng đường dẫn hay cấu hình trong code: cấu hình ở `config/` và `contract.json`, bí mật ở `.env`.
