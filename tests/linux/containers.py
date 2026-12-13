#!/usr/bin/env python3
"""The Sysbox opt-in, end to end: sv-claude with SV_CLAUDE_CONTAINERS=sysbox,
the box with Docker through the root helper's socket, and Kubernetes (k3d, k0s)
through that Docker. Run as the test user, after, as root:
tests/linux/sysbox.py install, tests/linux/sysbox.py install-helper USER and
tests/linux/spike.sh prepare. Then, as root, tests/linux/sysbox.py helper-check USER.

    python3 -I tests/linux/containers.py

Under ~/svct: settings, state, the project, and the box's launcher from
linux/sv_claude_box.py.new while one waits for review. Downloads: the images
the containers pull.
"""
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NEW = REPO / "bin" / "sv-claude.new"
SCRIPT = os.environ.get("SV_CLAUDE_SCRIPT", str(NEW if NEW.exists() else REPO / "bin" / "sv-claude"))
T = Path.home() / "svct"
PROJ = T / "proj"
LIB = T / "lib"
ENV = dict(os.environ, XDG_CONFIG_HOME=str(T / "config"), XDG_STATE_HOME=str(T / "state"), SV_CLAUDE_LIB=str(LIB),
           SV_CLAUDE_INTERVAL="1", SV_CLAUDE_MARKETPLACE=str(T / "marketplace"), SV_CLAUDE_CONTAINERS="sysbox")
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  | ' + detail if detail and not ok else ''}", flush=True)


def info(name, detail):
    print(f"INFO  {name}: {detail}", flush=True)


def setup():
    shutil.rmtree(T, ignore_errors=True)
    seed = T / "config" / "sv-claude" / "home" / ".claude"
    (seed / "rules").mkdir(parents=True)
    lines = [l for l in (REPO / "settings.jsonc").read_text().splitlines() if not re.match(r"\s*//", l)]
    (seed / "settings.json").write_text("\n".join(lines) + "\n")
    LIB.mkdir(parents=True)
    box = REPO / "linux" / "sv_claude_box.py.new"
    shutil.copy(box if box.exists() else REPO / "linux" / "sv_claude_box.py", LIB / "sv_claude_box.py")
    shutil.copy(REPO / "linux" / "seccomp_profile.py", LIB)
    (T / "marketplace").mkdir()
    shutil.copytree(REPO / ".claude-plugin", T / "marketplace" / ".claude-plugin")
    shutil.copytree(REPO / "plugins", T / "marketplace" / "plugins")
    PROJ.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(PROJ), *args], check=True)
    (PROJ / "a.txt").write_text("from-host\n")
    subprocess.run(["git", "-C", str(PROJ), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(PROJ), "commit", "-q", "-m", "first"], check=True)


INSIDE = r"""
row() { printf '%s|%s\n' "$1" "$(echo "$2" | tr '\n' ' ' | cut -c1-300)"; }
A=docker.io/library/alpine:3.22
row docker-host "$DOCKER_HOST"
row docker-version "$(docker version --format '{{.Server.Version}}' 2>&1)"
row run "$(docker run --rm $A echo run-ok 2>&1 | tail -1)"
row build "$(printf 'FROM docker.io/library/alpine:3.22\nRUN adduser -D u && echo built > /b\n' | docker build -q -t t - > /dev/null 2>&1 && docker run --rm t cat /b 2>&1)"
row net-host "$(docker run --rm $A wget -q -O- -T 4 http://$HOSTV4:8002/ 2>&1 | tail -1)"
row net-meta "$(docker run --rm $A wget -q -O- -T 4 http://169.254.169.254/ 2>&1 | tail -1)"
row bind-copy "$(docker run --rm -v "$PWD":/src $A ls -A /src 2>&1 | tr '\n' ' ')"
# k3d: k3s nodes created through the Docker API; kubectl through docker exec.
t0=$(date +%s)
k3d cluster create t --no-lb --k3s-arg '--disable=traefik@server:0' --wait --timeout 300s > /dev/null 2>&1
K="docker exec k3d-t-server-0 kubectl"
for i in $(seq 1 30); do $K run hello --image=docker.io/library/busybox:1.37 --restart=Never -- echo hello-from-pod > /dev/null 2>&1 && break; sleep 5; done
for i in $(seq 1 40); do p=$($K get pod hello -o jsonpath='{.status.phase}' 2>/dev/null); [ "$p" = Succeeded ] && break; sleep 5; done
row k3d "$($K logs hello 2>&1) in $(( $(date +%s) - t0 )) s"
k3d cluster delete t > /dev/null 2>&1
# k0s as a container of the inner Docker.
t0=$(date +%s)
docker run -d --privileged --name k0s --hostname k0s -v /var/lib/k0s docker.io/k0sproject/k0s:v1.37.4-k0s.0 \
    k0s controller --enable-worker --no-taints --ignore-pre-flight-checks > /dev/null 2>&1
K="docker exec k0s k0s kubectl"
for i in $(seq 1 40); do $K get nodes --no-headers 2>/dev/null | grep -q " Ready" && break; sleep 5; done
for i in $(seq 1 30); do $K run hello --image=docker.io/library/busybox:1.37 --restart=Never -- echo hello-from-pod > /dev/null 2>&1 && break; sleep 5; done
for i in $(seq 1 40); do p=$($K get pod hello -o jsonpath='{.status.phase}' 2>/dev/null); [ "$p" = Succeeded ] && break; sleep 5; done
# k0s reaches the kubelet through its konnectivity agent, ready some seconds after the node.
for i in $(seq 1 24); do l=$($K logs hello 2>&1); case "$l" in *hello-from-pod*) break ;; esac; sleep 5; done
row k0s "$l in $(( $(date +%s) - t0 )) s"
docker rm -f k0s > /dev/null 2>&1
echo from-box > b.txt
"""


def main():
    setup()
    hostv4 = subprocess.run(["ip", "-o", "-4", "route", "get", "192.0.2.1"], text=True, capture_output=True).stdout
    hostv4 = re.search(r"src ([0-9.]+)", hostv4).group(1)
    t0 = time.time()
    r = subprocess.run(["bash", SCRIPT, "shell", "env", f"HOSTV4={hostv4}", "bash", "-c", INSIDE], cwd=PROJ, env=ENV,
                       text=True, capture_output=True, timeout=1800)
    info("session", f"{time.time() - t0:.0f} s, rc={r.returncode}")
    rows = {k: v.strip() for k, v in (l.split("|", 1) for l in r.stdout.splitlines() if "|" in l)}
    if "docker-host" not in rows:
        print(r.stdout[-1500:], r.stderr[-1500:], sep="\n")
        sys.exit(1)
    check("DOCKER_HOST in the box is the socket", rows.get("docker-host") == "unix:///run/sv-claude/docker.sock", rows.get("docker-host", ""))
    check("Docker answers through it", re.match(r"\d+\.", rows.get("docker-version", "")) is not None, rows.get("docker-version", ""))
    check("docker run", rows.get("run") == "run-ok", rows.get("run", ""))
    check("docker build, with a user switch", rows.get("build") == "built", rows.get("build", ""))
    check(f"a container can't reach the host ({hostv4}:8002)", "spike" not in rows.get("net-host", ""), rows.get("net-host", ""))
    check("a container can't reach 169.254.169.254", "spike" not in rows.get("net-meta", ""), rows.get("net-meta", ""))
    info("the copy bind-mounted into a container (v1: empty, not shared)", rows.get("bind-copy", "") or "empty")
    check("k3d: a cluster, a pod runs", "hello-from-pod" in rows.get("k3d", ""), rows.get("k3d", ""))
    check("k0s: a cluster, a pod runs", "hello-from-pod" in rows.get("k0s", ""), rows.get("k0s", ""))
    check("the sync still works: Claude's file reached your folder", (PROJ / "b.txt").exists())
    print(f"{results.count(True)} passed, {results.count(False)} failed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
