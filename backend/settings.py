from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    llm_provider: str = "openrouter"
    openrouter_api_key: str = ""
    chat_model: str = "openai/gpt-4o-mini"
    embedding_model: str = "openai/text-embedding-3-small"
    rag_backend: str = "local"
    local_index_path: str = "./local_index.json"
    chroma_path: str = "./chroma_db"
    auth_db_path: str = "./auth.db"
    fact_sheets_dir: str = "./fact_sheets"
    max_upload_mb: int = Field(default=10, ge=1, le=50)

    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", extra="ignore", case_sensitive=False
    )

    @property
    def resolved_local_index_path(self) -> Path:
        path = Path(self.local_index_path)
        return path if path.is_absolute() else ROOT_DIR / path

    @property
    def resolved_chroma_path(self) -> Path:
        path = Path(self.chroma_path)
        return path if path.is_absolute() else ROOT_DIR / path

    @property
    def resolved_auth_db_path(self) -> Path:
        path = Path(self.auth_db_path)
        return path if path.is_absolute() else ROOT_DIR / path

    @property
    def resolved_fact_sheets_dir(self) -> Path:
        path = Path(self.fact_sheets_dir)
        return path if path.is_absolute() else ROOT_DIR / path


@lru_cache
def get_settings() -> Settings:
    return Settings()
