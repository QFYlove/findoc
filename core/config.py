from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str
    model: str
    llm_mode: str
    llm_record: bool
    runs_dir: Path
    cassettes_dir: Path
    rate_limit: float
    max_file_bytes: int = 50 * 1024 * 1024
    max_html_bytes: int = 5 * 1024 * 1024
    max_documents: int = 3


def get_settings() -> Settings:
    runs_dir = Path(os.getenv("FINDOC_RUNS_DIR", "./runs"))
    if not runs_dir.is_absolute():
        runs_dir = PROJECT_ROOT / runs_dir
    return Settings(
        api_key=os.getenv("DEEPSEEK_API_KEY", ""),
        base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com"),
        model=os.getenv("LLM_MODEL", "deepseek-flash"),
        llm_mode=os.getenv("FINDOC_LLM_MODE", "live"),
        llm_record=os.getenv("FINDOC_LLM_RECORD", "0") == "1",
        runs_dir=runs_dir,
        cassettes_dir=PROJECT_ROOT / "tests" / "cassettes",
        rate_limit=float(os.getenv("FINDOC_RATE_LIMIT", "1")),
    )
