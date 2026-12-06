#!/usr/bin/env python3
"""Find, count and ratchet source-code comments in any language.

Dependency-free; needs only Python 3.8+ (and git, for repository file lists and
--base-ref). A heuristic lexer: it understands each language's comment and
string syntax well enough to avoid most false positives (a "#" inside a string,
"//" inside a URL literal), but it is not a parser. Verify each comment in
context before acting on it.

Commands:
  scan      [PATHS]  List comments (text, or --json for full detail).
  estimate  [PATHS]  Count the source lines that deleting comments would remove.
  baseline  [PATHS]  --baseline FILE (--init | --update)  Record the remaining comments.
  check     [PATHS]  --baseline FILE [--base-ref REF]  Fail on any comment not in the baseline.

PATHS default to the scope stored in the baseline, or to the current directory.
Run `comments.py <command> --help` for options.
"""

import argparse
import bisect
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter

# ---------------------------------------------------------------------------
# Matchers. Each returns (kind, end, comment_kind) or None, where kind is
# "comment" or "skip" (a string or other literal the lexer must step over).
# ---------------------------------------------------------------------------

IDENT = re.compile(r"[A-Za-z0-9_$]")


def _line_end(text, i):
    end = text.find("\n", i)
    return len(text) if end == -1 else end


def _at_line_start(text, i):
    j = i - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    return j < 0 or text[j] == "\n"


def line_comment(token, *, need_space=False, line_start=False, not_after="", not_before=""):
    def match(lx, i):
        t = lx.text
        if not t.startswith(token, i):
            return None
        if line_start and not _at_line_start(t, i):
            return None
        prev = t[i - 1] if i > 0 else "\n"
        if need_space and not (prev.isspace() or prev in ";(|&"):
            return None
        if prev in not_after and i > 0:
            return None
        nxt = t[i + len(token)] if i + len(token) < len(t) else ""
        if nxt and nxt in not_before:
            return None
        return ("comment", _line_end(t, i), "line")

    return token[0], match


def block_comment(open_, close, *, nests=False, line_start=False, kind="block"):
    def match(lx, i):
        t = lx.text
        if not t.startswith(open_, i):
            return None
        if line_start and not _at_line_start(t, i):
            return None
        depth, j = 1, i + len(open_)
        while depth:
            c = t.find(close, j)
            if nests:
                o = t.find(open_, j)
                if o != -1 and (c == -1 or o < c):
                    depth, j = depth + 1, o + len(open_)
                    continue
            if c == -1:
                return ("comment", len(t), kind)
            depth, j = depth - 1, c + len(close)
        if close.endswith("\n"):
            j -= 1
        return ("comment", j, kind)

    return open_[0], match


def literal(pattern, first, flags=0, *, not_after_ident=False):
    rx = re.compile(pattern, flags)

    def match(lx, i):
        if not_after_ident and i > 0 and IDENT.match(lx.text[i - 1]):
            return None
        m = rx.match(lx.text, i)
        if not m:
            return None
        return ("skip", m.end(), None)

    return [(c, match) for c in first]


def quoted(q, *, multiline=False, escape="\\", doubled=False):
    """A string closed by q, ended at the newline if it cannot span lines."""

    def match(lx, i):
        t = lx.text
        if not t.startswith(q, i):
            return None
        j, n = i + len(q), len(t)
        while j < n:
            if escape and t[j] == escape:
                j += 2
                continue
            if t.startswith(q, j):
                if doubled and t.startswith(q, j + len(q)):
                    j += 2 * len(q)
                    continue
                return ("skip", j + len(q), None)
            if t[j] == "\n" and not multiline:
                return ("skip", j, None)
            j += 1
        return ("skip", n, None)

    return q[0], match


def interpolated(q, openers=("${",), *, multiline=True):
    """A string whose interpolations hold code, which may itself contain strings and comments."""

    def match(lx, i):
        t = lx.text
        if not t.startswith(q, i):
            return None
        j, n = i + len(q), len(t)
        while j < n:
            ch = t[j]
            if ch == "\\":
                j += 2
                continue
            if t.startswith(q, j):
                return ("skip", j + len(q), None)
            opener = next((o for o in openers if t.startswith(o, j)), None)
            if opener:
                j = lx.lex(j + len(opener), stop_at_brace=True)
                continue
            if ch == "\n" and not multiline:
                return ("skip", j, None)
            j += 1
        return ("skip", n, None)

    return q[0], match


REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^") | {""}
REGEX_KEYWORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "yield", "await", "instanceof"}
JS_REGEX = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[A-Za-z]*")


def js_regex():
    def match(lx, i):
        t = lx.text
        j = i - 1
        while j >= 0 and t[j] in " \t\r\n":
            j -= 1
        prev = t[j] if j >= 0 else ""
        if prev not in REGEX_PRECEDERS:
            k = j
            while k >= 0 and IDENT.match(t[k]):
                k -= 1
            if t[k + 1 : j + 1] not in REGEX_KEYWORDS:
                return None
        m = JS_REGEX.match(t, i)
        return ("skip", m.end(), None) if m else None

    return "/", match


def heredoc(pattern, *, indent_ok=True):
    """Bodies start on the next line; the lexer skips them when it reaches the newline."""
    rx = re.compile(pattern)

    def match(lx, i):
        if i > 0 and lx.text[i - 1] == "<":
            return None
        m = rx.match(lx.text, i)
        if not m:
            return None
        lx.pending.append(("heredoc", m.group("id"), indent_ok))
        return ("skip", m.end(), None)

    return [("<", match)]


YAML_SHELL_KEY = re.compile(r"[ \t]*(?:-[ \t]+)?run[ \t]*:[ \t]*$")


def yaml_block_scalar():
    """A block scalar's body is text, except under a `run` key, where it is a shell program."""
    rx = re.compile(r"[|>][0-9+-]*[ \t]*(?=#|\n|$)")

    def match(lx, i):
        t = lx.text
        j = i - 1
        while j >= 0 and t[j] in " \t":
            j -= 1
        if j >= 0 and t[j] not in ":-\n" and not t[j].isspace():
            return None
        m = rx.match(t, i)
        if not m:
            return None
        start = t.rfind("\n", 0, i) + 1
        indent = len(t[start:]) - len(t[start:].lstrip(" "))
        body_lang = "shell" if YAML_SHELL_KEY.match(t, start, i) else None
        lx.pending.append(("indent", indent, body_lang))
        return ("skip", m.end(), None)

    return [("|", match), (">", match)]


def yaml_quoted(q, **kwargs):
    """A quote opens a YAML scalar only where a node can start, not inside a plain scalar such as `it's`."""
    _, inner = quoted(q, **kwargs)

    def match(lx, i):
        t = lx.text
        j = i - 1
        while j >= 0 and t[j] in " \t":
            j -= 1
        prev = t[j] if j >= 0 else "\n"
        if prev in "\n[{,":
            return inner(lx, i)
        if prev in ":-?" and j < i - 1:
            return inner(lx, i)
        return None

    return q[0], match


def python_strings():
    triple = [literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), literal(r"'''(?:\\.|[^\\])*?(?:'''|\Z)", "'", re.S)]
    docstring_rx = re.compile(r'("""|\'\'\')(?:\\.|[^\\])*?(?:\1|\Z)', re.S)

    def doc_match(lx, i):
        m = docstring_rx.match(lx.text, i)
        if not m or not _at_line_start(lx.text, i) or not _python_docstring_position(lx.text, i):
            return None
        return ("comment", m.end(), "module-docstring" if not _code_lines_before(lx.text, i) else "docstring")

    out = [('"', doc_match), ("'", doc_match)]
    for group in triple:
        out += group
    out += [quoted('"'), quoted("'")]
    return out


DEF_OR_CLASS = re.compile(r"^\s*(?:async\s+def|def|class)\b")


def _code_lines_before(text, i):
    before = text[:i].rstrip("\n \t")
    return [ln for ln in before.split("\n") if ln.strip() and not ln.strip().startswith("#")]


def _python_docstring_position(text, i):
    lines = _code_lines_before(text, i)
    if not lines:
        return True
    if not lines[-1].rstrip().endswith(":"):
        return False
    line_start = text.rfind("\n", 0, i) + 1
    indent = i - line_start
    for ln in reversed(lines):
        stripped_indent = len(ln) - len(ln.lstrip())
        if stripped_indent < indent:
            return bool(DEF_OR_CLASS.match(ln))
    return False


def rust_raw_string():
    rx = re.compile(r'b?r(#*)"')

    def match(lx, i):
        t = lx.text
        if i > 0 and IDENT.match(t[i - 1]):
            return None
        m = rx.match(t, i)
        if not m:
            return None
        close = '"' + m.group(1)
        end = t.find(close, m.end())
        return ("skip", len(t) if end == -1 else end + len(close), None)

    return [("r", match), ("b", match)]


def char_literal(prefix_guard=True):
    return literal(r"'(?:\\(?:u\{[0-9a-fA-F]+\}|x[0-9a-fA-F]{2}|.)|[^\\'\n])'", "'", not_after_ident=prefix_guard)


def lua_long(kind):
    rx = re.compile(r"\[(=*)\[")

    def match(lx, i):
        t = lx.text
        start = i + 2 if kind == "comment" else i
        if kind == "comment" and not t.startswith("--", i):
            return None
        m = rx.match(t, start)
        if not m:
            return None
        close = "]" + m.group(1) + "]"
        end = t.find(close, m.end())
        end = len(t) if end == -1 else end + len(close)
        return ("comment", end, "block") if kind == "comment" else ("skip", end, None)

    return ("-" if kind == "comment" else "["), match


def html_embedded(tag, spec_name):
    open_rx = re.compile(r"<%s\b[^>]*>" % tag, re.I)

    def match(lx, i):
        m = open_rx.match(lx.text, i)
        if not m:
            return None
        close = re.compile(r"</%s\s*>" % tag, re.I).search(lx.text, m.end())
        end = len(lx.text) if not close else close.start()
        lx.sublex(m.end(), end, spec_name)
        return ("skip", end if not close else close.end(), None)

    return "<", match


def frontmatter(spec_name):
    """Astro: a TypeScript block between --- lines at the top of the file."""

    def match(lx, i):
        t = lx.text
        if i != len(t) - len(t.lstrip()) or not t.startswith("---", i):
            return None
        close = t.find("\n---", i + 3)
        if close == -1:
            return None
        lx.sublex(i + 3, close, spec_name)
        return ("skip", close + 4, None)

    return "-", match


HTML_TAG = literal(r"<[A-Za-z][^>\"']*(?:(?:\"[^\"]*\"|'[^']*')[^>\"']*)*>", "<")

# ---------------------------------------------------------------------------
# Languages
# ---------------------------------------------------------------------------

C_LINE = line_comment("//")
C_BLOCK = block_comment("/*", "*/")
C_BLOCK_NESTED = block_comment("/*", "*/", nests=True)
HASH = line_comment("#")
HASH_WORD = line_comment("#", need_space=True)
DQ = quoted('"')
SQ = quoted("'")


def spec(*matchers, doc=()):
    flat = []
    for m in matchers:
        if isinstance(m, list):
            flat.extend(m)
        else:
            flat.append(m)
    return {"matchers": flat, "doc": tuple(doc)}


C_DOC = ("///", "//!", "/**", "/*!")

SPECS = {
    "c": spec(C_LINE, C_BLOCK, DQ, char_literal(), doc=C_DOC),
    "java": spec(C_LINE, C_BLOCK, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), DQ, char_literal(), doc=C_DOC),
    "csharp": spec(C_LINE, C_BLOCK, literal(r'@"(?:[^"]|"")*"', "@"), literal(r'"""(?:[^"]|"(?!""))*"""', '"', re.S), DQ, char_literal(), doc=C_DOC),
    "go": spec(C_LINE, C_BLOCK, literal(r"`[^`]*`", "`", re.S), DQ, char_literal(), doc=C_DOC),
    "rust": spec(C_LINE, C_BLOCK_NESTED, rust_raw_string(), quoted('"', multiline=True), char_literal(), doc=C_DOC),
    "nested_c": spec(C_LINE, C_BLOCK_NESTED, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), quoted('"'), char_literal(), doc=C_DOC),
    "dart": spec(C_LINE, C_BLOCK_NESTED, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), literal(r"'''(?:\\.|[^\\])*?(?:'''|\Z)", "'", re.S), DQ, SQ, doc=C_DOC),
    "zig": spec(C_LINE, DQ, char_literal(), doc=("///", "//!")),
    "js": spec(C_LINE, C_BLOCK, interpolated("`"), DQ, SQ, js_regex(), doc=("/**", "/*!")),
    "php": spec(C_LINE, line_comment("#", not_before="["), C_BLOCK, heredoc(r"<<<[ \t]*['\"]?(?P<id>[A-Za-z_]\w*)['\"]?"), quoted('"', multiline=True), quoted("'", multiline=True), doc=("/**",)),
    "css": spec(C_BLOCK, DQ, SQ),
    "scss": spec(line_comment("//", not_after=":"), C_BLOCK, DQ, SQ),
    "python": spec(HASH, python_strings()),
    "ruby": spec(HASH_WORD, block_comment("=begin", "=end", line_start=True), heredoc(r"<<[-~]?(['\"]?)(?P<id>[A-Z_][A-Z0-9_]*)\1"), interpolated('"', ("#{",)), quoted("'", multiline=True)),
    "shell": spec(HASH_WORD, heredoc(r"<<-?[ \t]*(['\"]?)(?P<id>[A-Za-z_]\w*)\1"), quoted('"', multiline=True), quoted("'", multiline=True, escape=None)),
    "perl": spec(HASH_WORD, block_comment("=pod", "=cut", line_start=True), block_comment("=head", "=cut", line_start=True), heredoc(r"<<[~]?(['\"]?)(?P<id>[A-Z_][A-Z0-9_]*)\1"), quoted('"', multiline=True), quoted("'", multiline=True)),
    "powershell": spec(HASH, block_comment("<#", "#>"), literal(r'@"\n.*?\n"@', "@", re.S), literal(r"@'\n.*?\n'@", "@", re.S), quoted('"', multiline=True, escape="`"), quoted("'", multiline=True, escape=None, doubled=True)),
    "hcl": spec(HASH, C_LINE, C_BLOCK, heredoc(r"<<-?(?P<id>[A-Za-z_]\w*)"), interpolated('"', ("${", "%{"), multiline=False)),
    "yaml": spec(HASH_WORD, yaml_block_scalar(), yaml_quoted('"', multiline=True), yaml_quoted("'", multiline=True, escape=None, doubled=True)),
    "toml": spec(HASH, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), literal(r"'''.*?(?:'''|\Z)", "'", re.S), DQ, quoted("'", escape=None)),
    "hash_line_start": spec(line_comment("#", line_start=True)),
    "ini": spec(line_comment("#", line_start=True), line_comment(";", line_start=True)),
    "env": spec(HASH_WORD, quoted('"'), quoted("'", escape=None)),
    "make": spec(line_comment("#", not_after="\\")),
    "cmake": spec(block_comment("#[[", "]]"), HASH, quoted('"', multiline=True)),
    "sql": spec(line_comment("--"), C_BLOCK, literal(r"\$([A-Za-z_]\w*|)\$.*?\$\1\$", "$", re.S), quoted("'", multiline=True, escape=None, doubled=True), quoted('"', escape=None, doubled=True)),
    "lua": spec(lua_long("comment"), line_comment("--"), lua_long("string"), DQ, SQ, doc=("---",)),
    "haskell": spec(block_comment("{-", "-}", nests=True), line_comment("--", not_before="!#$%&*+./<=>?@\\^|~:"), DQ, char_literal(), doc=("-- |", "{- |")),
    "ml": spec(block_comment("(*", "*)", nests=True), quoted('"', multiline=True), char_literal(), doc=("(**",)),
    "fsharp": spec(C_LINE, block_comment("(*", "*)", nests=True), literal(r'"""(?:[^"]|"(?!""))*"""', '"', re.S), quoted('"', multiline=True), char_literal(), doc=("///",)),
    "lisp": spec(line_comment(";", not_after="\\"), block_comment("#|", "|#", nests=True), quoted('"', multiline=True)),
    "erlang": spec(line_comment("%", not_after="$"), DQ),
    "elixir": spec(line_comment("#", not_after="?"), literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), interpolated('"', ("#{",)), SQ),
    "fortran": spec(line_comment("!"), DQ, SQ),
    "latex": spec(line_comment("%", not_after="\\")),
    "vb": spec(line_comment("'"), line_comment("REM ", line_start=True), quoted('"', escape=None, doubled=True)),
    "batch": spec(line_comment("REM", line_start=True), line_comment("rem", line_start=True), line_comment("::", line_start=True)),
    "nim": spec(block_comment("#[", "]#", nests=True), HASH, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), DQ, char_literal(), doc=("##",)),
    "julia": spec(block_comment("#=", "=#", nests=True), HASH, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), DQ, char_literal()),
    "r": spec(HASH, quoted('"', multiline=True), quoted("'", multiline=True), doc=("#'",)),
    "nix": spec(HASH, C_BLOCK, literal(r"''(?:'''|''\$|''\\.|[^'])*?''(?!['$\\])", "'", re.S), interpolated('"', ("${",))),
    "graphql": spec(HASH, literal(r'"""(?:\\.|[^\\])*?(?:"""|\Z)', '"', re.S), DQ),
    "html": spec(block_comment("<!--", "-->"), html_embedded("script", "js"), html_embedded("style", "css"), HTML_TAG),
    "astro": spec(frontmatter("js"), block_comment("<!--", "-->"), block_comment("{/*", "*/}"), html_embedded("script", "js"), html_embedded("style", "css"), HTML_TAG),
}

EXTENSIONS = {
    "c": "c", "h": "c", "cc": "c", "cpp": "c", "cxx": "c", "hpp": "c", "hh": "c", "hxx": "c", "m": "c", "mm": "c",
    "proto": "c", "jsonc": "c", "json5": "c", "glsl": "c", "hlsl": "c", "cu": "c", "sol": "c", "v": "c",
    "java": "java", "groovy": "java", "gradle": "java", "cs": "csharp", "go": "go", "rs": "rust",
    "kt": "nested_c", "kts": "nested_c", "scala": "nested_c", "sc": "nested_c", "swift": "nested_c", "d": "nested_c",
    "dart": "dart", "zig": "zig",
    "js": "js", "mjs": "js", "cjs": "js", "jsx": "js", "ts": "js", "tsx": "js", "mts": "js", "cts": "js",
    "php": "php", "css": "css", "scss": "scss", "less": "scss", "sass": "scss",
    "py": "python", "pyi": "python", "pyw": "python",
    "rb": "ruby", "rake": "ruby", "gemspec": "ruby",
    "sh": "shell", "bash": "shell", "zsh": "shell", "ksh": "shell", "fish": "shell",
    "pl": "perl", "pm": "perl", "t": "perl",
    "ps1": "powershell", "psm1": "powershell", "psd1": "powershell",
    "tf": "hcl", "tfvars": "hcl", "hcl": "hcl", "nomad": "hcl",
    "yml": "yaml", "yaml": "yaml", "toml": "toml",
    "ini": "ini", "cfg": "ini", "conf": "ini", "properties": "ini", "env": "env",
    "mk": "make", "cmake": "cmake", "sql": "sql", "lua": "lua",
    "hs": "haskell", "lhs": "haskell", "elm": "haskell", "purs": "haskell",
    "ml": "ml", "mli": "ml", "sml": "ml", "fs": "fsharp", "fsi": "fsharp", "fsx": "fsharp",
    "lisp": "lisp", "cl": "lisp", "el": "lisp", "clj": "lisp", "cljs": "lisp", "cljc": "lisp", "edn": "lisp",
    "scm": "lisp", "ss": "lisp", "rkt": "lisp", "fnl": "lisp",
    "erl": "erlang", "hrl": "erlang", "ex": "elixir", "exs": "elixir",
    "f": "fortran", "f90": "fortran", "f95": "fortran", "f03": "fortran", "f08": "fortran",
    "tex": "latex", "sty": "latex", "cls": "latex", "vb": "vb", "bas": "vb", "bat": "batch", "cmd": "batch",
    "nim": "nim", "jl": "julia", "r": "r", "nix": "nix", "graphql": "graphql", "gql": "graphql",
    "html": "html", "htm": "html", "xhtml": "html", "xml": "html", "svg": "html", "vue": "html", "svelte": "html",
    "astro": "astro",
}

FILENAMES = {
    "Dockerfile": "hash_line_start", "Containerfile": "hash_line_start", "Makefile": "make", "GNUmakefile": "make",
    "CMakeLists.txt": "cmake", "Gemfile": "ruby", "Rakefile": "ruby", "Brewfile": "ruby", "Podfile": "ruby",
    "Vagrantfile": "ruby", "Jenkinsfile": "java", "BUILD": "python", "BUILD.bazel": "python", "WORKSPACE": "python",
    "Tiltfile": "python", ".gitignore": "hash_line_start", ".dockerignore": "hash_line_start",
    ".gitattributes": "hash_line_start", ".editorconfig": "ini", ".env": "env", "Procfile": "hash_line_start",
}

# Comments with a consumer other than the reader: tools, compilers, licences.
# Matched against the raw comment and against it with its delimiters stripped.
DIRECTIVES = re.compile(
    r"^#!|^\{-#|^//\s*go:|^//\s*\+build|^#\s*(syntax|escape|check)\s*=|^///\s*<reference\b|-\*-.*-\*-|^(vi|vim|ex):\s"
    r"|coding[:=]\s*[\w.-]+|\bnoqa\b|type:\s*ignore|\b(pylint|pyright|pyrefly|mypy|isort|ruff|flake8|bandit|pyre)\s*:|fmt:\s*(off|on|skip)"
    r"|eslint-(disable|enable)|^eslint\s|@ts-(ignore|expect-error|nocheck|check)\b|prettier-ignore|biome-ignore|deno-lint-ignore"
    r"|(istanbul|c8|v8) ignore|@vite-ignore|webpack[A-Z]\w*\s*:|@jsx\w*\b|@flow\b|^jshint\b|^/\*\s*(global|exported)\s"
    r"|\bnolint\b|NOLINT|clang-format\s+(on|off)|rubocop:|frozen_string_literal|^shellcheck\s|tflint-ignore|checkov:skip"
    r"|tfsec:ignore|trivy:ignore|\bnosec\b|kics-scan|yaml-language-server|SPDX-License-Identifier|@generated\b|@license\b|@preserve\b"
    r"|swiftlint:|ktlint-disable|@Suppress|noinspection|^language=|cspell:|spell-checker:|^(end)?region\b|LINT\.(IfChange|ThenChange)"
    r"|codespell:|markdownlint-|stylelint-|htmlhint|sourceMappingURL|^copyright\b|\(c\)\s*(19|20)\d\d|licensed under|all rights reserved",
    re.I,
)


def is_directive(body, line_index):
    if line_index == 0 and body.startswith("#!"):
        return True
    stripped = body.lstrip("/#*-;%!' \t<{(=")
    return bool(DIRECTIVES.search(body) or DIRECTIVES.search(stripped))


GENERATED = re.compile(r"@generated|DO NOT EDIT|Code generated .* DO NOT EDIT|auto-generated|autogenerated|maintained automatically", re.I)
# Skipped everywhere unless --include-vendored: other people's code.
VENDORED_DIRS = {"node_modules", "vendor", "third_party", "third-party", "bower_components", "Pods", "jspm_packages"}
# Skipped only when walking a directory without git, where nothing says they are ignored.
UNTRACKED_OUTPUT_DIRS = {".git", ".hg", ".svn", "dist", "build", "target", "out", "__pycache__", ".venv", "venv", ".tox",
                         ".terraform", "coverage", ".next", ".nuxt", ".cache"}


class Lexer:
    def __init__(self, text, lang):
        self.text = text
        self.comments = []
        self.pending = []
        self._specs = {}
        self.spec = self._load(lang)

    def _load(self, lang):
        if lang not in self._specs:
            s = SPECS[lang]
            by_first = {}
            for first, fn in s["matchers"]:
                by_first.setdefault(first, []).append(fn)
            chars = set(by_first) | {"\n", "{", "}"}
            self._specs[lang] = {
                "by_first": by_first,
                "doc": s["doc"],
                "interesting": re.compile("[" + "".join(re.escape(c) for c in sorted(chars)) + "]"),
            }
        return self._specs[lang]

    def sublex(self, start, end, lang):
        outer_text, outer_spec, outer_pending = self.text, self.spec, self.pending
        self.spec, self.pending = self._load(lang), []
        self.text = outer_text[:end]
        self.lex(start)
        self.text, self.spec, self.pending = outer_text, outer_spec, outer_pending

    def lex(self, i, stop_at_brace=False):
        t, spec, depth = self.text, self.spec, 0
        n = len(t)
        while i < n:
            m = spec["interesting"].search(t, i)
            if not m:
                return n
            i = m.start()
            ch = t[i]
            if ch == "\n":
                i = self._skip_pending(i) if self.pending else i + 1
                continue
            if stop_at_brace and ch in "{}":
                if ch == "}" and depth == 0:
                    return i + 1
                depth += 1 if ch == "{" else -1
            for fn in spec["by_first"].get(ch, ()):
                result = fn(self, i)
                if result:
                    kind, end, comment_kind = result
                    if kind == "comment":
                        self._add(i, end, comment_kind, spec["doc"])
                    i = max(end, i + 1)
                    break
            else:
                i += 1
        return n

    def _skip_pending(self, i):
        t = self.text
        pos = i + 1
        pending, self.pending = self.pending, []
        for kind, value, extra in pending:
            if kind == "heredoc":
                rx = re.compile(r"^%s%s[ \t]*;?$" % (r"[ \t]*" if extra else "", re.escape(value)), re.M)
                m = rx.search(t, pos)
                pos = len(t) if not m else _line_end(t, m.end()) + 1
            else:
                body_start = pos
                while pos < len(t):
                    line_end = _line_end(t, pos)
                    line = t[pos:line_end]
                    if line.strip() and len(line) - len(line.lstrip(" ")) <= value:
                        break
                    pos = line_end + 1
                if extra:
                    self.sublex(body_start, min(pos, len(t)), extra)
        return min(pos, len(t))

    def _add(self, start, end, kind, doc_prefixes):
        body = self.text[start:end]
        if kind == "line" or kind == "block":
            if any(body.startswith(p) for p in doc_prefixes) and body not in ("/**/",) and not body.startswith("////"):
                kind = "doc"
        self.comments.append((start, end, kind))


def language_for(path):
    name = os.path.basename(path)
    if name in FILENAMES:
        return FILENAMES[name]
    if name.startswith("Dockerfile") or name.endswith(".dockerfile"):
        return "hash_line_start"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext == "r" or name.endswith(".R"):
        return "r"
    return EXTENSIONS.get(ext)


def normalise(text):
    return " ".join(text.split())


def scan_file(path, rel):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        return None, "unreadable: %s" % e
    if b"\0" in raw[:8192]:
        return None, "binary"
    text = raw.decode("utf-8", errors="replace")
    head = "\n".join(text.split("\n", 5)[:5])
    if GENERATED.search(head):
        return None, "generated"
    lines = text.split("\n")
    if lines and sum(len(ln) for ln in lines) / max(len(lines), 1) > 500:
        return None, "minified"
    lang = language_for(path)
    if not lang:
        return None, "unknown language"
    lx = Lexer(text, lang)
    lx.lex(0)
    starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            starts.append(idx + 1)

    def line_of(offset):
        return bisect.bisect_right(starts, offset) - 1

    comments = sorted(lx.comments)
    covered = {}
    for start, end, _ in comments:
        for ln in range(line_of(start), line_of(max(end - 1, start)) + 1):
            covered.setdefault(ln, []).append((start, end))

    def comment_only(ln):
        line_start = starts[ln]
        line_end = starts[ln + 1] - 1 if ln + 1 < len(starts) else len(text)
        chars = list(text[line_start:line_end])
        for s, e in covered.get(ln, []):
            for k in range(max(s, line_start), min(e, line_end)):
                chars[k - line_start] = " "
        return not "".join(chars).strip()

    results, seen, claimed = [], Counter(), set()
    for start, end, kind in comments:
        body = text[start:end].rstrip("\n")
        first, last = line_of(start), line_of(max(end - 1, start))
        freed = 0
        for ln in range(first, last + 1):
            if ln not in claimed and comment_only(ln):
                claimed.add(ln)
                freed += 1
        norm = normalise(body)
        seen[norm] += 1
        identity = hashlib.sha1(("%s\0%s\0%d" % (rel, norm, seen[norm])).encode()).hexdigest()[:16]
        directive = is_directive(body, first)
        results.append({
            "id": identity, "file": rel, "line": first + 1, "end_line": last + 1, "kind": kind, "language": lang,
            "lines_freed": freed, "inline": freed == 0, "directive": directive, "text": body,
        })
    return results, None


def repo_root():
    try:
        return subprocess.check_output(["git", "rev-parse", "--show-toplevel"], stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _norm(path):
    return os.path.normpath(path).replace(os.sep, "/")


def _within(path, dirs):
    path = _norm(path)
    return any(d == "." or path == d or path.startswith(d + "/") for d in (_norm(x) for x in dirs))


def _has_vendored_name(path):
    return bool(set(_norm(path).split("/")) & VENDORED_DIRS)


def _vendored_dirs(files):
    """The outermost directories with a vendored name that hold these files."""
    found = set()
    for f in files:
        parts = _norm(f).split("/")
        for k, part in enumerate(parts[:-1]):
            if part in VENDORED_DIRS:
                found.add("/".join(parts[: k + 1]))
                break
    return sorted(found)


def list_files(paths, include_vendored, include_untracked, vendored=None):
    """Returns (files relative to the current directory, files skipped as vendored).

    vendored lists the vendored directories. Without it, any directory with a vendored name is one.
    """
    files = []
    if repo_root():
        cmd = ["git", "ls-files", "-z", "--cached"]
        if include_untracked:
            cmd += ["--others", "--exclude-standard"]
        out = subprocess.check_output(cmd + ["--"] + (paths or ["."]), text=True)
        files = [f for f in out.split("\0") if f]
    else:
        for p in paths or ["."]:
            if os.path.isfile(p):
                files.append(p)
                continue
            for dirpath, dirnames, filenames in os.walk(p):
                if not include_vendored:
                    dirnames[:] = [d for d in dirnames if d not in VENDORED_DIRS | UNTRACKED_OUTPUT_DIRS]
                files += [os.path.join(dirpath, fn) for fn in filenames]
    files = sorted(set(os.path.normpath(f) for f in files))
    if include_vendored:
        return files, []
    is_vendored = _has_vendored_name if vendored is None else (lambda f: _within(f, vendored))
    kept, skipped = [], []
    for f in files:
        (skipped if is_vendored(f) else kept).append(f)
    return kept, skipped


def collect(paths, args, exceptions=None, vendored=None):
    files, vendored_files = list_files(paths, args.include_vendored, args.include_untracked, vendored)
    base = os.getcwd()
    exceptions = exceptions or {}
    path_globs = exceptions.get("paths", [])
    patterns = [re.compile(p) for p in exceptions.get("patterns", [])]
    kinds = set(exceptions.get("kinds", []))
    comments, skipped = [], Counter()
    if vendored_files:
        skipped["vendored"] = len(vendored_files)
    for rel in files:
        full = os.path.join(base, rel)
        if not os.path.isfile(full):
            continue
        if any(fnmatch.fnmatch(rel, g) for g in path_globs):
            skipped["excepted path"] += 1
            continue
        found, reason = scan_file(full, rel.replace(os.sep, "/"))
        if reason:
            key = reason if reason != "unknown language" else "unknown language (.%s)" % (rel.rsplit(".", 1)[-1] if "." in os.path.basename(rel) else os.path.basename(rel))
            skipped[key] += 1
            continue
        for c in found:
            c["exempt"] = c["directive"] or c["kind"] in kinds or any(p.search(c["text"]) for p in patterns)
        comments.extend(found)
    return comments, skipped, len(files)


def load_baseline(path):
    with open(path) as f:
        data = json.load(f)
    data.setdefault("scope", ["."])
    data.setdefault("exceptions", {"patterns": [], "paths": []})
    data.setdefault("comments", [])
    return data


def _baseline_filters(args):
    if not args.baseline:
        return None, None
    data = load_baseline(args.baseline)
    return data["exceptions"], data.get("vendored")


def cmd_scan(args):
    comments, skipped, total = collect(args.paths, args, *_baseline_filters(args))
    if args.json:
        json.dump({"files_considered": total, "skipped": dict(skipped), "comments": comments}, sys.stdout, indent=2)
        print()
        return 0
    for c in comments:
        flag = " [exempt]" if c["exempt"] else ""
        first_line = c["text"].split("\n")[0][:100]
        print("%s:%d-%d %s%s  %s" % (c["file"], c["line"], c["end_line"], c["kind"], flag, first_line))
    print("\n%d comments in %d files considered; skipped: %s" % (len(comments), total, dict(skipped) or "none"), file=sys.stderr)
    return 0


def cmd_estimate(args):
    comments, skipped, total = collect(args.paths, args, *_baseline_filters(args))
    gross = sum(c["lines_freed"] for c in comments)
    removable = [c for c in comments if not c["exempt"]]
    achievable = sum(c["lines_freed"] for c in removable)
    by_kind = Counter()
    for c in comments:
        by_kind[c["kind"]] += c["lines_freed"]
    summary = {
        "comments": len(comments), "exempt_comments": len(comments) - len(removable),
        "inline_comments": sum(1 for c in comments if c["inline"]),
        "gross_lines": gross, "achievable_lines": achievable, "lines_by_kind": dict(by_kind),
        "files_considered": total, "skipped": dict(skipped),
    }
    if args.json:
        json.dump(summary, sys.stdout, indent=2)
        print()
    else:
        for k, v in summary.items():
            print("%-20s %s" % (k, v))
    return 0


def _digest(text):
    return hashlib.sha1(normalise(text).encode()).hexdigest()[:16]


def _entries(comments):
    return [{"id": c["id"], "file": c["file"], "line": c["line"], "text": c["text"].split("\n")[0][:120],
             "digest": _digest(c["text"])}
            for c in comments if not c["exempt"]]


def _texts(entries, by_digest):
    return Counter(e["digest"] if by_digest else normalise(e["text"]) for e in entries)


def _grown(old_entries, new_entries):
    """Entries in new beyond what old allows, compared by text so renamed files keep their allowance."""
    by_digest = all("digest" in e for e in old_entries + new_entries)
    old, new = _texts(old_entries, by_digest), _texts(new_entries, by_digest)
    grown, seen = [], Counter()
    for e in new_entries:
        key = e["digest"] if by_digest else normalise(e["text"])
        seen[key] += 1
        if seen[key] > old.get(key, 0):
            grown.append(e)
    return grown


def cmd_baseline(args):
    exists = os.path.exists(args.baseline)
    if args.init and exists and not args.force:
        print("%s exists; use --update, or --init --force to start over" % args.baseline, file=sys.stderr)
        return 2
    if args.update and not exists:
        print("%s does not exist; use --init" % args.baseline, file=sys.stderr)
        return 2
    if exists and not args.force:
        data = load_baseline(args.baseline)
    else:
        scope = args.paths or ["."]
        found = [] if args.include_vendored else list_files(scope, False, args.include_untracked)[1]
        data = {"version": 1, "scope": scope, "vendored": _vendored_dirs(found),
                "exceptions": {"patterns": [], "paths": []}, "comments": []}
    comments, _, _ = collect(args.paths or data["scope"], args, data["exceptions"], data.get("vendored"))
    entries = _entries(comments)
    if args.update:
        grown = _grown(data["comments"], entries)
        if grown:
            print("Refusing to add comments to the baseline. New or edited comments:", file=sys.stderr)
            for e in grown:
                print("  %s:%d  %s" % (e["file"], e["line"], e["text"][:100]), file=sys.stderr)
            return 1
    removed = len(data["comments"]) - len(entries) if exists and not args.force else 0
    data["comments"] = entries
    with open(args.baseline, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    print("Baseline %s: %d comments%s" % (args.baseline, len(entries), "; %d removed" % removed if removed > 0 else ""))
    return 0


def _uncovered(old_scope, new_scope):
    """Paths in old_scope that no path in new_scope reaches."""
    return [p for p in old_scope if not _within(p, new_scope)]


def _vendored_changes(base, current):
    """How the vendored list skips more than base's did: base without a list skips by name."""
    if current is None:
        return ["the vendored list was removed, so directories are skipped by name again"] if base is not None else []
    added = [p for p in current if not (_has_vendored_name(p) if base is None else _within(p, base))]
    return ["vendored path added: %r" % p for p in added]


def cmd_check(args):
    data = load_baseline(args.baseline)
    scope = args.paths or data["scope"]
    vendored = data.get("vendored")
    comments, skipped, _ = collect(scope, args, data["exceptions"], vendored)
    current = {e["id"]: e for e in _entries(comments)}
    allowed = {e["id"]: e for e in data["comments"]}
    errors = []
    for cid, e in current.items():
        if cid not in allowed:
            errors.append("new comment: %s:%d  %s" % (e["file"], e["line"], e["text"][:100]))
    for cid, e in allowed.items():
        if cid not in current:
            errors.append("baseline entry no longer present (prune with `baseline --update`): %s:%d  %s" % (e["file"], e["line"], e["text"][:80]))
    if args.base_ref:
        rel = os.path.relpath(os.path.abspath(args.baseline), repo_root() or os.getcwd()).replace(os.sep, "/")
        try:
            base_raw = subprocess.check_output(["git", "show", "%s:%s" % (args.base_ref, rel)], stderr=subprocess.DEVNULL, text=True)
            base = json.loads(base_raw)
        except (subprocess.CalledProcessError, ValueError):
            base = None
            if args.require_base:
                errors.append("baseline %s does not exist at %s" % (rel, args.base_ref))
        if base is not None:
            for e in _grown(base.get("comments", []), data["comments"]):
                errors.append("baseline gained an entry since %s: %s:%d  %s" % (args.base_ref, e["file"], e["line"], e["text"][:100]))
            if not args.allow_exception_changes:
                for path in _uncovered(base.get("scope", ["."]), scope):
                    errors.append("scope no longer covers %r, as it did at %s (needs --allow-exception-changes)" % (path, args.base_ref))
                for change in _vendored_changes(base.get("vendored"), vendored):
                    errors.append("%s since %s (needs --allow-exception-changes)" % (change, args.base_ref))
            base_exc = base.get("exceptions", {})
            for key in ("patterns", "paths", "kinds"):
                added = set(data["exceptions"].get(key, [])) - set(base_exc.get(key, []))
                for item in sorted(added):
                    if not args.allow_exception_changes:
                        errors.append("exception %s added since %s: %r (needs --allow-exception-changes)" % (key, args.base_ref, item))
    for e in errors:
        print(e)
    if errors:
        print("\n%d problem(s). Comments are not allowed in this scope; record decisions in an ADR instead." % len(errors))
        return 1
    print("OK: %d baselined comments remain, none new." % len(current))
    if vendored is None and skipped.get("vendored"):
        print("Note: %d files were skipped only because of a directory name. To list the vendored directories "
              "in the baseline instead, run `baseline --init --force`." % skipped["vendored"], file=sys.stderr)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("paths", nargs="*", help="files or directories (default: baseline scope, else .)")
        p.add_argument("--include-vendored", action="store_true", help="scan node_modules, vendor, build output, etc.")
        p.add_argument("--include-untracked", action="store_true", help="in a git repo, also scan untracked, non-ignored files")

    p = sub.add_parser("scan", help="list comments")
    common(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--baseline", help="apply this baseline's exceptions")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("estimate", help="lines that deleting comments would remove")
    common(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--baseline", help="apply this baseline's exceptions")
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("baseline", help="record the comments that remain")
    common(p)
    p.add_argument("--baseline", required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true", help="create the baseline from the current comments")
    mode.add_argument("--update", action="store_true", help="prune deleted comments; refuses to add any")
    p.add_argument("--force", action="store_true", help="with --init, overwrite an existing baseline")
    p.set_defaults(func=cmd_baseline)

    p = sub.add_parser("check", help="fail on comments not in the baseline")
    common(p)
    p.add_argument("--baseline", required=True)
    p.add_argument("--base-ref", help="git ref to compare the baseline against, e.g. origin/main")
    p.add_argument("--require-base", action="store_true", help="fail if the baseline is missing at --base-ref")
    p.add_argument("--allow-exception-changes", action="store_true")
    p.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
