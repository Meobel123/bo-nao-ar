# tests/ — kiểm thử tự động

Chạy toàn bộ bằng một lệnh, từ thư mục dự án:

```bash
uv run pytest
```

Test dùng AI giả và công cụ giả (`conftest.py`), không gọi mạng, không tốn tiền API. Log và dữ liệu của test ghi vào thư mục tạm, không lẫn vào `logs/`, `data/` thật.

| File | Kiểm tra |
|---|---|
| `test_contract.py` | Khuôn tin theo `contract.json` |
| `test_websocket.py` | Đường `/ws`: status trong 1 giây, reply, bảng xử lý lỗi, nhật ký lượt |
| `test_interrupt.py` | Hủy lượt khi Unity gửi `interrupt` |
| `test_gate.py` | Cổng kiểm tra đầu ra AI |
| `test_prompt_memory.py` | Lời nhắc 5 phần, bộ nhớ ngắn hạn |
| `test_llm.py`, `test_du_phong.py` | Gọi Gemini (mạng giả), tự đổi sang mô hình dự phòng |
| `test_tool_flow.py`, `test_registry.py` | Luồng gọi công cụ, tự nạp công cụ |
| `test_weather.py`, `test_search.py`, `test_music.py` | Từng công cụ |
| `test_ky_uc.py` | Bộ nhớ dài hạn, quên |
| `test_giong.py`, `test_giong_ws.py` | Nghe, đọc; giọng nói qua WebSocket |
| `test_chat_cli.py` | Công cụ trò chuyện bằng dòng lệnh (chạy server thật ở cổng trống) |
| `test_cau_thu.py` | Lệnh chạy bộ câu thử và báo cáo so sánh |

`cau_thu_20.txt` là bộ 20 câu thử cố định để chạy qua AI thật (`uv run python -m bo_nao.cau_thu`). Không đổi câu cũ để còn so được giữa các lần chạy.

Mỗi tính năng mới cần có test ở đây.
