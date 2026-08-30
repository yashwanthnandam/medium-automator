"""Config layering, and the settings.yaml discovery that used to depend on the CWD."""

from __future__ import annotations

from pathlib import Path

from publisher import config
from publisher.config import Settings


def test_yaml_layer_is_found_from_any_working_directory(tmp_path: Path, monkeypatch):
    """Resolving only against the CWD silently dropped the whole YAML layer -- and
    every value in it -- whenever the CLI ran from outside the project root."""
    monkeypatch.chdir(tmp_path)
    found = config.settings_yaml_path()
    assert found is not None and found.is_file()


def test_cwd_yaml_wins_over_the_packaged_one(tmp_path: Path, monkeypatch):
    local = tmp_path / "config"
    local.mkdir()
    (local / "settings.yaml").write_text("log_level: DEBUG\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert config.settings_yaml_path() == Path("config/settings.yaml")
    assert Settings.load().log_level == "DEBUG"


def test_cli_override_does_not_discard_other_nested_settings(monkeypatch):
    """Passing a partial nested dict must not replace the whole BrowserSettings block."""
    monkeypatch.setenv("MEDIUM_PUBLISHER_BROWSER__CHANNEL", "chrome")
    monkeypatch.setenv("MEDIUM_PUBLISHER_BROWSER__VIEWPORT_WIDTH", "1920")

    settings = Settings.load(browser={"headless": True})

    assert settings.browser.headless is True
    assert settings.browser.channel == "chrome"
    assert settings.browser.viewport_width == 1920


def test_load_ignores_unset_cli_overrides(monkeypatch):
    monkeypatch.setenv("MEDIUM_PUBLISHER_LOG_LEVEL", "WARNING")
    assert Settings.load(log_level=None).log_level == "WARNING"


def test_storage_state_path_expands_home():
    settings = Settings.load(browser={"storage_state_path": "~/somewhere/state.json"})
    assert "~" not in str(settings.browser.storage_state_path)


def test_pacing_exposes_ranges_for_the_delay_helpers():
    pacing = Settings.load().pacing
    assert pacing.type_delay_ms == (pacing.type_delay_min_ms, pacing.type_delay_max_ms)
    assert pacing.block_pause_s == (pacing.block_pause_min_s, pacing.block_pause_max_s)
    assert pacing.article_pause_s == (pacing.article_pause_min_s, pacing.article_pause_max_s)


def test_every_settings_section_is_reachable():
    """A section added to Settings but left out of settings.yaml still resolves from
    its own defaults rather than blowing up at first use."""
    settings = Settings.load()
    for section in ("browser", "retry", "paths", "timeouts", "pacing", "generation",
                    "importing", "login", "logging"):
        assert getattr(settings, section) is not None
