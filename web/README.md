# web/ — trang thử

`index.html` là trang thử bộ não trên trình duyệt, không cần Unity. Chạy server rồi mở `http://localhost:8000`.

- Gõ chữ: gửi `user_text`, xem `status` và `reply` y như Unity nhận.
- Nói: bấm "🎤 Nói", nói, bấm "⏹ Dừng". Trang gửi giọng qua WebSocket giống Unity (`audio_start`, khung âm thanh, `audio_end`), hiện chữ server nghe được, phát giọng nhân vật từ `voice_url` (tích "🔊 Đọc thành tiếng"). Micro chỉ chạy khi mở bằng `localhost`.
- Nút thử nhanh: `ping`, `interrupt`, `music_ended`, tin sai khuôn, loại tin lạ.
- Nhạc: trang tự phát bài trong lệnh `play_music`, có nút "Hết bài" để giả lập Unity báo hết bài.

Đây chỉ là công cụ thử, không phải phần của ứng dụng. Thử bằng dòng lệnh: `uv run python -m bo_nao.chat_cli`.
