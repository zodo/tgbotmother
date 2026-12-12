"""Where botmother keeps its credentials and its own Telegram session."""

import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("BOTMOTHER_HOME", Path.home() / ".config" / "botmother"))
ENV_FILE = CONFIG_DIR / ".env"
SESSION_PATH = CONFIG_DIR / "botmother.session"


class ConfigError(RuntimeError):
    pass


def _read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip("'\"")
    return values


def api_credentials() -> tuple[int, str]:
    """api_id/api_hash from the environment, else from ~/.config/botmother/.env."""
    file_values = _read_env_file()
    api_id = os.environ.get("TELEGRAM_API_ID") or file_values.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH") or file_values.get("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise ConfigError(
            f"Missing TELEGRAM_API_ID / TELEGRAM_API_HASH. Put them in {ENV_FILE} "
            "(get them at https://my.telegram.org)."
        )
    return int(api_id), api_hash
