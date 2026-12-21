"""Environment-backed application settings."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "sqlite:///./data/teachflow.db"
    )
    data_dir: Path = Path(os.getenv("TEACHFLOW_DATA_DIR", "./data"))
    max_upload_bytes: int = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    llm_api_key: str | None = field(default=os.getenv("LLM_API_KEY"), repr=False)
    llm_base_url: str = os.getenv(
        "LLM_BASE_URL", "https://api.groq.com/openai/v1"
    ).rstrip("/")
    llm_model: str = os.getenv("LLM_MODEL", "openai/gpt-oss-20b")
    llm_api_style: str = os.getenv(
        "LLM_API_STYLE", "chat_completions"
    ).strip().lower()
    roadmap_batch_bytes: int = max(1024, int(os.getenv("ROADMAP_BATCH_BYTES", "10000")))
    llm_timeout_seconds: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
    llm_provider: str = field(default=os.getenv("LLM_PROVIDER", "").strip().lower())
    llm_reasoning_effort: str | None = field(
        default=(os.getenv("LLM_REASONING_EFFORT", "").strip().lower() or None)
    )
    llm_max_retries: int = field(default=max(0, int(os.getenv("LLM_MAX_RETRIES", "2"))))


settings = Settings()
