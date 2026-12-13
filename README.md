# Bộ não AI cho nhân vật đồng hành AR

Server Python làm "bộ não" cho nhân vật AR: nhận câu người dùng nói từ ứng dụng Unity qua WebSocket, rồi trả về câu trả lời kèm một cảm xúc và một hành động. Đặc tả đầy đủ ở `docs/BAN_GIAO_VIEC.md`, tiến độ ở `NHAT_KY.md`.

## Cần có trên máy

- git
- uv (công cụ quản lý Python). Cài một lần:

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

uv sẽ tự tải đúng Python 3.12 cho dự án, không cần cài Python riêng.

## Chuẩn bị lần đầu

1. Chép file mẫu cấu hình bí mật: `cp .env.example .env`
2. Mở `.env` và điền các khóa API cần dùng (xem chú thích trong file).

## Chạy server

```bash
uv run python -m bo_nao
```

Rồi mở trang thử ở `http://localhost:8000`. Tắt server: bấm `Ctrl+C` trong cửa sổ Terminal đang chạy nó.

- Unity (hoặc điện thoại cùng mạng Wi-Fi) nối vào `ws://<địa chỉ máy>:8000/ws`. Xem địa chỉ máy Mac bằng lệnh `ipconfig getifaddr en0`.
- Đổi cổng: điền `PORT=` trong `.env`.
- Log nằm ở `logs/server.log` (nhật ký chạy chung) và `logs/turns.jsonl` (mỗi lượt trò chuyện một dòng: câu nhận được, đầu ra thô của AI, những gì đã sửa, câu gửi đi, thời gian). Muốn không ghi nội dung trò chuyện: đặt `log_conversation: false` trong `config/settings.yaml`. Khóa API không bao giờ được ghi vào log.
- Cần khóa Gemini trong `.env` (`LLM_API_KEY=`). Tên mô hình và các thiết lập khác ở `config/settings.yaml`; tính cách nhân vật ở `config/persona.yaml`. Sửa xong thì tắt và chạy lại server.
- Khuôn tin nhắn với Unity: xem `PROTOCOL.md` và `contract.json`.
- Thời tiết: nhân vật tự lấy từ Open-Meteo (miễn phí, không cần khóa). Nơi mặc định (khi hỏi mà không nói nơi nào) ở `config/location.yaml`, hiện là Thành phố Hồ Chí Minh. Kết quả được nhớ tạm 12 phút cho mỗi nơi.
- Tra cứu internet: nhân vật tự tra bằng Tavily khi cần tin mới (tin tức, giá cả, kết quả trận đấu…). Cần khóa Tavily: đăng ký miễn phí ở tavily.com (1.000 lượt mỗi tháng, không cần thẻ), dán khóa vào dòng `TAVILY_API_KEY=` trong `.env`. Số lượt đã dùng trong tháng ghi ở `data/search_usage.json`; hết lượt thì nhân vật nói thật là chưa tra được. Danh sách trang bị chặn và các giới hạn nằm ở mục `search` trong `config/settings.yaml`.
- Nhạc: chép file mp3 vào thư mục `nhac/` (đặt tên kiểu `Tên bài - Tác giả.mp3`). Muốn ghi thể loại, tâm trạng, giấy phép thì sửa `nhac/danh_sach.yaml`. Không tìm thấy bài trong `nhac/` thì nhân vật tìm trên Jamendo (cần `JAMENDO_CLIENT_ID=` trong `.env`, lấy ở devportal.jamendo.com). Điện thoại tải file nhạc qua `http://<địa chỉ máy>:8000/nhac/...`; trang thử tự phát nhạc, có nút "Hết bài" để giả lập Unity báo hết bài.
- Ký ức: khi kết nối đóng, nhân vật ghi lại tối đa 5 điều đáng nhớ về bạn (tên, sở thích, điều đã hẹn) vào `data/ky_uc.sqlite`, lần sau nói chuyện vẫn nhớ. Nói "quên chuyện đó đi" thì nhân vật xóa chuyện đó; nói "xóa hết những gì em nhớ" thì xóa sạch. Rớt mạng rồi nối lại trong 5 phút vẫn còn lịch sử trò chuyện. Xem danh sách ký ức đang lưu:

  ```bash
  uv run python -m bo_nao.ky_uc
  ```

- Nghe và nói bằng giọng (tùy chọn): tải mô hình một lần (khoảng 1,2 GB, lưu ở `mo_hinh/`, không lên git). Giọng đọc mặc định là VieNeu, giọng nữ "Thục Đoan"; đổi giọng hoặc đổi sang Piper ở mục `voice` trong `config/settings.yaml`:

  ```bash
  uv run python -m bo_nao.giong tai
  ```

  Rồi khởi động lại server. Trên trang thử: bấm "🎤 Nói", nói một câu, bấm "⏹ Dừng"; tích "🔊 Đọc thành tiếng" để nghe nhân vật đọc câu trả lời. Micro chỉ dùng được khi mở trang bằng `http://localhost:8000` (trình duyệt chặn micro ở địa chỉ mạng không có https). Unity dùng được qua `POST /nghe` và `POST /noi`, xem `PROTOCOL.md`.
- An toàn: lượt nào nhân vật đã tra internet thì server tự khóa mọi lệnh điều khiển (nhạc, âm lượng, thiết bị) trong lượt đó, để nội dung trên mạng không thể ra lệnh cho nhân vật.

## Chạy kiểm thử

```bash
uv run pytest
```

## Chạy bộ 20 câu thử qua Gemini thật

Dùng sau mỗi lần sửa `config/persona.yaml`, để xem giọng nhân vật còn nhất quán không. Câu thử nằm ở `tests/cau_thu_20.txt`.

```bash
uv run python -m bo_nao.cau_thu
```

Mất khoảng 2 phút (nghỉ 4 giây giữa các câu để không vượt giới hạn gói miễn phí). Báo cáo ghi vào `logs/cau_thu/`, tên file có ngày giờ và tên mô hình. Thử mô hình khác: thêm `--model ten-mo-hinh`.
