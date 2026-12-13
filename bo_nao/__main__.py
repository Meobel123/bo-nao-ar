"""Chạy server: uv run python -m bo_nao"""

import os

import uvicorn
from dotenv import load_dotenv

from bo_nao.contract import PROJECT_DIR

DEFAULT_PORT = 8000


def main() -> None:
    load_dotenv(PROJECT_DIR / ".env", encoding="utf-8")
    port_text = (os.getenv("PORT") or "").strip()
    port = int(port_text) if port_text else DEFAULT_PORT
    print(f"Trang thử: http://localhost:{port}   (WebSocket: ws://<địa chỉ máy>:{port}/ws)")
    print("Tắt server: bấm Ctrl+C")
    uvicorn.run("bo_nao.app:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
