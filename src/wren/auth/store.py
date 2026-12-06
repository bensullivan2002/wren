"""Where Wren keeps a ChatGPT sign-in, and how it keeps it safe.

    ~/.wren/auth/          only you can open it (0700)
        host.json          this computer's host ID: an identifier, not a secret
        chatgpt.json       the signed-in account and its tokens (0600)
        chatgpt.lock       held while a token is refreshed
        host.lock          held while the host ID is first made

Three things in this file matter more than they look:

  * Tokens are as good as a password while they last, so the record is
    written owner-only, and atomically: to a new file, then renamed into
    place. A crash half-way never leaves a damaged record, and there's
    never a moment when the file exists with looser permissions.

  * The refresh token ROTATES: each refresh returns a new one and the old
    one stops working. If two Wrens (two terminals) refreshed at once, one
    would spend the token the other was about to use, and that one would be
    signed out. So a refresh happens only while holding `chatgpt.lock`
    (see `locked`), and re-reads the record once it has it.

  * The record's `repr` leaves the tokens out, so an error message, a
    traceback or a debugging print can't show them.

Outside the repository by design: none of this can be committed by
accident. Wren's sandbox also stops commands reading this folder
(tools/sandbox.py), since whatever a command prints goes to the model.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLAN_SCOPE = "chatgpt.tokens.use.direct"


class CredentialsError(Exception):
    pass


@dataclass
class Credentials:
    issuer: str
    subject: str
    client_id: str
    ext_agent_host_id: str
    email: str = ""
    id_token: str | None = field(default=None, repr=False)
    access_token: str | None = field(default=None, repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    token_type: str = "Bearer"  # noqa: S105 - the name of a kind of token, not a secret
    expires_in: int = 0
    scopes: list[str] = field(default_factory=list)
    saved_at: str = ""
    earliest_refresh_at: int | float | str | None = None

    @property
    def signed_in(self) -> bool:
        return bool(self.access_token or self.refresh_token)

    @property
    def plan_usage_allowed(self) -> bool:
        return PLAN_SCOPE in self.scopes

    def expires_at(self) -> datetime | None:
        if not self.saved_at:
            return None
        return datetime.fromisoformat(self.saved_at) + timedelta(
            seconds=self.expires_in
        )

    def refresh_not_before(self) -> datetime | None:
        if isinstance(self.earliest_refresh_at, (int, float)):
            return datetime.fromtimestamp(self.earliest_refresh_at, timezone.utc)
        return None

    def signed_out(self) -> Credentials:
        return Credentials(
            issuer=self.issuer,
            subject=self.subject,
            client_id=self.client_id,
            ext_agent_host_id=self.ext_agent_host_id,
            email=self.email,
        )

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Credentials:
        known = {f.name for f in fields(cls)}
        try:
            return cls(**{k: v for k, v in data.items() if k in known})
        except TypeError as e:
            raise CredentialsError(f"the saved sign-in is incomplete: {e}") from None


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class CredentialStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else Path.home() / ".wren" / "auth"
        self.path = self.root / "chatgpt.json"
        self._host_path = self.root / "host.json"
        self._lock_path = self.root / "chatgpt.lock"

    def load(self) -> Credentials | None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as e:
            raise CredentialsError(f"couldn't read {self.path}: {e}") from None
        try:
            data = json.loads(text)
        except ValueError:
            raise CredentialsError(f"{self.path} isn't valid JSON") from None
        if not isinstance(data, dict):
            raise CredentialsError(f"{self.path} isn't a sign-in record")
        return Credentials.from_dict(data)

    def save(self, credentials: Credentials) -> None:
        self._write_private(self.path, credentials.to_dict())

    def host_id(self) -> str:
        with self._locked(self.root / "host.lock"):
            try:
                saved = json.loads(self._host_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(
                    saved.get("ext_agent_host_id"), str
                ):
                    return saved["ext_agent_host_id"]
            except (OSError, ValueError):
                pass
            host_id = f"urn:uuid:{uuid.uuid4()}"
            self._write_private(self._host_path, {"ext_agent_host_id": host_id})
            return host_id

    @contextmanager
    def locked(self) -> Generator[None, None, None]:
        with self._locked(self._lock_path):
            yield

    @contextmanager
    # D153: not re-entrant: taking it again while holding it waits for ever.
    def _locked(self, path: Path) -> Generator[None, None, None]:
        self._make_root()
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _make_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _write_private(self, path: Path, data: dict) -> None:
        self._make_root()
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
