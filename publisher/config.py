"""Layered configuration: CLI overrides > environment variables > .env > config/settings.yaml > defaults."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

_DEFAULT_SETTINGS_YAML = Path("config/settings.yaml")


class BrowserSettings(BaseModel):
    headless: bool = False
    slow_mo_ms: int = 0
    viewport_width: int = 1280
    viewport_height: int = 900
    storage_state_path: Path = Path.home() / ".medium_publisher" / "storage_state.json"
    # "chrome" launches the real, already-installed Google Chrome instead of
    # Playwright's bundled Chromium -- try this if Cloudflare's challenge loops.
    channel: str | None = None

    @field_validator("storage_state_path", mode="before")
    @classmethod
    def _expand_home(cls, value: str | Path) -> Path:
        return Path(value).expanduser()


class RetrySettings(BaseModel):
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.5


class PathSettings(BaseModel):
    articles_dir: Path = Path("articles")
    logs_dir: Path = Path("logs")
    screenshots_dir: Path = Path("screenshots")
    history_db_path: Path = Path("history.sqlite3")


class TimeoutSettings(BaseModel):
    navigation_ms: int = 20000
    element_ms: int = 8000
    upload_ms: int = 30000
    publish_confirm_ms: int = 20000


class Settings(BaseSettings):
    """Application-wide settings, resolved from multiple layered sources.

    Precedence (highest to lowest): values passed directly to ``Settings.load()``
    (i.e. CLI flags) > ``MEDIUM_PUBLISHER_*`` environment variables > ``.env`` file
    > ``config/settings.yaml`` > the field defaults declared above.
    """

    model_config = SettingsConfigDict(
        env_prefix="MEDIUM_PUBLISHER_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    log_level: str = "INFO"
    browser: BrowserSettings = BrowserSettings()
    retry: RetrySettings = RetrySettings()
    paths: PathSettings = PathSettings()
    timeouts: TimeoutSettings = TimeoutSettings()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings, dotenv_settings]
        if _DEFAULT_SETTINGS_YAML.exists():
            sources.append(YamlConfigSettingsSource(settings_cls, yaml_file=_DEFAULT_SETTINGS_YAML))
        return tuple(sources)

    @classmethod
    def load(cls, **cli_overrides: Any) -> "Settings":
        """Build the resolved Settings, applying only the explicitly-given CLI overrides.

        ``cli_overrides`` should omit any flag the user didn't pass (e.g. ``None``
        values), so lower-priority sources (env/.env/yaml/defaults) fill them in.
        """
        overrides = {k: v for k, v in cli_overrides.items() if v is not None}
        return cls(**overrides)
