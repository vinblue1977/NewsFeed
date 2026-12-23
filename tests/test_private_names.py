"""The privacy guard's name check, run for real against throwaway git repos. All names here are invented."""

import os
import subprocess
from pathlib import Path

import pytest

GUARD = Path(__file__).parents[1] / "scripts" / "check_personal_data.sh"
NAMES = "Quillfen Academy\nBrambleholt\n"
AT = chr(64)  # kept out of literals so the privacy guard does not read them as email addresses
NOREPLY = f"tester{AT}users.noreply.github.com"


def clean_env(**extra):
    drop = ("PRIVATE_NAMES", "PII_DENYLIST", "PRIVACY_LOG_RANGE", "CI")
    env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("GIT_")}
    who = {f"GIT_{role}_NAME": "t" for role in ("AUTHOR", "COMMITTER")}
    who |= {f"GIT_{role}_EMAIL": NOREPLY for role in ("AUTHOR", "COMMITTER")}
    return env | who | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"} | extra


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, env=clean_env(), check=True, capture_output=True)  # noqa: S603, S607


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "start")
    return tmp_path


def guard(repo, **env):
    command = ["bash", str(GUARD)]
    done = subprocess.run(command, cwd=repo, env=clean_env(**env), capture_output=True, text=True)  # noqa: S603
    output = done.stdout + done.stderr
    assert "quillfen" not in output.lower() and "brambleholt" not in output.lower(), "a private name was printed"
    return done.returncode, output


def test_skips_without_a_list_and_says_so(repo):
    (repo / "a.txt").write_text("Brambleholt\n")
    code, out = guard(repo, CI="true", PRIVATE_NAMES="", PII_DENYLIST="")
    assert code == 0
    assert "::warning::Name check SKIPPED" in out


def test_other_checks_still_fail_without_a_list(repo):
    (repo / "a.txt").write_text(f"someone{AT}mail.test\n")
    code, out = guard(repo)
    assert code == 1
    assert "a.txt:1:" in out and "SKIPPED" in out


@pytest.mark.parametrize("text", ["at BRAMBLEHOLT.", "quillfen academy", "quillfen_academy = 1", "Quillfen-Academy"])
def test_finds_a_name_in_an_untracked_file_by_line(repo, text):
    (repo / "a.txt").write_text(f"fine\n{text}\n")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 1
    assert "a.txt:2\n" in out


def test_whole_words_only_and_ignored_files_are_skipped(repo):
    (repo / "a.txt").write_text("Brambleholtshire, xBrambleholt, Quillfen alone\n")
    (repo / ".gitignore").write_text("secret.txt\n")
    (repo / "secret.txt").write_text("Brambleholt\n")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 0, out


def test_a_name_in_a_file_name_is_reported_without_the_path(repo):
    (repo / "test_brambleholt.py").write_text("x = 'Brambleholt'\n")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 1
    assert "path withheld" in out and "the file name" in out


def test_reads_the_list_under_git(repo):
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "private-names").write_text("# comment\n\nBrambleholt\n")
    (repo / "a.txt").write_text("comment\nBrambleholt\n")
    code, out = guard(repo)
    assert code == 1
    assert "a.txt:2\n" in out and "a.txt:1" not in out


def test_older_comma_separated_secret_still_works(repo):
    (repo / "a.txt").write_text("Brambleholt\n")
    assert guard(repo, PII_DENYLIST="Nothing, Brambleholt")[0] == 1


def test_finds_a_name_in_a_commit_message(repo):
    git(repo, "commit", "-q", "--allow-empty", "-m", "news for Brambleholt")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 1
    assert "commit " in out


def test_other_checks_do_not_print_a_line_holding_a_name(repo):
    (repo / "a.txt").write_text(f"brambleholt{AT}mail.test\n")
    (repo / "Brambleholt.csv").write_text("x\n")
    git(repo, "add", "Brambleholt.csv")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 1
    assert "line withheld" in out


def test_fails_closed_when_history_cannot_be_read(repo):
    code, out = guard(repo, PRIVATE_NAMES=NAMES, PRIVACY_LOG_RANGE="missing..HEAD")
    assert code == 1
    assert "could not run" in out or "git log failed" in out
