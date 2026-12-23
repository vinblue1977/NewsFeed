#!/usr/bin/env bash
# Privacy guard: fails on personal data in tracked files, new files not yet added (git-ignored ones are skipped) or commit
# history (the repo may be public). New files are scanned too, so a local run catches what CI would.
set -euo pipefail

status=0
names_check="$(dirname "$0")/check_private_names.py"
# What the checks below print goes to public CI logs, so a line that holds a private name is withheld.
show() { python3 "$names_check" --mask <<<"$1"; }

# Emails, except no-reply and example addresses.
if found="$(git -c core.quotePath=false grep --untracked --exclude-standard -nIE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' -- ':!*package-lock.json' \
  | grep -vE '@(users\.)?noreply\.(github|anthropic)\.com|noreply@|@example\.(com|org)')"; then
  show "$found"
  echo "::error::Found email addresses above. Personal emails stay out of the repo."
  status=1
fi

# Author and committer emails must be GitHub or Anthropic no-reply addresses. PRIVACY_LOG_RANGE (e.g. BASE..HEAD, set by
# CI on pull requests) limits the scan to the PR's own commits; unset scans all history. Addresses are never printed.
# Fail closed: if git log cannot read the range (shallow clone, missing base commit) nothing was scanned.
log="$(git log --format='%ae%n%ce' ${PRIVACY_LOG_RANGE:+"$PRIVACY_LOG_RANGE"})" || {
  echo "::error::git log failed (range '${PRIVACY_LOG_RANGE:-all}'): the commit history was not scanned."
  exit 1
}
bad="$(sort -u <<<"$log" | grep -vcE '^$|@users\.noreply\.github\.com$|^noreply@(github|anthropic)\.com$' || true)"
if [ "$bad" != 0 ]; then
  echo "::error::$bad commit author/committer email(s) are not GitHub/Anthropic no-reply addresses (not printed). Set git user.email to your GitHub no-reply address."
  status=1
fi

# AWS account IDs, except the docs example used in tests.
if found="$(git -c core.quotePath=false grep --untracked --exclude-standard -nowE '[0-9]{12}' -- ':!*package-lock.json' | grep -vE ':123456789012$')"; then
  show "$found"
  echo "::error::Found 12-digit numbers above that look like AWS account IDs. The deploy reads the account from AWS."
  status=1
fi

# Private names (see check_private_names.py for where the list comes from). Skipped, and says so, without a list.
python3 "$names_check" || status=1

if found="$(git -c core.quotePath=false ls-files | grep -v '^tests/fixtures/' | grep -iE '\.(xlsx|xls|csv)$')"; then
  show "$found"
  echo "::error::Data files are tracked above. Exports and dumps must stay out of the repo."
  status=1
fi

[ "$status" -eq 0 ] && echo "No personal data found"
exit "$status"
