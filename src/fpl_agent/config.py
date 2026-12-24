import os
from dataclasses import dataclass
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
# Real, additive override (2026-08-22, automation-lifecycle pass) - lets a genuine OS
# subprocess (e.g. a real `fpl.exe run-scheduled` launched outside this process,
# against an isolated scratch data dir) exercise the exact same code path as
# production without touching the real DB. Defaults to today's exact behavior for
# every existing caller/test - opt-in only, never read unless the env var is set.
DATA_DIR = Path(os.environ.get("FPL_AGENT_DATA_DIR", str(PROJECT_ROOT / "data")))
LOGS_DIR = PROJECT_ROOT / "logs"
CACHE_DIR = DATA_DIR / "cache"
RAW_DIR = DATA_DIR / "raw"
MIGRATIONS_DIR = PROJECT_ROOT / "migrations"
DB_PATH = DATA_DIR / "fpl.db"


def load_dotenv() -> None:
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


def get_odds_api_key() -> str | None:
    return os.environ.get("ODDS_API_KEY")


def get_bsd_key() -> str | None:
    """Free BSD (sports.bzzoiro.com) football token: shot maps, player ratings, heatmaps, referees."""
    return os.environ.get("BSD_API_KEY")


def get_api_football_key() -> str | None:
    """Real free api-football.com key - NOT wired into any live sync
    (2026-09-13: their free plan hard-restricts ALL data, not just odds, to
    seasons 2022-2024 - confirmed live, useless for this project's real
    current-season need - see `ingestion/odds_live_source.py`'s own module
    docstring for the full account of that dead end). Kept here, unused, as
    a real, disclosed possible future data point: those 2022-2024 seasons
    ARE real historical odds this project's own backtesting modules
    (`backtesting/season_backtest.py`, `team_strength_backtest.py`) could
    someday use - not built, since nothing in this project needs it yet."""
    return os.environ.get("API_FOOTBALL_KEY")


def get_telegram_config() -> tuple[str, str] | None:
    """Both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set - a bot token
    alone can't send to anyone. Free (Telegram's Bot API has no cost)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    return (token, chat_id) if token and chat_id else None


def get_discord_webhook_url() -> str | None:
    """Free (Discord webhooks have no cost)."""
    return os.environ.get("DISCORD_WEBHOOK_URL")


def _load_yaml(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"missing config file: {path}")
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass(frozen=True)
class StorageBudget:
    app_data_target_mb: float
    app_data_max_mb: float
    logs_max_mb: float
    cache_target_mb: float
    cache_max_mb: float
    raw_retention_hours: float
    news_retention_days: float


def load_freshness() -> dict:
    return _load_yaml("freshness.yaml")


@dataclass(frozen=True)
class PowerConfig:
    enabled: bool = True
    window_lead_hours: float = 24.0
    post_deadline_grace_hours: float = 3.0
    legacy_dashboard_html: bool = False
    pre_kickoff_minutes: float = 60.0
    post_match_hours: float = 3.0
    matchday_bridge_hours: float = 36.0
    idle_exit_minutes: float = 30.0
    skip_daily_when_fullscreen: bool = True
    force_after_hours: float = 36.0
    daily_run: bool = True


def load_power_config() -> PowerConfig:
    """Missing file or key falls back to the defaults above - a deleted
    config must never change behaviour silently to something stricter."""
    try:
        raw = _load_yaml("power.yaml") or {}
    except FileNotFoundError:
        raw = {}
    defaults = PowerConfig()
    return PowerConfig(**{k: type(getattr(defaults, k))(raw.get(k, getattr(defaults, k))) for k in defaults.__dataclass_fields__})


def load_storage_budget() -> StorageBudget:
    raw = _load_yaml("storage.yaml")
    return StorageBudget(
        app_data_target_mb=raw["app_data"]["target_mb"],
        app_data_max_mb=raw["app_data"]["max_mb"],
        logs_max_mb=raw["logs"]["max_mb"],
        cache_target_mb=raw["cache"]["target_mb"],
        cache_max_mb=raw["cache"]["max_mb"],
        raw_retention_hours=raw["raw_retention_hours"],
        news_retention_days=raw["news_retention_days"],
    )


def load_sources() -> dict:
    return _load_yaml("sources.yaml")
