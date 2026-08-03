"""Load and validate AlphaFlow settings from .env (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"


class ConfigError(Exception):
    """Raised when a required .env item is missing or invalid."""

    def __init__(self, message: str, *, env_key: str | None = None) -> None:
        self.env_key = env_key
        super().__init__(message)


class Settings(BaseSettings):
    """All runtime configuration. Values come only from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Model (OpenAI-compatible)
    llm_base_url: str = Field(default="http://127.0.0.1:8000/v1", alias="ALPHAFLOW_LLM_BASE_URL")
    llm_api_key: str = Field(default="EMPTY", alias="ALPHAFLOW_LLM_API_KEY")
    llm_model: str = Field(default="Qwen/Qwen3-27B", alias="ALPHAFLOW_LLM_MODEL")
    llm_model_options: str = Field(
        default="deepseek-v4-pro,Qwen/Qwen3-27B,Qwen/Qwen3-8B,Qwen/Qwen2.5-72B-Instruct",
        alias="ALPHAFLOW_LLM_MODEL_OPTIONS",
    )
    llm_knowledge_cutoff: str = Field(default="2025-06-30", alias="LLM_KNOWLEDGE_CUTOFF")
    replay_llm_timeout_s: int = Field(default=120, alias="ALPHAFLOW_REPLAY_LLM_TIMEOUT_S")
    embed_model: str = Field(default="bge-m3", alias="ALPHAFLOW_EMBED_MODEL")
    embed_base_url: str = Field(default="", alias="ALPHAFLOW_EMBED_BASE_URL")
    embed_api_key: str = Field(default="", alias="ALPHAFLOW_EMBED_API_KEY")
    max_iterations: int = Field(default=30, alias="ALPHAFLOW_MAX_ITERATIONS")

    # Services
    host: str = Field(default="127.0.0.1", alias="ALPHAFLOW_HOST")
    port: int = Field(default=9100, alias="ALPHAFLOW_PORT")
    web_port: int = Field(default=9101, alias="ALPHAFLOW_WEB_PORT")
    start_timeout_s: int = Field(default=45, alias="ALPHAFLOW_START_TIMEOUT_S")

    # External storage (required for start)
    database_url: str = Field(default="", alias="ALPHAFLOW_DATABASE_URL")
    milvus_uri: str = Field(default="", alias="ALPHAFLOW_MILVUS_URI")
    milvus_token: str = Field(default="", alias="ALPHAFLOW_MILVUS_TOKEN")
    milvus_collection: str = Field(default="alphaflow_knowledge", alias="ALPHAFLOW_MILVUS_COLLECTION")
    milvus_dim: int = Field(default=1024, alias="ALPHAFLOW_MILVUS_DIM")
    neo4j_uri: str = Field(default="", alias="ALPHAFLOW_NEO4J_URI")
    neo4j_user: str = Field(default="neo4j", alias="ALPHAFLOW_NEO4J_USER")
    neo4j_password: str = Field(default="", alias="ALPHAFLOW_NEO4J_PASSWORD")

    # Memory
    memory_episodic: bool = Field(default=True, alias="ALPHAFLOW_MEMORY_EPISODIC")
    memory_cards: bool = Field(default=True, alias="ALPHAFLOW_MEMORY_CARDS")
    card_expire_days: int = Field(default=5, alias="ALPHAFLOW_CARD_EXPIRE_DAYS")
    knowledge_auto_ingest: bool = Field(default=True, alias="ALPHAFLOW_KNOWLEDGE_AUTO_INGEST")

    # Scheduler
    scheduler_enabled: bool = Field(default=True, alias="ALPHAFLOW_SCHEDULER_ENABLED")
    timezone: str = Field(default="Asia/Shanghai", alias="ALPHAFLOW_TIMEZONE")

    # Freshness thresholds
    freshness_quote_min: int = Field(default=15, alias="ALPHAFLOW_FRESHNESS_QUOTE_MIN")
    freshness_news_min: int = Field(default=120, alias="ALPHAFLOW_FRESHNESS_NEWS_MIN")
    freshness_daily_days: int = Field(default=1, alias="ALPHAFLOW_FRESHNESS_DAILY_DAYS")
    freshness_slow_days: int = Field(default=7, alias="ALPHAFLOW_FRESHNESS_SLOW_DAYS")

    # Data reconcile (full-range integrity at startup)
    # Empty → auto: MIN(trade_date) or ~3 months ago when table empty
    data_start_date: str = Field(default="", alias="ALPHAFLOW_DATA_START_DATE")
    reconcile_max_days: int = Field(default=10, alias="ALPHAFLOW_RECONCILE_MAX_DAYS")
    reconcile_on_startup: bool = Field(default=True, alias="ALPHAFLOW_RECONCILE_ON_STARTUP")

    # Signal replay process isolation
    replay_max_workers: int = Field(default=1, alias="ALPHAFLOW_REPLAY_MAX_WORKERS")
    replay_commit_every: int = Field(default=1, alias="ALPHAFLOW_REPLAY_COMMIT_EVERY")
    sched_yield_on_replay: bool = Field(default=True, alias="ALPHAFLOW_SCHED_YIELD_ON_REPLAY")

    # Risk
    risk_gate_enabled: bool = Field(default=True, alias="ALPHAFLOW_RISK_GATE_ENABLED")
    number_check_enabled: bool = Field(default=True, alias="ALPHAFLOW_NUMBER_CHECK_ENABLED")

    # Demo tools (query_quote / calc_simple_ma / probe_echo) — off by default
    demo_tools: bool = Field(default=False, alias="ALPHAFLOW_DEMO_TOOLS")

    # Dashboard watch indices (prefixed: sh000001,sz399001,…); empty → built-in 6
    watch_indices: str = Field(
        default="sh000001,sz399001,sz399006,sh000300,sh000688,bj899050",
        alias="ALPHAFLOW_WATCH_INDICES",
    )

    # Expert consult (env defaults; UI overrides via trading.auto unless env disabled)
    consult_enabled: bool = Field(default=True, alias="CONSULT_ENABLED")
    consult_top_n: int = Field(default=10, alias="CONSULT_TOP_N")

    # Composite prediction book sizing in bear regime (index < MA20)
    pred_short_regime_long_n: int = Field(default=10, alias="PRED_SHORT_REGIME_LONG_N")
    pred_short_regime_short_n: int = Field(default=20, alias="PRED_SHORT_REGIME_SHORT_N")

    # Factor weight caps (ICIR → base → final pipeline)
    factor_weight_base_cap: float = Field(default=5.0, alias="ALPHAFLOW_FACTOR_WEIGHT_BASE_CAP")
    factor_weight_abs_cap: float = Field(default=10.0, alias="ALPHAFLOW_FACTOR_WEIGHT_ABS_CAP")
    factor_weight_max_share: float = Field(default=0.15, alias="ALPHAFLOW_FACTOR_WEIGHT_MAX_SHARE")

    # stock_daily backfill batch circuit breaker
    backfill_circuit_consec_fails: int = Field(default=30, alias="BACKFILL_CIRCUIT_CONSEC_FAILS")
    backfill_circuit_probe_wait_min: int = Field(default=30, alias="BACKFILL_CIRCUIT_PROBE_WAIT_MIN")

    # Plugin placeholders
    qlib_data_dir: str = Field(default="", alias="QLIB_DATA_DIR")

    # WeChat official account publish
    wechat_appid: str = Field(default="", alias="WECHAT_APPID")
    wechat_appsecret: str = Field(default="", alias="WECHAT_APPSECRET")
    wechat_publish_mode: str = Field(default="auto", alias="WECHAT_PUBLISH_MODE")
    wechat_auto_publish: bool = Field(default=False, alias="WECHAT_AUTO_PUBLISH")
    wechat_browser_headed: bool = Field(default=False, alias="WECHAT_BROWSER_HEADED")

    @field_validator("database_url", "milvus_uri", "neo4j_uri", "neo4j_password", mode="before")
    @classmethod
    def _strip_str(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @model_validator(mode="after")
    def _require_storage(self) -> Settings:
        """Defer required-storage checks to validate_storage_config() for clearer CLI errors."""
        return self

    def validate_storage_config(self) -> None:
        """Fail fast with messages that name the exact .env key."""
        checks: list[tuple[str, str, str]] = [
            (
                "ALPHAFLOW_DATABASE_URL",
                self.database_url,
                "PostgreSQL connection URL (postgresql+asyncpg://user:pass@host:5432/dbname)",
            ),
            (
                "ALPHAFLOW_MILVUS_URI",
                self.milvus_uri,
                "Milvus URI (http://host:19530)",
            ),
            (
                "ALPHAFLOW_NEO4J_URI",
                self.neo4j_uri,
                "Neo4j bolt URI (bolt://host:7687)",
            ),
            (
                "ALPHAFLOW_NEO4J_PASSWORD",
                self.neo4j_password,
                "Neo4j password",
            ),
        ]
        missing = [key for key, value, _ in checks if not value]
        if missing:
            details = []
            for key, value, hint in checks:
                if not value:
                    details.append(f"  - {key} is empty or not set ({hint})")
            raise ConfigError(
                "Missing required external-storage configuration in .env:\n"
                + "\n".join(details)
                + "\nCopy .env.example to .env and fill in the values. "
                "AlphaFlow only connects to your existing services; it does not install them.",
                env_key=missing[0],
            )

    def summary(self) -> dict[str, Any]:
        """Safe config summary for /api/health (no secrets)."""
        return {
            "llm_base_url": self.llm_base_url,
            "llm_model": self.llm_model,
            "embed_model": self.embed_model,
            "max_iterations": self.max_iterations,
            "host": self.host,
            "port": self.port,
            "web_port": self.web_port,
            "database_configured": bool(self.database_url),
            "milvus_uri": self.milvus_uri or None,
            "milvus_collection": self.milvus_collection,
            "neo4j_uri": self.neo4j_uri or None,
            "neo4j_user": self.neo4j_user,
            "timezone": self.timezone,
            "scheduler_enabled": self.scheduler_enabled,
            "risk_gate_enabled": self.risk_gate_enabled,
            "demo_tools": self.demo_tools,
            "data_start_date": self.data_start_date or None,
            "reconcile_max_days": self.reconcile_max_days,
            "reconcile_on_startup": self.reconcile_on_startup,
            "replay_max_workers": self.replay_max_workers,
            "replay_commit_every": self.replay_commit_every,
            "sched_yield_on_replay": self.sched_yield_on_replay,
            "consult_enabled": self.consult_enabled,
            "consult_top_n": self.consult_top_n,
        }

    def llm_model_choices(self) -> list[str]:
        """Distinct model ids for UI dropdown (current default always included)."""
        raw = (self.llm_model_options or "").replace(";", ",")
        items = [x.strip() for x in raw.split(",") if x.strip()]
        default = (self.llm_model or "").strip()
        if default and default not in items:
            items.insert(0, default)
        elif not items and default:
            items = [default]
        return items


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()
