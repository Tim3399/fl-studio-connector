"""Commit and PR conventions (CONTRIBUTING.md): Conventional Commits subjects, no links to non-public places.

Checks the commits of a pull request (BASE..HEAD), the PR title and body (env PR_TITLE, PR_BODY) and every tracked
file. Run locally: python .github/scripts/check_conventions.py origin/int-0.6.0 HEAD
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

TYPES = "feat|fix|docs|ci|build|test|refactor|perf|chore|revert"
SUBJECT = re.compile(rf"^({TYPES})(\([a-z0-9-]+\))?!?: \S.*$")
MAX = 72
# Links and paths that only the author can open: AI sessions and threads, tool footers, local user folders.
PRIVATE = re.compile(r"claude\.ai/|Claude-Session:|Generated with \[?Claude Code|claude-projects-attribution|"
                     r"[A-Za-z]:\\Users\\[A-Za-z0-9]|/Users/[A-Za-z0-9][^/\s]*/|/home/[a-z][a-z0-9_-]*/|~/git/[A-Za-z0-9]")
# A placeholder such as C:\Users\<name> or ~/git/<repo> is fine.
SELF = ".github/scripts/check_conventions.py"
# Published commits whose subject breaks a rule; history is not rewritten for them. One "<full sha> <reason>" a line.
ALLOW = Path(".github/conventions-allow.txt")


def allowed() -> set[str]:
    try:
        lines = ALLOW.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.split()[0] for ln in lines if ln.strip() and not ln.startswith("#")}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def subject_problem(s: str) -> str | None:
    if not SUBJECT.match(s):
        return f"not '<type>(<scope>): <summary>' with type in {TYPES}"
    if len(s) > MAX:
        return f"longer than {MAX} characters ({len(s)})"
    if s.endswith("."):
        return "ends with a period"
    return None


def main(argv: list[str]) -> int:
    errors: list[str] = []
    if len(argv) == 2:
        base, head = argv
        try:
            log = git("log", "--no-merges", "--format=%H%x00%s%x00%B%x01", f"{base}..{head}")
        except subprocess.CalledProcessError:              # a force-push: the old head is gone
            print(f"::warning::{base[:7]}..{head[:7]} not in this clone; commit subjects not checked")
            log = ""
        for line in log.split("\x01"):
            if not line.strip():
                continue
            sha, subject, body = line.strip("\n").split("\x00", 2)
            if (p := subject_problem(subject)) and sha not in allowed():
                errors.append(f"commit {sha[:7]} '{subject}': {p}")
            if (m := PRIVATE.search(body)):
                errors.append(f"commit {sha[:7]}: non-public link or path '{m.group(0)}'")
    title, body = os.environ.get("PR_TITLE", ""), os.environ.get("PR_BODY", "")
    if title and (p := subject_problem(re.sub(r" \(#\d+\)$", "", title))):
        errors.append(f"PR title '{title}': {p}")
    if (m := PRIVATE.search(title + "\n" + body)):
        errors.append(f"PR text: non-public link or path '{m.group(0)}'")
    for path in git("ls-files").splitlines():
        if path == SELF or path.startswith("third_party/"):
            continue
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if (m := PRIVATE.search(line)):
                errors.append(f"{path}:{n}: non-public link or path '{m.group(0)}'")
    for e in errors:
        print(f"::error::{e}")
    print("Conventions: ok" if not errors else f"Conventions: {len(errors)} problem(s), see CONTRIBUTING.md")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
