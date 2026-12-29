"""Settings from the repo's .env file (environment variables override it)."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from .paths import ENV_FILE


# environment variables that override .env even when .env doesn't list them
ENV_PREFIXES = ("POWERBI_", "MYSQL_", "CLOUDFLARE_", "CF_ACCESS_", "ADMIN_")
ENV_NAMES = ("DB_BACKEND", "PUBLISH", "PUBLIC_BASE_URL", "BROWSER_PATH")


def read_env(path: Path = ENV_FILE) -> dict[str, str]:
    values = {k: (v or "") for k, v in dotenv_values(path).items()} if path.exists() else {}
    values.update({k: v for k, v in os.environ.items()
                   if k in values or k.startswith(ENV_PREFIXES) or k in ENV_NAMES})
    return {k: v.strip() for k, v in values.items()}


# ---------- secrets never reach a log, the history database or the console ----------
SECRET_KEYS = ("MYSQL_PASSWORD", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCESS_API_TOKEN", "SMTP_PASSWORD", "POWERBI_CLIENT_SECRET",
               "ANTHROPIC_API_KEY", "GEMINI_API_KEY")


def secret_values(env: dict) -> list[str]:
    """The secret settings' values (4 characters or longer: a shorter one would blank ordinary words)."""
    return sorted({(env.get(k) or "").strip() for k in SECRET_KEYS if len((env.get(k) or "").strip()) >= 4},
                  key=len, reverse=True)


def redact(text: str, secrets: list[str]) -> str:
    for s in secrets:
        text = text.replace(s, "***")
    return text


class RedactSecrets(logging.Filter):
    """A logging filter that replaces every secret value in a record's message with ***."""

    def __init__(self, env: dict):
        super().__init__()
        self.secrets = secret_values(env)

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            msg = record.getMessage()
            clean = redact(msg, self.secrets)
            if clean != msg:
                record.msg, record.args = clean, ()
        return True


TRUE_WORDS = ("1", "true", "yes", "on", "y")


def env_flag(env: dict, key: str, default: bool = False) -> bool:
    """A yes/no setting: true/yes/on/1 are true, anything else set is false, unset is the default."""
    v = (env.get(key) or "").strip().lower()
    return default if not v else v in TRUE_WORDS


def report_pilot(env: dict | None = None) -> bool:
    """REPORT_PILOT=true labels the email subject, dashboard and report as a pilot (default false)."""
    return env_flag(read_env() if env is None else env, "REPORT_PILOT")


@dataclass
class PowerBISettings:
    auth_mode: str = "user"
    tenant_id: str = ""
    client_id: str = ""
    workspace_id: str = ""
    workspace_name: str = ""

    def missing(self, *fields: str) -> list[str]:
        """Names of the given settings that are empty, as .env keys."""
        return [f"POWERBI_{f.upper()}" for f in fields if not getattr(self, f)]


def load_powerbi_settings(path: Path = ENV_FILE) -> PowerBISettings:
    env = read_env(path)
    return PowerBISettings(
        auth_mode=env.get("POWERBI_AUTH_MODE") or "user",
        tenant_id=env.get("POWERBI_TENANT_ID", ""),
        client_id=env.get("POWERBI_CLIENT_ID", ""),
        workspace_id=env.get("POWERBI_WORKSPACE_ID", ""),
        workspace_name=env.get("POWERBI_WORKSPACE_NAME", ""),
    )
