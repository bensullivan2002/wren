"""Where Wren keeps a ChatGPT sign-in, and how it keeps it safe.

The sign-in is one macOS Keychain item, or an owner-only chatgpt.json on
other platforms. ~/.wren/auth/ holds the host ID and the cross-process locks.
Refresh re-reads and replaces the entire record under chatgpt.lock so only
one process spends a rotating refresh token. The record's repr omits tokens.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import uuid
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sys import platform
from threading import local

from wren.auth.keychain import SERVICE, Keychain, KeychainError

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
        self._uses_keychain = platform == "darwin"
        self._transaction = local()

    @property
    def location(self) -> str:
        if self._uses_keychain:
            return f'macOS Keychain ("{SERVICE}", account {self.root.resolve()})'
        return str(self.path)

    def load(self) -> Credentials | None:
        if not self._uses_keychain:
            return self._load_file()
        try:
            with self._keychain_transaction() as keychain:
                record = keychain.read()
                if record is None:
                    legacy = self._load_file()
                    if legacy is None:
                        return None
                    keychain.write(json.dumps(legacy.to_dict()).encode())
                    credentials = legacy
                else:
                    credentials = self._decode(record, self.location)
                self.path.unlink(missing_ok=True)
                return credentials
        except (KeychainError, OSError) as e:
            raise CredentialsError(str(e)) from None

    def _load_file(self) -> Credentials | None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeError:
            raise CredentialsError(f"{self.path} isn't valid JSON") from None
        except OSError as e:
            raise CredentialsError(f"couldn't read {self.path}: {e}") from None
        return self._decode(text, str(self.path))

    @staticmethod
    def _decode(text: str | bytes, location: str) -> Credentials:
        try:
            data = json.loads(text)
        except ValueError:
            raise CredentialsError(f"{location} isn't valid JSON") from None
        if not isinstance(data, dict):
            raise CredentialsError(f"{location} isn't a sign-in record")
        return Credentials.from_dict(data)

    def save(self, credentials: Credentials) -> None:
        try:
            if self._uses_keychain:
                with self._keychain_transaction() as keychain:
                    keychain.write(json.dumps(credentials.to_dict()).encode())
                    self.path.unlink(missing_ok=True)
            else:
                self._write_private(self.path, credentials.to_dict())
        except (KeychainError, OSError) as e:
            raise CredentialsError(str(e)) from None

    @contextmanager
    def _keychain_transaction(self) -> Generator[Keychain, None, None]:
        transaction = (
            nullcontext()
            if getattr(self._transaction, "active", False)
            else self.locked()
        )
        with transaction:
            yield Keychain(str(self.root.resolve()))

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
            self._transaction.active = True
            try:
                yield
            finally:
                self._transaction.active = False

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
