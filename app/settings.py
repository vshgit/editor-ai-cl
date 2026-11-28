"""All configuration comes from the environment (.env via docker compose) — read only here."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # site
    public_host: str = "localhost"

    # storage
    data_dir: Path = Path("/data")

    # database: DATABASE_URL wins; otherwise built from the POSTGRES_* parts
    database_url: str = ""
    postgres_user: str = "montage"
    postgres_password: str = ""
    postgres_db: str = "montage"
    postgres_host: str = "db"

    # processing
    workers: int = 2
    worker_threads: int = 2           # ffmpeg threads per worker (2 workers x 2 cores on F2)
    job_max_attempts: int = 3
    job_retry_delay_sec: int = 30
    job_stale_after_sec: int = 90      # heartbeat older than this -> job is taken over
    stub_stage_delay_sec: float = 0.0

    # uploads and results
    upload_max_bytes: int = 3 * 1024 ** 3
    upload_max_seconds: int = 900
    unfinished_upload_ttl_hours: int = 24
    result_ttl_days: int = 7

    # speech recognition (TASK-01: v3_rnnt verbatim for cutting, e2e for subtitles)
    gigaam_models_dir: Path = Path("/data/models/gigaam")
    asr_model: str = "v3_rnnt"
    asr_subs_model: str = "v3_e2e_rnnt"
    asr_threads: int = 2

    # LLM judge (Gemini); empty key -> rules only
    gemini_api_key: str = ""
    llm_model: str = "gemini-3.8-flash"
    llm_api_base: str = "https://generativelanguage.googleapis.com/v1beta"
    llm_timeout_sec: float = 60.0
    llm_thinking: str = "low"
    llm_thinking_takes: str = ""                 # takes markup; empty = llm_thinking
    llm_timeout_takes_sec: float = 180.0         # the markup answer grows with the video (~155 tok/s)
    llm_seed: int = 42                         # with temperature 0: as repeatable as the API allows
    llm_max_output_tokens: int = 16384     # TASK-04 markup of a 15-min video

    # memes
    memes_dir: Path = Path("/data/memes")
    embed_model_dir: Path = Path("/data/models/embed")
    embed_model: str = "USER-bge-m3"          # folder in embed_model_dir; chosen in TASK-03
    meme_min_similarity: float = 0.38          # embeddings: candidates for the judge (0.42 until TASK-05)
    meme_min_confidence: float = 0.5           # the judge's confidence from which a meme goes in (TASK-05)
    meme_whole_library_max: int = 50           # up to this many memes: whole text + whole library in one request

    # accounts and balance
    signup_bonus_seconds: int = 3000
    demo_signups_per_hour_per_ip: int = 50
    demo_accounts_max: int = 300
    session_ttl_days: int = 14
    login_max_fails_per_ip: int = 20       # per 15 min
    login_max_fails_per_login: int = 8     # per 15 min

    @property
    def dsn(self) -> str:
        if self.database_url:
            return self.database_url
        return (f"postgresql://{self.postgres_user}:{self.postgres_password}"
                f"@{self.postgres_host}:5432/{self.postgres_db}")

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
