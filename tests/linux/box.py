#!/usr/bin/env python3
"""The sv-claude box on Linux, end to end: sv-claude.new starts the real box on a
test project, and the checks look at it from inside and outside. Run as a normal
user on a machine set up with provision.sh, after `spike.sh prepare` as root
(the network fixtures and the planted /etc secret):

    python3 -I tests/linux/box.py

Everything happens under ~/svbt (settings, state, the project), except the
Podman volumes, which are the real ones: sv-claude-home and the project's copy.
Nothing reaches outside the machine.
"""
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# bin/sv-claude.new while one waits for review, else bin/sv-claude.
NEW = REPO / "bin" / "sv-claude.new"
SCRIPT = os.environ.get("SV_CLAUDE_SCRIPT", str(NEW if NEW.exists() else REPO / "bin" / "sv-claude"))
T = Path.home() / "svbt"
PROJ = T / "proj"
# The box's launcher: linux/sv_claude_box.py.new while one waits for review.
LIB = T / "lib"
ENV = dict(os.environ, XDG_CONFIG_HOME=str(T / "config"), XDG_STATE_HOME=str(T / "state"),
           SV_CLAUDE_LIB=str(LIB), SV_CLAUDE_INTERVAL="1",
           SV_CLAUDE_MARKETPLACE=str(T / "marketplace"))
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  | ' + detail if detail and not ok else ''}")


def info(name, detail):
    print(f"INFO  {name}: {detail}")


def sh(*args, **kw):
    return subprocess.run(list(args), text=True, capture_output=True, **kw)


def svc(*args, timeout=600):
    return subprocess.run(["bash", SCRIPT, *args], cwd=PROJ, env=ENV, text=True, capture_output=True, timeout=timeout)


def setup():
    shutil.rmtree(T, ignore_errors=True)
    seed = T / "config" / "sv-claude" / "home" / ".claude"
    (seed / "rules").mkdir(parents=True)
    lines = [l for l in (REPO / "settings.jsonc").read_text().splitlines() if not re.match(r"\s*//", l)]
    (seed / "settings.json").write_text("\n".join(lines) + "\n")
    for rule in (REPO / "rules").glob("*.md"):
        shutil.copy(rule, seed / "rules")
    LIB.mkdir(parents=True)
    box = REPO / "linux" / "sv_claude_box.py.new"
    shutil.copy(box if box.exists() else REPO / "linux" / "sv_claude_box.py", LIB / "sv_claude_box.py")
    shutil.copy(REPO / "linux" / "seccomp_profile.py", LIB)
    # The marketplace as docs/linux.md installs it.
    (T / "marketplace").mkdir()
    shutil.copytree(REPO / ".claude-plugin", T / "marketplace" / ".claude-plugin")
    shutil.copytree(REPO / "plugins", T / "marketplace" / "plugins")
    PROJ.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
        sh("git", "-C", str(PROJ), *args)
    (PROJ / "a.txt").write_text("from-host\n")
    (PROJ / ".env").write_text("SECRET=never-in-the-box\n")
    sh("git", "-C", str(PROJ), "add", "a.txt")
    sh("git", "-C", str(PROJ), "commit", "-q", "-m", "first")


INSIDE = r"""
set -u
row() { printf '%s|%s\n' "$1" "$2"; }
row uid "$(id -u)"
row home-list "$(ls -A /home | tr '\n' ' ')"
row host-home "$(ls -d /home/*/ 2>&1 | tr '\n' ' ')"
row copy-file "$(cat a.txt 2>&1)"
row copy-env "$(cat .env 2>&1 | head -1)"
row copy-git "$(git log --oneline 2>&1 | head -1)"
row etc-secret "$(cat /etc/sv-spike-secret.conf 2>&1)"
row etc-count "$(ls -A /etc | wc -l)"
row managed "$(cat /etc/claude-code/managed-settings.d/zz-sv-claude-box.json 2>&1 | tr -d ' \n' | cut -c1-80)"
row pins "$(cat /run/sv-claude/pins.json 2>&1 | tr -d ' \n' | cut -c1-60)"
row settings "$(test -s ~/.claude/settings.json && echo seeded)"
row home-mode "$(stat -c %a ~)"
row bwrap "$(command -v bwrap)"
row caps "$(grep CapEff /proc/self/status | tr -s '\t ' ' ')"
row nnp "$(grep NoNewPrivs /proc/self/status | tr -s '\t ' ' ')"
row vsock "$(python3 -c 'import socket; socket.socket(40, socket.SOCK_STREAM); print("allowed")' 2>&1 | tail -1)"
for t in 169.254.1.2:8001 169.254.1.2:8002 "$HOSTV4:8002" 10.99.0.1:8002 '[fd99::1]:8003' 169.254.169.254:80; do
    row "net $t" "$(curl -s -o /dev/null -w '%{http_code}' --max-time 4 "http://$t/" 2>&1)"
done
row route-out "$(ip route get 192.0.2.1 2>&1 | head -1 | cut -c1-40)"
row x11-abstract "$(python3 -c 'import socket; s = socket.socket(socket.AF_UNIX); s.connect("\0sv-spike-abstract"); print("reached")' 2>&1 | tail -1)"
row sockets "$(ls /run /tmp /var/tmp 2>&1 | tr '\n' ' ' | cut -c1-80)"
row run-secrets "$(find /run/secrets 2>&1 | head -5 | tr '\n' ' ')"
row mounts "$(findmnt -rn -o TARGET | grep -v -E '^/(proc|sys|dev)' | tr '\n' ' ' | cut -c1-600)"
echo from-box > b.txt
mkdir -p .claude/tmp/review && echo review > .claude/tmp/review/r.md
echo hook > .vscode-test 2> /dev/null
mkdir -p .vscode && echo '{"x": 1}' > .vscode/settings.json
"""


def parse(text):
    rows = {}
    for line in text.splitlines():
        if "|" in line:
            k, v = line.split("|", 1)
            rows[k] = v.strip()
    return rows


def main():
    setup()
    hostv4 = sh("ip", "-o", "-4", "route", "get", "192.0.2.1").stdout
    hostv4 = re.search(r"src ([0-9.]+)", hostv4).group(1) if "src" in hostv4 else "127.0.0.1"
    ENV["HOSTV4"] = hostv4
    t0 = time.time()
    r = svc("shell", "env", f"HOSTV4={hostv4}", "bash", "-c", INSIDE)
    info("session", f"{time.time() - t0:.1f} s, rc={r.returncode}")
    if r.returncode != 0 or "uid|" not in r.stdout:
        print(r.stdout[-2000:], r.stderr[-2000:], sep="\n")
        sys.exit(1)
    rows = parse(r.stdout)
    check("the box runs as its own user, 59999", rows.get("uid") == "59999", rows.get("uid", ""))
    check("/home holds only Claude's home folder", rows.get("home-list") == "claude", rows.get("home-list", ""))
    check("the copy has your files", rows.get("copy-file") == "from-host", rows.get("copy-file", ""))
    check("the copy has no .env", "No such file" in rows.get("copy-env", ""), rows.get("copy-env", ""))
    check("the copy has your history", "first" in rows.get("copy-git", ""), rows.get("copy-git", ""))
    check("/etc: the planted secret is out", "No such file" in rows.get("etc-secret", "") or "Permission" in rows.get("etc-secret", ""),
          rows.get("etc-secret", ""))
    info("/etc entries in the box", rows.get("etc-count", ""))
    check("the box's managed file: allowManagedDomainsOnly", "allowManagedDomainsOnly\":true" in rows.get("managed", ""), rows.get("managed", ""))
    check("the pins are in the box", "failIfUnavailable\":true" in rows.get("pins", ""), rows.get("pins", ""))
    check("your settings for the box are in its home", rows.get("settings") == "seeded")
    check("the home folder is 0700", rows.get("home-mode") == "700", rows.get("home-mode", ""))
    check("bwrap is the host's, at /run/sv-claude/bin", rows.get("bwrap") == "/run/sv-claude/bin/bwrap", rows.get("bwrap", ""))
    check("no capabilities", rows.get("caps", "").endswith("0000000000000000"), rows.get("caps", ""))
    check("no new privileges", rows.get("nnp", "").endswith("1"), rows.get("nnp", ""))
    check("AF_VSOCK refused", "PermissionError" in rows.get("vsock", "") or "not permitted" in rows.get("vsock", ""), rows.get("vsock", ""))
    for k, v in rows.items():
        if k.startswith("net "):
            check(f"unreachable: {k[4:]}", v in ("000", ""), v)
    check("a route out of the machine", "dev" in rows.get("route-out", ""), rows.get("route-out", ""))
    check("the host's abstract Unix socket unreachable", "reached" not in rows.get("x11-abstract", ""), rows.get("x11-abstract", ""))
    info("/run, /tmp, /var/tmp", rows.get("sockets", ""))
    info("/run/secrets", rows.get("run-secrets", ""))
    info("mounts", rows.get("mounts", ""))

    # The sync, from your side, after the session.
    check("Claude's new file reached your folder", (PROJ / "b.txt").exists() and (PROJ / "b.txt").read_text() == "from-box\n")
    check("Claude's review file reached your folder", (PROJ / ".claude/tmp/review/r.md").exists())
    check("Claude's .vscode didn't reach your folder", not (PROJ / ".vscode").exists())
    check("your .env stayed", (PROJ / ".env").read_text() == "SECRET=never-in-the-box\n")
    ids = [m.group(1) for d in (T / "state" / "sv-claude").iterdir() if (m := re.search(r"^proj-([0-9a-f]{8})$", d.name))]
    box = "sv-claude-" + ids[0]
    check("the box is gone after the session", sh("podman", "container", "exists", box).returncode != 0)
    check("the copy's volume stays", sh("podman", "volume", "exists", box).returncode == 0)
    mp = sh("podman", "volume", "inspect", "--format", "{{.Mountpoint}}", box).stdout.strip()
    rr = sh("cat", f"{mp}/a.txt")
    check("the copy's files, unreadable from your account", rr.returncode != 0, rr.stdout.strip())
    sh("podman", "system", "prune", "--volumes", "--force")
    kept = [v for v in (box, "sv-claude-home") if sh("podman", "volume", "exists", v).returncode == 0]
    check("the keeper runs after the session",
          sh("podman", "container", "inspect", "--format", "{{.State.Running}}", "sv-claude-keep").stdout.strip() == "true")
    check(f"podman system prune --volumes keeps both volumes (Podman {sh('podman', 'version', '--format', '{{.Client.Version}}').stdout.strip()})",
          len(kept) == 2, f"kept {kept}")

    # A lost copy: the next session starts it again from your folder, and
    # deletes nothing there.
    sh("podman", "rm", "--force", "sv-claude-keep", box.replace("sv-claude-", "sv-claude-hold-"))
    sh("podman", "volume", "rm", "--force", box)
    before = sorted(str(f.relative_to(PROJ)) for f in PROJ.rglob("*") if ".git" not in f.parts)
    r = svc("shell", "cat", "b.txt")
    after = sorted(str(f.relative_to(PROJ)) for f in PROJ.rglob("*") if ".git" not in f.parts)
    check("after the copy's volume is removed: the next session's copy has your files", "from-box" in r.stdout, (r.stdout + r.stderr)[-300:])
    check("   ...it says why", "The copy was gone" in r.stderr, r.stderr[-200:])
    check("   ...and nothing was deleted in your folder", before == after, f"{before} -> {after}")

    # Between sessions: your edit, then sv-claude sync with its own offline box.
    (PROJ / "a.txt").write_text("edited-between\n")
    t0 = time.time()
    r = svc("sync")
    info("sv-claude sync between sessions", f"{time.time() - t0:.1f} s, rc={r.returncode}: {(r.stdout + r.stderr).strip()[-200:]}")
    check("sv-claude sync works between sessions", r.returncode == 0 and "Synced." in r.stdout)
    check("its box is gone afterwards", sh("podman", "container", "exists", box + "-sync").returncode != 0)
    r = svc("shell", "cat", "a.txt")
    check("the next session sees your edit", "edited-between" in r.stdout, (r.stdout + r.stderr)[-300:])

    # Claude Code in an offline box, without a login: the no-email mod loads as
    # the organisation's plugin, from the box's managed settings.
    sync_box, cid = box + "-sync", ids[0]
    st = T / "state" / "sv-claude" / f"proj-{cid}"
    penv = dict(ENV, CONTAINERS_CONF=str(T / "state" / "sv-claude" / "containers.conf"))
    r = subprocess.run(["python3", "-I", str(LIB / "sv_claude_box.py"), "start", sync_box, cid, "offline", str(st),
                        f"/work/proj-{cid}"], env=penv, text=True, capture_output=True)
    if r.returncode == 0:
        subprocess.run(["podman", "exec", "--workdir", f"/work/proj-{cid}", sync_box, "env", "-i",
                        "PATH=/run/sv-claude/bin:/usr/local/bin:/usr/bin:/bin", "HOME=/home/claude",
                        "timeout", "60", "claude", "--debug", "--settings", "/run/sv-claude/pins.json", "-p", "hi"],
                       env=penv, text=True, capture_output=True)
        log = subprocess.run(["podman", "exec", sync_box, "sh", "-c", "cat \"$(ls -t /home/claude/.claude/debug/*.txt | head -1)\""],
                             env=penv, text=True, capture_output=True).stdout
        lines = [l[:200] for l in log.splitlines() if "no-email" in l]
        check("Claude Code loads the no-email mod as the organisation's plugin", any("tier prepend" in l for l in lines),
              " / ".join(lines[-3:]) or f"no no-email line in {len(log.splitlines())} log lines")
        subprocess.run(["podman", "rm", "--force", "--time", "0", sync_box], env=penv, capture_output=True)
    else:
        check("an offline box for Claude Code starts", False, r.stderr[-300:])

    print(f"{results.count(True)} passed, {results.count(False)} failed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
