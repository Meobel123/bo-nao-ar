"""Đọc cấu hình trong thư mục config/ và biến môi trường từ .env."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from bo_nao.contract import PROJECT_DIR

CONFIG_DIR = PROJECT_DIR / "config"


def data_dir() -> Path:
    """Thư mục data/ (ký ức SQLite, số lượt tra cứu). Không lên git. Test đặt BO_NAO_DATA_DIR sang thư mục tạm."""
    return Path(os.environ.get("BO_NAO_DATA_DIR") or PROJECT_DIR / "data")


def load_env() -> None:
    """Nạp .env vào biến môi trường (không ghi đè biến đã có, không in giá trị)."""
    load_dotenv(PROJECT_DIR / ".env", encoding="utf-8")


def load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} phải là một bảng khóa: giá trị")
    return data


@lru_cache
def settings() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "settings.yaml")


@lru_cache
def persona() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "persona.yaml")


@lru_cache
def location() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "location.yaml")
