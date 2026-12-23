"""The privacy guard's name check, run for real against throwaway git repos. All names here are invented."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).parents[1] / "scripts" / "check_personal_data.sh"
NAMES = "Quillfen Academy\nBrambleholt\n"
AT = chr(64)  # kept out of literals so the privacy guard does not read them as email addresses
NOREPLY = f"tester{AT}users.noreply.github.com"


def clean_env(**extra):
    drop = ("PRIVATE_NAMES", "PII_DENYLIST", "PRIVACY_LOG_RANGE", "CI")
    env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith(("GIT_", "GITHUB_"))}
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


def check_pr(repo, title="feat: ok", body="fine", ref="feat/ok"):
    event = repo / ".git" / "event.json"
    event.write_text(json.dumps({"pull_request": {"title": title, "body": body, "head": {"ref": ref}}}))
    command = [sys.executable, str(GUARD.with_name("check_private_names.py")), "--pr"]
    env = clean_env(PRIVATE_NAMES=NAMES, GITHUB_EVENT_PATH=str(event))
    done = subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True)  # noqa: S603
    assert "brambleholt" not in (done.stdout + done.stderr).lower()
    return done.returncode, done.stdout


@pytest.mark.parametrize(
    ("field", "value", "where"),
    [
        ("title", "feat: Brambleholt news", "title"),
        ("body", "one\nfor Brambleholt", "body, line 2"),
        ("ref", "feat/brambleholt-news", "branch name"),
    ],
)
def test_checks_the_pull_request_text(repo, field, value, where):
    code, out = check_pr(repo, **{field: value})
    assert code == 1
    assert where in out


def test_a_clean_pull_request_with_an_empty_body_passes(repo):
    assert check_pr(repo, body=None)[0] == 0


def test_the_environment_list_takes_comment_lines(repo):
    (repo / "a.txt").write_text("# school\n")
    assert guard(repo, PRIVATE_NAMES="# school\n  # school\nBrambleholt")[0] == 0


@pytest.mark.parametrize(
    "text",
    [
        "quillfenacademy",
        "quillfen.academy.test",
        "q=Quillfen+Academy",
        "Quillfen%20Academy",
        "q=%20Brambleholt",
    ],
)
def test_finds_joined_and_url_forms(repo, text):
    (repo / "a.txt").write_text(f"{text}\n")
    code, out = guard(repo, PRIVATE_NAMES=NAMES)
    assert code == 1
    assert "a.txt:1\n" in out


@pytest.mark.parametrize(("name", "text"), [("Zo\u00eb's Hollow", "Zoe\u0308\u2019s Hollow"), ("Pim\u2019s Yard", "Pim's Yard")])
def test_folds_composition_and_apostrophes(repo, name, text):
    (repo / "a.txt").write_text(f"{text}\n", encoding="utf-8")
    assert guard(repo, PRIVATE_NAMES=name)[0] == 1
    (repo / "a.txt").write_text(f"{name}\n", encoding="utf-8")
    assert guard(repo, PRIVATE_NAMES=text)[0] == 1


def commit_file(repo, name, content):
    (repo / name).write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")


@pytest.mark.parametrize("ranged", [True, False])
def test_finds_a_name_a_commit_added_and_a_later_one_removed(repo, ranged):
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    commit_file(repo, "a.txt", "one\nBrambleholt\n")
    commit_file(repo, "a.txt", "one\n")
    commit_file(repo, "brambleholt.txt", "x\n")
    git(repo, "rm", "-q", "brambleholt.txt")
    git(repo, "commit", "-q", "-m", "remove")
    code, out = guard(repo, PRIVATE_NAMES=NAMES, **({"PRIVACY_LOG_RANGE": "origin/main..HEAD"} if ranged else {}))
    assert code == 1
    assert "added line a.txt:2\n" in out and "a file name" in out


def test_a_merge_does_not_report_what_it_brought_in(repo):
    git(repo, "checkout", "-q", "-b", "other")
    commit_file(repo, "a.txt", "Brambleholt\n")
    commit_file(repo, "a.txt", "gone\n")
    git(repo, "checkout", "-q", "-b", "mine", "other~2")
    commit_file(repo, "b.txt", "mine\n")
    base = subprocess.run(["git", "rev-parse", "other"], cwd=repo, capture_output=True, text=True).stdout.strip()  # noqa: S603, S607
    git(repo, "merge", "-q", "--no-ff", "--no-edit", "other")
    assert guard(repo, PRIVATE_NAMES=NAMES, PRIVACY_LOG_RANGE=f"{base}..HEAD")[0] == 0


def test_other_checks_withhold_a_non_ascii_path(repo):
    (repo / "Zo\u00eb.csv").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    code, out = guard(repo, PRIVATE_NAMES="Zo\u00eb")
    assert code == 1
    assert "line withheld" in out and "\\303" not in out and "Zo\u00eb" not in out
