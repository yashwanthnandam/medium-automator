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

# The YAML layer is found relative to the *current directory* first (so a per-project
# config/ wins when you run the CLI inside your own articles repo), then relative to
# this installation. Resolving only against the CWD -- as this used to -- meant running
# the CLI from anywhere but the project root silently dropped the entire YAML layer and
# fell back to code defaults, with no error to say so.
_CWD_SETTINGS_YAML = Path("config/settings.yaml")
_PACKAGED_SETTINGS_YAML = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"


def settings_yaml_path() -> Path | None:
    """Return the settings.yaml that will actually be loaded, or None if there isn't one."""
    for candidate in (_CWD_SETTINGS_YAML, _PACKAGED_SETTINGS_YAML):
        if candidate.is_file():
            return candidate
    return None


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
    # Waits for something that legitimately may not exist (a subtitle field, a caption
    # box, the autosave indicator). Short by design: the caller has a fallback and
    # shouldn't spend element_ms discovering an absence.
    optional_element_ms: int = 3000
    # Gates a probe: did Medium's autoformat convert the shortcut we just typed?
    probe_ms: int = 1000


class PacingSettings(BaseModel):
    """How fast the editor is driven. Slower is more human-looking and less likely to
    trip bot detection; faster gets a bulk run done sooner."""

    type_delay_min_ms: int = 15
    type_delay_max_ms: int = 45
    block_pause_min_s: float = 0.5
    block_pause_max_s: float = 1.5
    article_pause_min_s: float = 3.0
    article_pause_max_s: float = 8.0

    @property
    def type_delay_ms(self) -> tuple[int, int]:
        return self.type_delay_min_ms, self.type_delay_max_ms

    @property
    def block_pause_s(self) -> tuple[float, float]:
        return self.block_pause_min_s, self.block_pause_max_s

    @property
    def article_pause_s(self) -> tuple[float, float]:
        return self.article_pause_min_s, self.article_pause_max_s


class GenerationSettings(BaseModel):
    """Defaults for `generate`. The CLI's --model flag overrides `model`."""

    model: str = "gpt-4o"
    temperature: float = 0.8


class ImportSettings(BaseModel):
    """Fetching and converting a remote page for `import-url`."""

    http_timeout_s: float = 15.0
    render_timeout_ms: int = 30000
    # Below this much visible text, the page is assumed to be JS-rendered and is
    # re-fetched with a real browser.
    min_static_text_length: int = 200
    max_image_bytes: int = 25_000_000


class LoginSettings(BaseModel):
    """Manual, human-paced sign-in. `max_wait_s` is how long to leave the window open."""

    poll_interval_s: float = 2.0
    max_wait_s: float = 300.0
    avatar_probe_ms: int = 1500


class LoggingSettings(BaseModel):
    max_bytes: int = 5 * 1024 * 1024
    backup_count: int = 5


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
    pacing: PacingSettings = PacingSettings()
    generation: GenerationSettings = GenerationSettings()
    importing: ImportSettings = ImportSettings()
    login: LoginSettings = LoginSettings()
    logging: LoggingSettings = LoggingSettings()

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
        yaml_path = settings_yaml_path()
        if yaml_path is not None:
            sources.append(YamlConfigSettingsSource(settings_cls, yaml_file=yaml_path))
        return tuple(sources)

    @classmethod
    def load(cls, **cli_overrides: Any) -> "Settings":
        """Build the resolved Settings, applying only the explicitly-given CLI overrides.

        ``cli_overrides`` should omit any flag the user didn't pass (e.g. ``None``
        values), so lower-priority sources (env/.env/yaml/defaults) fill them in.
        """
        overrides = {k: v for k, v in cli_overrides.items() if v is not None}
        return cls(**overrides)
