"""
Runtime configuration, read from environment variables (optionally via a
`.env` file). Secrets such as API keys live ONLY in the environment, never
in the database or the code.

Settings the user can change by text message (delivery time, time zone,
message greeting) are stored in the database instead; the values here are
just the defaults used when a new instance is initialised.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# E.164 phone format, e.g. +12065551234
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    # --- Instance ---
    data_dir: Path = Path("instance")
    owner_phone: str = ""                 # the ONLY number allowed to talk to the agent
    default_timezone: str = "America/Los_Angeles"
    default_send_time: str = "07:30"      # HH:MM, 24h, in the instance time zone

    # --- Delivery channel ---
    channel: str = "console"              # "console" (local testing) or "twilio"
    twilio_account_sid: str = ""
    twilio_auth_token: str = field(default="", repr=False)
    twilio_from_number: str = ""
    twilio_messaging_service_sid: str = ""   # optional; if set, sends go through the service
    public_url: str = ""                  # public webhook URL, used to verify Twilio signatures

    # --- Language model (optional; simple commands work without it) ---
    anthropic_api_key_present: bool = False
    llm_model: str = "claude-haiku-5-5"
    llm_effort: str = "medium"

    # --- Safety limits ---
    rate_limit_per_hour: int = 30         # max inbound texts processed per hour
    max_inbound_chars: int = 1000         # longer texts are truncated

    # --- Master-codebase feedback (opt-in) ---
    share_feedback: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pa.db"

    @property
    def plugins_dir(self) -> Path:
        return self.data_dir / "plugins"

    @property
    def llm_enabled(self) -> bool:
        return self.anthropic_api_key_present

    def validate(self) -> None:
        """Fail fast on settings that would make the app unsafe or broken."""
        if self.owner_phone and not PHONE_RE.match(self.owner_phone):
            raise ConfigError("PA_OWNER_PHONE must be in E.164 format, e.g. +12065551234")
        if not TIME_RE.match(self.default_send_time):
            raise ConfigError("PA_SEND_TIME must be HH:MM (24-hour)")
        if self.channel not in ("console", "twilio"):
            raise ConfigError("PA_CHANNEL must be 'console' or 'twilio'")
        if self.channel == "twilio":
            missing = [
                name
                for name, value in (
                    ("PA_OWNER_PHONE", self.owner_phone),
                    ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                    ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                    ("TWILIO_FROM_NUMBER", self.twilio_from_number),
                    ("PA_PUBLIC_URL", self.public_url),
                )
                if not value
            ]
            if missing:
                raise ConfigError("Twilio channel needs: " + ", ".join(missing))
        if self.twilio_messaging_service_sid and not self.twilio_messaging_service_sid.startswith("MG"):
            raise ConfigError("TWILIO_MESSAGING_SERVICE_SID should start with 'MG'")
        if self.llm_effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ConfigError("PA_LLM_EFFORT must be low, medium, high, xhigh or max")


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def load_settings(env_file: str | os.PathLike | None = ".env") -> Settings:
    """Build Settings from the environment (and a .env file, if present)."""
    if env_file and Path(env_file).exists():
        load_dotenv(env_file, override=False)
    env = os.environ
    settings = Settings(
        data_dir=Path(env.get("PA_DATA_DIR", "instance")),
        owner_phone=env.get("PA_OWNER_PHONE", "").strip(),
        default_timezone=env.get("PA_TIMEZONE", "America/Los_Angeles"),
        default_send_time=env.get("PA_SEND_TIME", "07:30"),
        channel=env.get("PA_CHANNEL", "console").strip().lower(),
        twilio_account_sid=env.get("TWILIO_ACCOUNT_SID", ""),
        twilio_auth_token=env.get("TWILIO_AUTH_TOKEN", ""),
        twilio_from_number=env.get("TWILIO_FROM_NUMBER", ""),
        twilio_messaging_service_sid=env.get("TWILIO_MESSAGING_SERVICE_SID", "").strip(),
        public_url=env.get("PA_PUBLIC_URL", "").rstrip("/"),
        anthropic_api_key_present=bool(
            env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN")
        ),
        llm_model=env.get("PA_LLM_MODEL", "claude-haiku-5-5"),
        llm_effort=env.get("PA_LLM_EFFORT", "medium"),
        rate_limit_per_hour=int(env.get("PA_RATE_LIMIT_PER_HOUR", "30")),
        max_inbound_chars=int(env.get("PA_MAX_INBOUND_CHARS", "1000")),
        share_feedback=_bool(env.get("PA_SHARE_FEEDBACK")),
    )
    settings.validate()
    return settings
