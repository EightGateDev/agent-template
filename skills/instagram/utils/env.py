from pathlib import Path
from dotenv import dotenv_values, set_key

# HOME is set to AGENT_DIR by start.sh (HOME isolation per agent).
# All reads/writes go to {AGENT_DIR}/.env — never to a project-relative path.
ENV_PATH = Path.home() / ".env"
TELEGRAM_ENV_PATH = Path.home() / ".claude" / "channels" / "telegram" / ".env"


def get(key: str) -> str | None:
    return dotenv_values(ENV_PATH).get(key)


def put(key: str, value: str) -> None:
    set_key(str(ENV_PATH), key, value)


def require(key: str) -> str:
    val = get(key)
    if not val:
        raise ValueError(f"{key} not set in .env")
    return val


def get_telegram(key: str) -> str | None:
    return dotenv_values(TELEGRAM_ENV_PATH).get(key)
