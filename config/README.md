# config/ — cấu hình

Sửa xong thì tắt và chạy lại server. Bí mật (khóa API) **không** để ở đây mà ở `.env`.

| File | Nội dung |
|---|---|
| `settings.yaml` | Thiết lập chung: mô hình AI và mô hình dự phòng (`llm`), bộ nhớ (`memory`), ký ức (`long_term_memory`), giọng nói (`voice`), giữ phiên khi rớt mạng (`session`), ghi log (`logging`), tra cứu (`search`), nhạc (`music`), múi giờ, giá mô hình cho lệnh so sánh (`cau_thu`) |
| `persona.yaml` | Tính cách nhân vật: tên, cách xưng hô, quy tắc, ví dụ hội thoại. **Bản tạm**, chờ chủ dự án gửi nội dung thật. Giữ dưới khoảng 800 từ vì được gửi lại mỗi lượt |
| `location.yaml` | Nơi mặc định khi hỏi thời tiết mà không nói nơi nào (đang là TP. Hồ Chí Minh) |

Chỉnh tính cách nhanh: sửa `persona.yaml`, chạy lại server, thử bằng `uv run python -m bo_nao.chat_cli`, rồi chạy bộ 20 câu thử `uv run python -m bo_nao.cau_thu` để so với lần trước.

Danh sách cảm xúc, hành động, lệnh dùng chung với Unity nằm ở `contract.json` (thư mục gốc), không ở đây.
