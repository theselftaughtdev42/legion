"""Where Legion keeps things on the host."""

import os
from pathlib import Path

TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"


class LegionError(Exception):
    """A problem worth showing to the user without a traceback."""


def home() -> Path:
    path = Path(os.environ.get("LEGION_HOME") or Path.home() / ".legion")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def token_path() -> Path:
    return home() / "claude-token"


def save_token(token: str) -> None:
    fd = os.open(token_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(token.strip())


def load_token() -> str:
    token = os.environ.get(TOKEN_VAR, "").strip()
    if not token and token_path().exists():
        token = token_path().read_text().strip()
    if not token:
        raise LegionError("No Claude token. Run `claude setup-token`, then `legion auth`.")
    return token
