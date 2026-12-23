#!/usr/bin/env python3
"""Name check for the privacy guard: fails when a name from a private list is in the repo. It never prints a name.

The list is never in the repo. It is the union of:
- PRIVATE_NAMES: environment variable, one name per line, "#" starts a comment line (CI passes the secret of that name);
- <git common dir>/info/private-names: the same format for local runs. It sits under .git, so it
  cannot be committed, and every worktree of the clone reads the same file;
- PII_DENYLIST: environment variable, comma-separated (the older secret).

Scanned: tracked and new (not git-ignored) files and their paths; commit authors and messages (PRIVACY_LOG_RANGE limits
the commits); the lines and file names each commit adds, for the commits in PRIVACY_LOG_RANGE, or in origin/main..HEAD
when it is unset; the current branch name. With --pr also the pull request's title, body and branch, read from the event
file (GITHUB_EVENT_PATH) so they are never put in a command or echoed in the log.

Matching ignores case, Unicode composition and apostrophe style, and takes whole words. The words of a name may be joined
by nothing, spaces, "_", "-", ".", "+" or "%20".

With --mask it copies stdin to stdout and withholds any line that holds a name (the guard's other checks print through it).
Kept runnable on older python3 versions, as macOS ships one.
"""

import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

APOSTROPHES = str.maketrans(dict.fromkeys("\u2018\u2019\u02bc\u2032\uff07", "'"))
SEPARATOR = r"(?:[\s._+-]|%20)"


def fold(text):
    return unicodedata.normalize("NFC", text).translate(APOSTROPHES)


def git(*args):
    command = ["git", "-c", "core.quotePath=false", *args]
    out = subprocess.run(command, capture_output=True, check=True).stdout  # noqa: S603 (fixed git commands)
    return out.decode("utf-8", "replace")


def load_names():
    lines = os.environ.get("PRIVATE_NAMES", "").splitlines()
    local = Path(git("rev-parse", "--git-common-dir").strip()) / "info" / "private-names"
    if local.exists():
        lines += local.read_text(encoding="utf-8-sig").splitlines()
    names = [line for line in lines if not line.lstrip().startswith("#")]
    return names + os.environ.get("PII_DENYLIST", "").split(",")


def compile_names(names):
    """One pattern for all names, or None when there are none."""
    parts = []
    for name in names:
        words = [re.escape(word) for word in re.split(SEPARATOR + "+", fold(name)) if word]
        if words:
            parts.append((SEPARATOR + "*").join(words))
    if not parts:
        return None
    # "%20" before a name ends in a digit, so it is allowed as a word boundary by itself.
    return re.compile(r"(?:(?<![^\W_])|(?<=%20))(?:" + "|".join(parts) + r")(?![^\W_])", re.IGNORECASE)


def holds(pattern, text):
    return pattern.search(fold(text)) is not None


def scan_files(pattern):
    paths = sorted(set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")) - {""})
    for number, name in enumerate(paths, 1):
        shown = name
        if holds(pattern, name):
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
            if holds(pattern, text):
                yield f"{shown}:{line}"


def scan_history(pattern):
    log_range = os.environ.get("PRIVACY_LOG_RANGE")
    log = git("log", "-z", "--format=%h%n%an%n%ae%n%cn%n%ce%n%B", *([log_range] if log_range else []))
    for entry in log.split("\0"):
        commit, _, text = entry.partition("\n")
        if holds(pattern, text):
            yield f"commit {commit}: author, committer or message"


def commit_range():
    """The commits whose own changes are scanned: a name added by one commit and removed by a later one is still public."""
    log_range = os.environ.get("PRIVACY_LOG_RANGE")
    if log_range:
        return log_range
    known = git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/main").strip()
    return "origin/main..HEAD" if known else None


def scan_commits(pattern):
    commits = commit_range()
    if not commits:
        return
    # remerge: a merge commit shows only what differs from the automatic merge, not everything it brought in.
    show = ("log", "-1", "--no-renames", "--diff-merges=remerge", "--diff-filter=d")
    for commit in git("rev-list", commits).split():
        short = commit[:9]
        for name in git(*show, "--name-only", "-z", "--format=", commit).split("\0"):
            if holds(pattern, name.strip("\n")):
                yield f"commit {short}: a file name (not printed)"
        patch = git(
            *show,
            "-p",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--format=",
            commit,
        )
        path, line, in_hunk = "", 0, False
        for text in patch.split("\n"):
            if text.startswith("diff "):
                in_hunk = False
            elif not in_hunk and text.startswith("+++ "):
                path = text[4:].rstrip("\t").removeprefix("b/")
            elif text.startswith("@@"):
                in_hunk = True
                line = int(re.search(r" \+(\d+)", text).group(1))
            elif in_hunk and text.startswith("+"):
                if not path.endswith("package-lock.json") and holds(pattern, text[1:]):
                    shown = "(path withheld)" if holds(pattern, path) else path
                    yield f"commit {short}: added line {shown}:{line}"
                line += 1


def scan_branch(pattern):
    if holds(pattern, git("branch", "--show-current").strip()):
        yield "the current branch name"


def scan_pull_request(pattern):
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    pull = event["pull_request"]
    if holds(pattern, pull["title"]):
        yield "the pull request title"
    for line, text in enumerate((pull["body"] or "").split("\n"), 1):
        if holds(pattern, text):
            yield f"the pull request body, line {line}"
    if holds(pattern, pull["head"]["ref"]):
        yield "the pull request branch name"


def main():
    os.chdir(git("rev-parse", "--show-toplevel").strip())
    pattern = compile_names(load_names())
    if "--mask" in sys.argv:
        for line in sys.stdin.buffer.read().decode("utf-8", "replace").splitlines():
            print("(line withheld: it holds a private name)" if pattern and holds(pattern, line) else line)
        return 0
    if pattern is None:
        prefix = "::warning::" if os.environ.get("CI") else ""
        print(f"{prefix}Name check SKIPPED: no private list (PRIVATE_NAMES or .git/info/private-names). Expected on forks.")
        return 0
    found = [*scan_files(pattern), *scan_history(pattern), *scan_commits(pattern), *scan_branch(pattern)]
    if "--pr" in sys.argv:
        found += scan_pull_request(pattern)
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
