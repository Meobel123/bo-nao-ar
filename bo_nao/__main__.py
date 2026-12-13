"""Chạy server: uv run python -m bo_nao"""

import os
import sys

import uvicorn

from bo_nao.config import load_env

DEFAULT_PORT = 8000


def main() -> None:
    # Windows: cửa sổ dòng lệnh có thể không dùng UTF-8, ép lại để in được tiếng Việt.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    load_env()
    port_text = (os.getenv("PORT") or "").strip()
    port = int(port_text) if port_text else DEFAULT_PORT
    print(f"Trang thử: http://localhost:{port}   (WebSocket: ws://<địa chỉ máy>:{port}/ws)")
    print("Tắt server: bấm Ctrl+C")
    uvicorn.run("bo_nao.app:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
