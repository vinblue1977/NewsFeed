#!/usr/bin/env python3
"""Name check for the privacy guard: fails when a name from a private list is in the repo. It never prints a name.

The list is never in the repo. It is the union of:
- PRIVATE_NAMES: environment variable, one name per line (CI passes the repository secret of that name);
- <git common dir>/info/private-names: the same format for local runs, "#" starts a comment line. It sits under .git, so it
  cannot be committed, and every worktree of the clone reads the same file;
- PII_DENYLIST: environment variable, comma-separated (the older secret).

Scanned: tracked and new (not git-ignored) files, their paths, and commit authors and messages (PRIVACY_LOG_RANGE limits
the commits). Matching ignores case and takes whole words; "_" and "-" separate words, so a two-word name is also found
as two_words or two-words.

With --mask it copies stdin to stdout and withholds any line that holds a name (the guard's other checks print through it).
Kept runnable on older python3 versions, as macOS ships one.
"""

import os
import re
import subprocess
import sys
from pathlib import Path


def git(*args):
    out = subprocess.run(["git", *args], capture_output=True, check=True).stdout  # noqa: S603, S607 (fixed git commands)
    return out.decode("utf-8", "replace")


def load_names():
    names = os.environ.get("PRIVATE_NAMES", "").splitlines()
    names += os.environ.get("PII_DENYLIST", "").split(",")
    local = Path(git("rev-parse", "--git-common-dir").strip()) / "info" / "private-names"
    if local.exists():
        lines = local.read_text(encoding="utf-8-sig").splitlines()
        names += [line for line in lines if not line.lstrip().startswith("#")]
    return names


def compile_names(names):
    """One pattern for all names, or None when there are none."""
    parts = []
    for name in names:
        words = [re.escape(word) for word in re.split(r"[\s_-]+", name) if word]
        if words:
            parts.append(r"[\s_-]+".join(words))
    if not parts:
        return None
    return re.compile(r"(?<![^\W_])(?:" + "|".join(parts) + r")(?![^\W_])", re.IGNORECASE)


def scan_files(pattern):
    paths = sorted(set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")) - {""})
    for number, name in enumerate(paths, 1):
        shown = name
        if pattern.search(name):
            shown = f"(path withheld: file {number} of the sorted `git ls-files -co --exclude-standard`)"
            yield f"{shown}: the file name"
        path = Path(name)
        if name.endswith("package-lock.json"):  # third-party package and author names
            continue
        if path.is_symlink():
            data = os.readlink(path).encode()
        elif path.is_file():
            data = path.read_bytes()
        else:
            continue
        if b"\0" in data:  # binary
            continue
        for line, text in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            if pattern.search(text):
                yield f"{shown}:{line}"


def scan_history(pattern):
    log_range = os.environ.get("PRIVACY_LOG_RANGE")
    log = git("log", "-z", "--format=%h%n%an%n%ae%n%cn%n%ce%n%B", *([log_range] if log_range else []))
    for entry in log.split("\0"):
        commit, _, text = entry.partition("\n")
        if pattern.search(text):
            yield f"commit {commit}: author, committer or message"


def main():
    os.chdir(git("rev-parse", "--show-toplevel").strip())
    pattern = compile_names(load_names())
    if "--mask" in sys.argv:
        for line in sys.stdin.read().splitlines():
            print("(line withheld: it holds a private name)" if pattern and pattern.search(line) else line)
        return 0
    if pattern is None:
        prefix = "::warning::" if os.environ.get("CI") else ""
        print(f"{prefix}Name check SKIPPED: no private list (PRIVATE_NAMES or .git/info/private-names). Expected on forks.")
        return 0
    found = [*scan_files(pattern), *scan_history(pattern)]
    for where in found:
        print(where)
    if found:
        print("::error::A private name appears at the places above (the name is not printed, to keep it private).")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # fail closed; the message of an exception could quote a name or a path, so only its type
        print(f"::error::The name check could not run ({type(error).__name__}): names were not scanned.")
        sys.exit(1)
