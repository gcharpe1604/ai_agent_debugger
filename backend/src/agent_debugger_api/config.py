from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]

class Settings(BaseSettings):
    database_url: str

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

@lru_cache()
def get_settings() -> Settings:
    return Settings()


class SecretEnv(dict[str, str]):
    """Setting name -> value in plain text. Printing it shows the names only."""

    def __repr__(self) -> str:
        return f"SecretEnv({', '.join(sorted(self))})"

    __str__ = __repr__


class InvestigatorSettings(BaseSettings):
    """Investigator settings, from the environment or the repo-root `.env` (the environment wins).

    Apart from `Settings`, which requires DATABASE_URL: the app must import without it.
    Credentials are SecretStr, so no repr or log line shows them.
    """

    investigator_mode: str = "agent"
    investigator_provider: str = "scripted"
    investigator_model_id: str = ""  # empty: the adapter's default
    investigator_max_concurrent: int = 1
    investigator_daily_user_limit: int = 20
    investigator_daily_global_limit: int = 200
    investigator_max_attempts: int = 200  # mode "single" only

    anthropic_api_key: SecretStr | None = None

    bedrock_model_id: str = ""  # mode "single" only
    aws_region: str = ""
    aws_profile: str = ""
    aws_bearer_token_bedrock: SecretStr | None = None
    aws_access_key_id: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_session_token: SecretStr | None = None

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @field_validator(
        "investigator_max_concurrent",
        "investigator_daily_user_limit",
        "investigator_daily_global_limit",
        "investigator_max_attempts",
        mode="before",
    )
    @classmethod
    def _count(cls, value: Any, info: ValidationInfo) -> int:
        """A value that is not a number is the default, so a typo does not stop the app."""
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = cls.model_fields[info.field_name].default
        return max(number, 1 if info.field_name == "investigator_max_concurrent" else 0)

    def environ(self) -> SecretEnv:
        """The non-empty settings under their environment names, with the secrets in plain text."""
        values = SecretEnv()
        for name in type(self).model_fields:
            value = getattr(self, name)
            text = value.get_secret_value() if isinstance(value, SecretStr) else str(value or "")
            if text.strip():
                values[name.upper()] = text
        return values


def get_investigator_settings() -> InvestigatorSettings:
    """Read on every call, not cached."""
    return InvestigatorSettings()
