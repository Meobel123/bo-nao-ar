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
- Log nằm ở `logs/server.log`.
- Khuôn tin nhắn với Unity: xem `PROTOCOL.md` và `contract.json`.

## Chạy kiểm thử

```bash
uv run pytest
```
