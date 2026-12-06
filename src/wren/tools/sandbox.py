"""The sandbox: running a shell command where it can't do much harm.

The permission prompt was the only thing standing between the model and your
machine (D29). That works only if every prompt is read, and prompts that
come every few seconds stop being read. A sandbox protects you whether you
read or not. It is a rule the operating system enforces, so neither a model
that has misunderstood nor text planted in a file can talk its way past it.
That's why a command in the sandbox runs without a question (D117).

What a sandboxed command can do:

  * read files anywhere, except the folders where credentials live
  * write only inside the working directory and the temporary folders,
    and not to the files there that make something run by itself later
    (PROTECTED: git hooks, direnv, editor tasks, other agents' settings),
    in any folder of the project: a git worktree inside it, or a
    subproject, has its own
  * run programs, which inherit the same limits
  * nothing on the network

How: macOS has a sandbox built into its kernel, called Seatbelt. A profile
written in SBPL (a small Lisp) lists what's allowed, and `sandbox-exec`
applies it to a program and everything that program starts. Apple marks
`sandbox-exec` as deprecated but ships it and uses it widely; Codex CLI and
Claude Code both run commands this way on macOS.

The profile starts from "deny everything" and allows what ordinary
command-line programs need. Starting from "allow everything" and denying the
dangerous parts is shorter, but leaves holes: a command could ask macOS to
open an app, and the app would run outside the sandbox. The list of system
services below follows the profiles Codex (Apache-2.0) and Anthropic's
sandbox-runtime (Apache-2.0) use, trimmed to what a terminal command needs.

Paths are never pasted into the profile's text. They're passed separately
as parameters (`-D NAME=path`, read with `(param "NAME")`), so a folder
whose name contains a quote can't change what the profile says. One rule
needs a regular expression (protected names at any depth), and there the
project's path is a parameter too, escaped, and joined to the pattern by
the profile itself with `string-append`.

On other systems there's no sandbox (yet): `available()` is False, commands
run as before, and Wren asks before every one, auto mode or not.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

PROTECTED = (".git", ".envrc", ".vscode", ".idea", ".claude", ".codex")

_PROTECTED_BELOW = (
    # D157: `(/|$)` stops `.git` matching `.github` or `.gitignore`.
    "/(.*/)?(" + "|".join(re.escape(name) for name in PROTECTED) + ")(/|$)"
)

CREDENTIALS = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".netrc",
    ".config/gh",
    ".docker",
    ".kube",
    ".pypirc",
    ".npmrc",
    "Library/Keychains",
    ".wren/auth",
)


def available() -> bool:
    return sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)


def command(line: str, root: Path) -> list[str]:
    params = _params(root)
    flags = [f"-D{name}={value}" for name, value in params.items()]
    return [SANDBOX_EXEC, "-p", _profile(params), *flags, "/bin/sh", "-c", line]


def temp_dirs() -> list[str]:
    return [tempfile.gettempdir(), "/tmp"]  # noqa: S108 - tools write there, so commands may


def _params(root: Path) -> dict[str, str]:
    # D157: Seatbelt matches real paths: /tmp is really /private/tmp.
    real = os.path.realpath
    home = Path.home()
    params = {"ROOT": real(root)}
    params["ROOT_ESCAPED"] = re.escape(real(root))
    params.update({f"TEMP_{i}": real(path) for i, path in enumerate(temp_dirs())})
    params.update(
        {f"SECRET_{i}": real(home / name) for i, name in enumerate(CREDENTIALS)}
    )
    return params


def _profile(params: dict[str, str]) -> str:
    def paths(prefix: str) -> str:
        return " ".join(
            f'(subpath (param "{name}"))' for name in params if name.startswith(prefix)
        )

    return f"""\
(version 1)
(deny default)

; Running programs. Everything a command starts inherits these rules.
(allow process-exec)
(allow process-fork)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))

; Reading: anywhere, except where credentials live.
(allow file-read*)
(deny file-read* {paths("SECRET_")})

; Writing: the project and the temporary folders...
(allow file-write* (subpath (param "ROOT")) {paths("TEMP_")})
; ...but not what would run by itself later, in any folder of the project.
; `subpath` matches only the start of a path, so this is a regular
; expression: the project's path, then the protected names below it. It
; comes after the line above on purpose: when two rules match, the later
; one wins.
(deny file-write* (regex (string-append "^" (param "ROOT_ESCAPED") #"{_PROTECTED_BELOW}")))

; The devices commands write to and check.
(allow file-write* file-ioctl
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")
  (literal "/dev/stdout") (literal "/dev/stderr") (regex #"^/dev/fd/"))

; What ordinary programs ask the system: CPU count, memory size, settings,
; who the user is, shared memory for Python's multiprocessing.
(allow sysctl-read)
(allow user-preference-read)
(allow ipc-posix-sem)
(allow ipc-posix-shm)
(allow mach-lookup
  (global-name "com.apple.system.opendirectoryd.libinfo")
  (global-name "com.apple.system.opendirectoryd.membership")
  (global-name "com.apple.system.logger")
  (global-name "com.apple.logd")
  (global-name "com.apple.bsd.dirhelper")
  (global-name "com.apple.system.notification_center")
  (global-name "com.apple.PowerManagement.control"))

; The network: nothing above allows it, so "deny default" covers it.
"""
