#!/usr/bin/env python3
"""docs/linux.md as written: runs the shell blocks of its steps 2 and 4, as the
user, from this repository's folder, then starts sv-claude in a new repository.
Run as a normal user on a machine set up with provision.sh:

    python3 -I tests/linux/docs.py

It writes the files those steps write: ~/.config/sv-claude/home,
~/.local/bin/sv-claude and ~/.local/share/sv-claude. Until bin/sv-claude.new
replaces bin/sv-claude, it installs the new one. Nothing reaches outside the
machine: the session runs one command in the box.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOC = REPO / "docs" / "linux.md"
PROJ = Path.home() / "docs-proj"


def blocks(step):
    """The bash blocks under '## <step>.' in docs/linux.md."""
    text = DOC.read_text()
    m = re.search(rf"^## {step}\. .*?(?=^## )", text, re.M | re.S)
    if not m:
        sys.exit(f"docs/linux.md has no step {step}")
    return re.findall(r"```bash\n(.*?)```", m.group(0), re.S)


def run_block(code):
    if (REPO / "bin" / "sv-claude.new").exists():
        code = code.replace("install -m 755 bin/sv-claude ~/.local/bin/", "install -m 755 bin/sv-claude.new ~/.local/bin/sv-claude")
    print("$ " + code.strip().replace("\n", "\n$ "))
    r = subprocess.run(["bash", "-euo", "pipefail", "-c", code], cwd=REPO, text=True, capture_output=True)
    if r.returncode != 0:
        sys.exit(f"FAIL  rc={r.returncode}: {(r.stdout + r.stderr).strip()[-500:]}")


def main():
    for step in (2, 4):
        for code in blocks(step):
            run_block(code)
    shutil.rmtree(PROJ, ignore_errors=True)
    PROJ.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(PROJ), *args], check=True)
    (PROJ / "hello.txt").write_text("hello from the docs test\n")
    subprocess.run(["git", "-C", str(PROJ), "add", "."], check=True)
    subprocess.run(["git", "-C", str(PROJ), "commit", "-q", "-m", "first"], check=True)
    env = dict(os.environ, PATH=f"{Path.home() / '.local/bin'}:{os.environ['PATH']}")
    r = subprocess.run(["sv-claude", "shell", "sh", "-c", "cat hello.txt; ls -A ~/.claude/rules"], cwd=PROJ, env=env,
                       text=True, capture_output=True, timeout=300)
    out = r.stdout + r.stderr
    ok = r.returncode == 0 and "hello from the docs test" in out and "box.md" in out
    print(("PASS" if ok else "FAIL") + "  sv-claude, installed as docs/linux.md says, starts the box on a new repository")
    if not ok:
        print(out[-1500:])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
