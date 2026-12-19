"""Settings from the repo's .env file (environment variables override it)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from .paths import ENV_FILE


def read_env(path: Path = ENV_FILE) -> dict[str, str]:
    values = {k: (v or "") for k, v in dotenv_values(path).items()} if path.exists() else {}
    values.update({k: v for k, v in os.environ.items() if k in values or k.startswith("POWERBI_")})
    return {k: v.strip() for k, v in values.items()}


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
