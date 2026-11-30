#!/usr/bin/env python3
"""Gate of the promote workflow: decide whether a transit commit may be published.

Usage: gate.py <sha> <base>, run in a clone holding both commits; `base` is the
checked-out commit of the public main. The project policy is read from
`.github/transit.toml` on `base` (never from the candidate):

    allowed_paths = ["README\\.md", "src/[a-z0-9_/]+\\.py"]   # regex, full match, required
    forbidden_ext = [".woff2", ".map"]                       # optional, added to defaults
    max_blob = 2000000                                       # optional, bytes
    allowed_emails = ["hello@example.org"]                    # optional
    [extra_patterns]                                          # optional, label = regex
    "Ghost Admin API key" = "\\b[0-9a-f]{24}:[0-9a-f]{64}\\b"

Reads the whole tree of <sha>, never executes it. Refuses any entry that is not
a regular file on the allowlist, any binary or non UTF-8 file, any file over
the size limit, any path or line matching the generic or extra patterns (on
lines not already in the same file on base), and any match of the
PRIVATE_LEXICON secret (one case-insensitive regular expression, matched on
raw, NFKC and typography-normalised text, on the same text with CSS and
JavaScript escapes, HTML entities and tags decoded, and on the whole file with
white space removed). `.github/` is not promoted: the workflow keeps main's.

Public logs must not reveal what was refused: prints only "gate passed" or
"gate failed"; any error is a failure. PROMOTE_EXPLAIN=1 prints reasons to
stderr for local diagnosis; the workflow never sets it.
"""
from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import tomllib
import unicodedata

SHA_RE = re.compile(r"[0-9a-f]{40}")
DEFAULT_MAX_BLOB = 2_000_000
DEFAULT_FORBIDDEN_EXT = (".map", ".pyc", ".woff", ".woff2", ".ttf", ".otf", ".eot")
PATTERNS = {
    "e-mail address": re.compile(r"[\w.+-]+@(?!users\.noreply\.github\.com)[A-Za-z][\w-]*(?:\.[\w-]+)*\.[A-Za-z]{2,}\b"),
    "absolute local path": re.compile(r"(?<![\w.])/(?:srv|home|Users|root)/[\w.-]+"),
    "access token": re.compile(r"\b(?:gh[opsur]_|github[_]pat_|sk-[A-Za-z0-9]{8}|xox[bp]-|AKIA[0-9A-Z]{12})"),
    "private key block": re.compile(r"-{5}BEGIN (?:[A-Z]+ )*PRIVATE KE[Y]"),
    "1Password token": re.compile(r"\bop[s]_[A-Za-z0-9_-]{20,}|op:/{2}"),
}
TYPOGRAPHY = str.maketrans({
    "\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u00a0": " ", "\u202f": " ", "\u2009": " ",
    "\u2007": " ", "\u2002": " ", "\u2003": " ", "\u2010": "-", "\u2011": "-", "\u2012": "-",
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00ad": "", "\u200b": "", "\u2060": "", "\ufeff": "",
})
SEPARATORS = str.maketrans({"-": " ", "_": " "})
JS_ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})")
CSS_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?|\\(.)", re.S)
TAG = re.compile(r"<[^<>]*>")


def git(*args: str, check: bool = True) -> bytes:
    res = subprocess.run(["git", *args], capture_output=True, check=check, timeout=120,
                         env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
    return res.stdout if res.returncode == 0 else b""


def _char(code: str) -> str:
    try:
        return chr(int(code, 16))
    except (ValueError, OverflowError):
        return ""


def decoded(text: str) -> str:
    """Text with JavaScript and CSS escapes, HTML entities and tags undone."""
    text = JS_ESCAPE.sub(lambda m: _char(m.group(1) or m.group(2) or m.group(3)), text)
    text = CSS_ESCAPE.sub(lambda m: _char(m.group(1)) if m.group(1) else m.group(2), text)
    return TAG.sub("", html.unescape(text))


def private(lexicon: re.Pattern[str], text: str) -> bool:
    for variant in (text, decoded(text)):
        plain = unicodedata.normalize("NFKC", variant.translate(TYPOGRAPHY)).casefold()
        if any(lexicon.search(t) for t in (variant, plain, plain.translate(SEPARATORS))):
            return True
    return False


def joined(text: str) -> str:
    """Whole file with white space removed: catches a term split across lines."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text.translate(TYPOGRAPHY)).casefold())


def load_policy(base: str) -> dict:
    raw = git("show", f"{base}:.github/transit.toml", check=False)
    if not raw:
        raise ValueError("no .github/transit.toml on main")
    policy = tomllib.loads(raw.decode("utf-8"))
    allowed = [re.compile(p) for p in policy["allowed_paths"]]
    if not allowed:
        raise ValueError("empty allowed_paths")
    return {
        "allowed": allowed,
        "forbidden_ext": DEFAULT_FORBIDDEN_EXT + tuple(policy.get("forbidden_ext", ())),
        "max_blob": int(policy.get("max_blob", DEFAULT_MAX_BLOB)),
        "emails": frozenset(policy.get("allowed_emails", ())),
        "patterns": {**PATTERNS, **{k: re.compile(v) for k, v in policy.get("extra_patterns", {}).items()}},
    }


def line_findings(line: str, policy: dict) -> list[str]:
    found = []
    for label, rx in policy["patterns"].items():
        for m in rx.finditer(line):
            if label == "e-mail address" and m.group(0) in policy["emails"]:
                continue
            found.append(label)
    return found


def refused(sha: str, base: str, lexicon: re.Pattern[str], policy: dict, out: list[str]) -> bool:
    def no(reason: str) -> bool:
        out.append(reason)
        return True

    if git("cat-file", "-t", sha).strip() != b"commit":
        return no(f"{sha}: not a commit")
    entries = [e for e in git("ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0") if e]
    if not entries:
        return no("empty tree")
    refused_any = False
    for entry in entries:
        meta, path_b = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = path_b.decode("utf-8")
        if path == ".github" or path.startswith(".github/"):
            continue
        if kind != "blob" or mode not in ("100644", "100755"):
            refused_any |= no(f"{path}: not a regular file")
            continue
        if not any(rx.fullmatch(path) for rx in policy["allowed"]):
            refused_any |= no(f"{path}: path not allowed")
            continue
        if path.lower().endswith(policy["forbidden_ext"]):
            refused_any |= no(f"{path}: forbidden file type")
            continue
        if private(lexicon, path) or line_findings(path, policy):
            refused_any |= no(f"{path}: refused name")
            continue
        if int(git("cat-file", "-s", oid)) > policy["max_blob"]:
            refused_any |= no(f"{path}: too large")
            continue
        data = git("cat-file", "blob", oid)
        if b"\0" in data:
            refused_any |= no(f"{path}: binary")
            continue
        text = data.decode("utf-8")
        if lexicon.search(joined(text)) or lexicon.search(joined(decoded(text))):
            refused_any |= no(f"{path}: private term (joined)")
        known = set(git("cat-file", "blob", f"{base}:{path}", check=False)
                    .decode("utf-8", "replace").splitlines())
        for number, line in enumerate(text.splitlines(), 1):
            if private(lexicon, line):
                refused_any |= no(f"{path}:{number}: private term")
            elif line not in known:
                for label in line_findings(line, policy):
                    refused_any |= no(f"{path}:{number}: {label}")
    return refused_any


def main(argv: list[str]) -> int:
    reasons: list[str] = []
    try:
        sha, base = (argv[1], argv[2]) if len(argv) == 3 else ("", "")
        source = os.environ.get("PRIVATE_LEXICON", "").strip()
        if not SHA_RE.fullmatch(sha) or not SHA_RE.fullmatch(base) or not source:
            raise ValueError("bad arguments or empty PRIVATE_LEXICON")
        failed = refused(sha, base, re.compile(source, re.IGNORECASE), load_policy(base), reasons)
    except BaseException as exc:  # noqa: BLE001 - any error is a refusal, never a detail in the logs
        failed = True
        reasons.append(f"error: {type(exc).__name__}: {exc}")
    if failed and os.environ.get("PROMOTE_EXPLAIN") == "1":
        print("\n".join(reasons) or "refused without reason", file=sys.stderr)
    print("gate failed" if failed else "gate passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
