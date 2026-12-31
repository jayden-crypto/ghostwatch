"""Application settings, loaded from the environment and the repo-root .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


def _list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://ghostwatch:ghostwatch@localhost:5432/ghostwatch"
    ghostwatch_api_key: str = Field(min_length=1)
    cors_origins: str = "http://localhost:3000"
    allowed_hosts: str = ""  # names the API is reached under, besides localhost and IP addresses

    llm_provider: Literal["fable", "rule_based"] = "rule_based"
    anthropic_api_key: str = ""
    llm_model: str = "claude-fable-5-2"
    llm_timeout_seconds: float = 60

    sweeper_interval_seconds: float = 30

    # Where people outside this machine reach the share pages, e.g. a tunnel's https address. Only used
    # to write complete join links; empty means the links are given as a path.
    share_public_origin: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return _list(self.cors_origins)

    @property
    def allowed_host_list(self) -> list[str]:
        return _list(self.allowed_hosts)

    @property
    def llm_configured(self) -> bool:
        """Whether the configured investigation provider can actually run."""
        return self.llm_provider == "rule_based" or bool(self.anthropic_api_key)

    @property
    def llm_model_in_use(self) -> str | None:
        """The model the configured provider calls; the rule-based provider uses none."""
        return self.llm_model if self.llm_provider == "fable" else None


@lru_cache
def get_settings() -> Settings:
    return Settings()
