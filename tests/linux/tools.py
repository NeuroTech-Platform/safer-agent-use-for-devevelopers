#!/usr/bin/env python3
"""Toolchains in the box, against the same tools on the host: whatever works
on the host must work in the box. Run as a normal user after tests/linux/docs.py,
which installs sv-claude and creates ~/docs-proj:

    python3 -I tests/linux/tools.py

A tool missing on the host is skipped. Nothing reaches outside the machine.
"""
import os
import subprocess
import sys
from pathlib import Path

PROJ = Path.home() / "docs-proj"
TOOLS = [
    ("C compiler", 'printf "int main(void){return 0;}" > t.c && cc t.c -o t && ./t && echo ok'),
    ("C++ compiler", "echo '#include <iostream>' > t.cc && echo 'int main(){std::cout<<\"ok\"<<std::endl;}' >> t.cc && c++ t.cc -o tx && ./tx"),
    ("make", 'printf "all:\\n\\t@echo ok\\n" > Makefile.t && make -s -f Makefile.t'),
    ("Java", 'printf "class T{public static void main(String[] a){System.out.println(\\"ok\\");}}" > T.java && java T.java'),
    ("R", 'Rscript -e "cat(\\"ok\\\\n\\")"'),
    ("environment modules", 'bash -lc "module avail > /dev/null 2>&1 && module load null 2>&1 && echo ok"'),
    ("Python venv and pip", 'python3 -m venv .venv-t && .venv-t/bin/pip --version > /dev/null && echo ok'),
    ("git", 'git --version > /dev/null && echo ok'),
    ("CA certificates", "python3 -c 'import os, ssl; p = ssl.get_default_verify_paths(); print(\"ok\" if (p.cafile and os.path.exists(p.cafile)) or (p.capath and os.listdir(p.capath)) else \"none\")'"),
    ("time zone and locale", 'date +%Z > /dev/null && locale > /dev/null 2>&1 && echo ok'),
]


def main():
    env = dict(os.environ, PATH=f"{Path.home() / '.local/bin'}:{os.environ['PATH']}")
    host_dir = Path.home() / "tools-host"
    host_dir.mkdir(exist_ok=True)
    ok_all = True
    for name, cmd in TOOLS:
        host = subprocess.run(["bash", "-c", cmd], cwd=host_dir, text=True, capture_output=True)
        if host.returncode != 0 or "ok" not in host.stdout:
            print(f"SKIP  {name}: not on the host")
            continue
        box = subprocess.run(["sv-claude", "shell", "bash", "-c", f"mkdir -p .tools && cd .tools && {cmd}"],
                             cwd=PROJ, env=env, text=True, capture_output=True, timeout=600)
        ok = box.returncode == 0 and "ok" in box.stdout.split("Synced.")[0]
        ok_all &= ok
        detail = "" if ok else "  | " + " ".join((box.stdout + box.stderr).split())[-300:]
        print(f"{'PASS' if ok else 'FAIL'}  {name}{detail}")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
