"""All runtime settings, read from environment variables (docker-compose passes .env)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Settings whose defaults below are the local development sample's (localhost, sample users and
#: passwords). Outside PV_ENV=development each must be set explicitly (review of 25 Nov).
DEVELOPMENT_DEFAULTS = ("APP_DATABASE_URL", "TARGET_DATABASE_URL", "ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD",
                        "REDIS_URL")


class Settings(BaseSettings):
    # hide_input_in_errors: a settings error is printed at start-up; it must never echo the
    # passwords and URLs it was given (review of 25 Nov: pydantic's default shows every input).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # Where this runs. Only an explicit "development" may fall back on the sample's localhost
    # defaults. Unset (None) is not development (review of 25 Nov: fail safe): like "pilot" and
    # "production", it refuses to start unless every connection setting is given (env or .env).
    PV_ENV: Literal["development", "pilot", "production"] | None = None

    # Platform database (SQLAlchemy URL, managed by Alembic)
    APP_DATABASE_URL: str = "postgresql+psycopg://pixelvyne:pixelvyne@localhost:5432/pixelvyne"

    # How long a migration (alembic upgrade) waits for another migration, or for a table in use,
    # before it gives up and changes nothing.
    MIGRATION_LOCK_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=600)

    # Target sandbox (plain libpq URL for psycopg)
    TARGET_DATABASE_URL: str = "postgresql://sandbox:sandbox@localhost:5433/target"
    # The target database's name, set on its own: run_repair.py's pre-flight and the deployer check
    # each connection against it, so a URL pointing at another database is caught, not trusted.
    TARGET_DATABASE_NAME: str = Field(default="target", min_length=1)

    # Legacy Oracle source
    ORACLE_DSN: str = "localhost:1521/FREEPDB1"
    ORACLE_USER: str = "legacy"
    ORACLE_PASSWORD: str = "legacy"

    # Which engine the worker runs (P0, 10 Dec; orchestration/live_engine.py). Unset: "demo" with
    # PV_ENV=development; anywhere else a run is refused until it is set (no silent default).
    #   demo  the sample on a throwaway target with Oracle's recorded answers (development only)
    #   live  the real pipeline: live Oracle and the prepared target, as scripts/migrate.py
    PV_ENGINE: Literal["demo", "live"] | None = None
    # The live engine's two restricted roles on the prepared target (setup_target_roles.py). No
    # defaults: a live run is refused until both are set. Secret: they hold the roles' passwords.
    TARGET_DEPLOYER_URL: SecretStr | None = None
    TARGET_RUNNER_URL: SecretStr | None = None
    # pv_schema_owner (setup_target_roles.py --schema-owner): only for a run that creates the tables itself.
    TARGET_SCHEMA_OWNER_URL: SecretStr | None = None
    # Who makes the target's tables in a live run (schema/migrator.py, docs/oracle-copy.md). Any other word stops
    # the application; nothing else can turn "migrate" on, and it never falls back to "prepared".
    #   prepared  somebody made them before; the run only checks them, never their data
    #   migrate   the run creates them in an EMPTY target and copies the rows from the throwaway Oracle copy
    PV_TARGET_PREPARATION: Literal["prepared", "migrate"] = "prepared"
    # Live runs execute the Oracle originals during tests, so they are allowed only against a
    # non-production copy of Oracle. The operator confirms ORACLE_DSN is such a copy by setting this.
    PV_ORACLE_NON_PRODUCTION: bool = False
    # Oracle time limits of live runs (oracle_dialect): connecting, and each round-trip of a test.
    ORACLE_CONNECT_TIMEOUT_SECONDS: float = Field(default=10, gt=0)
    ORACLE_CALL_TIMEOUT_SECONDS: float = Field(default=60, gt=0)

    # Celery + cache
    REDIS_URL: str = "redis://localhost:6379/0"

    # LLM
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    # Per request, in seconds. The SDK also sends it to Google as X-Server-Timeout, so it is both
    # our client limit and the server's deadline (llm_service.py). Outside 10-600: refused at start-up.
    GEMINI_TIMEOUT_SECONDS: int = Field(default=120, ge=10, le=600)

    # API
    CORS_ORIGINS: list[str] = ["http://localhost:5173"]
    MAX_UPLOAD_MB: int = 20

    # Logins (app/security/auth.py). Unset: on everywhere except PV_ENV=development, where the
    # local demo runs without them. Turning them off is refused outside development (fail closed).
    AUTH_ENABLED: bool | None = None

    # Logs and alerts (app/observability.py). LOG_FORMAT unset: text in development, JSON elsewhere.
    # ALERT_WEBHOOK_URL: an incoming-webhook URL (Slack, Teams, Google Chat); empty = log only.
    LOG_FORMAT: Literal["json", "text"] | None = None
    ALERT_WEBHOOK_URL: str = ""
    SESSION_HOURS: int = Field(default=12, ge=1, le=168)
    # The session cookie's Secure flag. Unset: on except in development; a hosted demo (development
    # mode behind HTTPS, deploy/) sets it true.
    COOKIE_SECURE: bool | None = None

    @property
    def auth_enabled(self) -> bool:
        return self.AUTH_ENABLED if self.AUTH_ENABLED is not None else self.PV_ENV != "development"

    @model_validator(mode="after")
    def _no_development_defaults_outside_development(self) -> "Settings":
        if self.PV_ENV != "development":
            missing = [name for name in DEVELOPMENT_DEFAULTS if name not in self.model_fields_set]
            if missing:   # names only, never values
                where = f"PV_ENV={self.PV_ENV}" if self.PV_ENV else "PV_ENV is not set"
                raise ValueError(f"{where}: set {', '.join(missing)} explicitly, or set PV_ENV=development on a "
                                 "development machine; the built-in defaults are for the local sample only")
            if self.AUTH_ENABLED is False:
                raise ValueError("AUTH_ENABLED=false is allowed only with PV_ENV=development: logins stay on")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
