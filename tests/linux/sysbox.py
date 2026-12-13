#!/usr/bin/env python3
"""Sysbox as an opt-in fallback for containers where there is no KVM: does it
install, and do Docker, k3s and k0s run inside a Sysbox container? Run as root
on a test machine; it installs root daemons (containerd, dockerd, sysbox-mgr,
sysbox-fs) and may add an AppArmor rule. Not for your workstation.

    python3 -I tests/linux/sysbox.py install   Docker from the distribution, Sysbox 0.7.2
    python3 -I tests/linux/sysbox.py check [STAGE...]   docker, k3s, k0s (as services of the Sysbox container),
                                                   k0s-docker, k3d (through the inner Docker, as the box would)
    python3 -I tests/linux/sysbox.py install-helper USER   sv-claude's root helper, USER's sudoers rule, k3d
    python3 -I tests/linux/sysbox.py helper-check USER     after tests/linux/containers.py: the helper's socket

Downloads: Sysbox from GitHub (SHA-256 checked), the system-container image from
Docker Hub, k3s and k0s from their GitHub releases (SHA-256 checked), and the
images they pull.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

SYSBOX = "0.7.2"
SYSBOX_SHA = {
    "amd64": "50cde0e1124c2f028792ca66ab6b3949730ec38768dca1ef93d669802275ddd9",
    "arm64": "b565c1ae4fbd4df4892e771edf121e4308db5b4699402b45768d00cda52ea2e9",
}
IMAGE = "nestybox/ubuntu-noble-systemd-docker"
APPARMOR_LOCAL = Path("/etc/apparmor.d/local/fusermount3")
APPARMOR_RULE = """# Sysbox: sysbox-fs mounts its FUSE file system for each container here.
mount fstype=fuse* -> /var/lib/sysboxfs/**,
umount /var/lib/sysboxfs/**,
"""
ARCH = {"x86_64": "amd64", "aarch64": "arm64"}[os.uname().machine]


def sh(cmd, check=True, **kw):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), text=True, capture_output=True, **kw)
    if check and r.returncode != 0:
        sys.exit(f"FAIL  {cmd if isinstance(cmd, str) else ' '.join(cmd)}: {(r.stdout + r.stderr).strip()[-600:]}")
    return r


def row(name, ok, detail=""):
    tag = {True: "PASS", False: "FAIL", None: "INFO"}[ok]
    print(f"{tag}  {name}{': ' + detail if detail else ''}", flush=True)


def family():
    text = Path("/etc/os-release").read_text()
    ids = " ".join(re.findall(r'^(?:ID|ID_LIKE)="?([^"\n]*)', text, re.M))
    return "rpm" if "fedora" in ids else "deb"


def fetch(url, dest):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "sv-claude-tests"}), timeout=300) as r:
        Path(dest).write_bytes(r.read())


def sha256(path):
    return sh(["sha256sum", str(path)]).stdout.split()[0]


def install():
    if os.getuid() != 0:
        sys.exit("Run as root.")
    tmp = Path(tempfile.mkdtemp())
    deb = tmp / f"sysbox-ce_{SYSBOX}.linux_{ARCH}.deb"
    fetch(f"https://github.com/nestybox/sysbox/releases/download/v{SYSBOX}/{deb.name}", deb)
    if sha256(deb) != SYSBOX_SHA[ARCH]:
        sys.exit("FAIL  the Sysbox package doesn't match its published SHA-256")
    row("Sysbox package checked", True, f"{SYSBOX}, {ARCH}")
    if family() == "deb":
        sh("DEBIAN_FRONTEND=noninteractive apt-get install --yes -qq docker.io jq fuse3 rsync iptables")
        # Debian 13 ships the docker command separately; Sysbox's install script needs it.
        sh("command -v docker > /dev/null || DEBIAN_FRONTEND=noninteractive apt-get install --yes -qq docker-cli")
        sh(f"DEBIAN_FRONTEND=noninteractive apt-get install --yes -qq {deb}")
    else:
        # No package for Fedora: the .deb's files and the steps of its install script.
        sh("dnf install --assumeyes --quiet moby-engine jq fuse3 rsync iptables binutils tar zstd")
        sh(f"cd {tmp} && ar x {deb.name} && mkdir root && tar -xf data.tar.* -C root")
        for d in ("usr/bin", "lib/systemd/system", "lib/sysctl.d"):
            dst = Path("/usr") / d.removeprefix("usr/") if d.startswith("usr/") else Path("/usr") / d
            dst.mkdir(parents=True, exist_ok=True)
            for f in (tmp / "root" / d).iterdir():
                shutil.copy2(f, dst / f.name)
        # Files copied from a temporary folder keep its SELinux label, which systemd may not run.
        sh("restorecon -R /usr/bin/sysbox-runc /usr/bin/sysbox-mgr /usr/bin/sysbox-fs /usr/lib/systemd/system /usr/lib/sysctl.d")
        sh("id sysbox > /dev/null 2>&1 || useradd --system --shell /bin/false sysbox")
        if "sysbox:" not in Path("/etc/subuid").read_text():
            sh("usermod --add-subuids 300000-1300000 --add-subgids 300000-1300000 sysbox")
        sh("sysctl --system > /dev/null")
        cfg = Path("/etc/docker/daemon.json")
        data = json.loads(cfg.read_text()) if cfg.exists() and cfg.read_text().strip() else {}
        data.setdefault("runtimes", {})["sysbox-runc"] = {"path": "/usr/bin/sysbox-runc"}
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(data, indent=2) + "\n")
        sh("systemctl daemon-reload && systemctl enable --now sysbox.service sysbox-mgr.service sysbox-fs.service")
        sh("systemctl enable --now docker && systemctl restart docker")
    states = sh("systemctl is-active sysbox sysbox-mgr sysbox-fs docker", check=False).stdout.split()
    row("Sysbox and Docker running", states == ["active"] * 4, " ".join(states))
    users = sh("ps -o user=,comm= -C sysbox-mgr,sysbox-fs,dockerd,containerd", check=False).stdout.split("\n")
    row("daemons and their users", None, "; ".join(" ".join(u.split()) for u in users if u.strip()))
    if Path("/sys/fs/selinux/enforce").exists():
        row("SELinux", None, "enforcing" if Path("/sys/fs/selinux/enforce").read_text().strip() == "1" else "permissive")


def start(name):
    """A Sysbox container with systemd and Docker inside, running. On a fusermount3
    AppArmor denial, adds the local rule once and tries again."""
    sh(f"docker rm --force {name} > /dev/null 2>&1", check=False)
    for attempt in (1, 2):
        r = sh(f"docker run --runtime=sysbox-runc --detach --name {name} --hostname {name} {IMAGE}", check=False)
        ok = False
        for _ in range(40):
            time.sleep(3)
            if sh(f"docker exec {name} docker info > /dev/null 2>&1", check=False).returncode == 0:
                ok = True
                break
            if sh(f"docker inspect --format '{{{{.State.Running}}}}' {name}", check=False).stdout.strip() != "true":
                break
        if ok:
            return True
        denied = "fusermount3" in sh("journalctl -k --no-pager --since -5min | grep -i 'apparmor=\"DENIED\"'", check=False).stdout
        if attempt == 1 and denied and (not APPARMOR_LOCAL.exists() or APPARMOR_RULE not in APPARMOR_LOCAL.read_text()):
            APPARMOR_LOCAL.parent.mkdir(parents=True, exist_ok=True)
            with APPARMOR_LOCAL.open("a") as f:
                f.write(APPARMOR_RULE)
            sh("apparmor_parser -r /etc/apparmor.d/fusermount3")
            row("AppArmor's fusermount3 profile refused Sysbox's mount", None, f"added a local rule in {APPARMOR_LOCAL}")
            sh(f"docker rm --force {name} > /dev/null 2>&1", check=False)
            continue
        logs = sh(f"journalctl -u sysbox-fs -u sysbox-mgr --no-pager --since -5min | grep -i -E 'error|fail' | tail -3", check=False).stdout
        row(f"Sysbox container {name} starts", False, (r.stderr.strip() + " " + logs.strip())[-500:])
        return False
    return False


def inside(name, cmd, timeout=900):
    return subprocess.run(["docker", "exec", name, "bash", "-c", cmd], text=True, capture_output=True, timeout=timeout)


def wait_pod(name, kubectl):
    """A node Ready, then a pod that prints and exits."""
    for _ in range(60):
        r = inside(name, f"{kubectl} get nodes --no-headers 2>/dev/null")
        if " Ready" in r.stdout:
            break
        time.sleep(5)
    else:
        return False, "node not Ready: " + inside(name, f"{kubectl} get nodes 2>&1; {kubectl} -n kube-system get pods 2>&1").stdout[-400:]
    # Right after the start, creating a pod fails until the default service account exists.
    for _ in range(24):
        if inside(name, f"{kubectl} run hello --image=docker.io/library/busybox:1.37 --restart=Never -- echo hello-from-pod").returncode == 0:
            break
        time.sleep(5)
    for _ in range(60):
        r = inside(name, f"{kubectl} get pod hello -o jsonpath='{{.status.phase}}' 2>/dev/null")
        if r.stdout in ("Succeeded", "Failed"):
            break
        time.sleep(5)
    logs = inside(name, f"{kubectl} logs hello 2>&1").stdout.strip()
    # The cluster's own pods (DNS, metrics) settle once the network plugin runs.
    for _ in range(36):
        bad = inside(name, f"{kubectl} -n kube-system get pods --no-headers 2>/dev/null").stdout.split("\n")
        bad = [" ".join(l.split()[:3]) for l in bad if l.strip() and l.split()[2] not in ("Running", "Completed")]
        if not bad:
            break
        time.sleep(5)
    return "hello-from-pod" in logs and not bad, f"{r.stdout}: {logs[-200:]}" + (f"; kube-system not running: {bad}" if bad else "")


def check(stages):
    if os.getuid() != 0:
        sys.exit("Run as root.")
    stages = stages or ["docker", "k3s", "k0s"]
    kernel = os.uname().release
    row("system", None, Path("/etc/os-release").read_text().split("PRETTY_NAME=")[1].split("\n")[0].strip('"') + f", kernel {kernel}")

    # Docker inside.
    if "docker" in stages and not start("sb-docker"):
        return
    if "docker" in stages:
        docker_checks()
    if "k3s" in stages:
        k3s_check()
    if "k0s" in stages:
        k0s_check()
    # Kubernetes as containers of the inner Docker: what Claude, holding only the
    # inner Docker's socket, can reach with docker exec.
    # A plain rancher/k3s container fails here: its kubelet can't create its cgroups
    # ("invalid state", cgroup v2 nesting). k3d's entrypoint handles that.
    if "k0s-docker" in stages:
        inner_k8s("k0s-docker", "docker run -d --privileged --name k0s --hostname k0s -v /var/lib/k0s docker.io/k0sproject/k0s:v1.37.4-k0s.0 "
                  "k0s controller --enable-worker --no-taints --ignore-pre-flight-checks",
                  "docker exec k0s k0s kubectl")
    if "k3d" in stages:
        inner_k8s("k3d", f"""set -e; cd /tmp
v=$(curl -fsSL https://api.github.com/repos/k3d-io/k3d/releases/latest | sed -n 's/.*"tag_name": *"\\([^"]*\\)".*/\\1/p')
curl -fsSLo k3d https://github.com/k3d-io/k3d/releases/download/$v/k3d-linux-{ARCH}
h=$(curl -fsSL https://github.com/k3d-io/k3d/releases/download/$v/checksums.txt | awk -v f="k3d-linux-{ARCH}" '$2 == f || $2 == "*" f || $2 == "_dist/" f {{ print $1 }}')
[ -n "$h" ] && echo "$h  k3d" | sha256sum --check
install -m 755 k3d /usr/local/bin/k3d
k3d cluster create t --no-lb --k3s-arg '--disable=traefik@server:0' --wait --timeout 300s""",
                  "docker exec k3d-t-server-0 kubectl")


def inner_k8s(stage, setup, kubectl):
    """Kubernetes started through the inner Docker, then a node Ready and a pod."""
    name = "sb-" + stage
    if not start(name):
        return
    t0 = time.time()
    r = inside(name, setup, timeout=900)
    if r.returncode != 0:
        row(f"{stage} in a Sysbox container: start", False, (r.stdout + r.stderr).strip()[-500:])
    else:
        ok, detail = wait_pod(name, kubectl)
        if not ok:
            first = kubectl.split()[2]
            detail += " | " + inside(name, f"docker logs {first} 2>&1 | grep -i -E 'error|fatal|fail' | tail -4").stdout.strip()[-500:]
        row(f"{stage} in a Sysbox container, through the inner Docker: node Ready, pod runs ({time.time() - t0:.0f} s)", ok, detail)
    sh(f"docker rm --force {name} > /dev/null", check=False)


def docker_checks():
    r = inside("sb-docker", "cat /proc/self/uid_map; docker info --format '{{.ServerVersion}}'")
    row("Sysbox container with Docker inside", True, " ".join(r.stdout.split()))
    host_uid = sh("docker top sb-docker -eo user,pid,comm", check=False).stdout.split("\n")[1:3]
    row("its processes on the host run as", None, " | ".join(" ".join(l.split()) for l in host_uid if l.strip()))
    r = inside("sb-docker", "docker run --rm docker.io/library/alpine:3.22 echo run-ok && printf 'FROM docker.io/library/alpine:3.22\\nRUN adduser -D u && echo built > /b\\n' | docker build -q -t t - > /dev/null && docker run --rm t cat /b")
    row("docker run and docker build inside", "run-ok" in r.stdout and "built" in r.stdout, (r.stdout + r.stderr).strip()[-300:])
    r = inside("sb-docker", "docker run --rm --privileged docker.io/library/alpine:3.22 sh -c 'mount -t tmpfs t /mnt && echo priv-ok'")
    row("a --privileged container inside (privileged in the Sysbox container only)", None, (r.stdout + r.stderr).strip()[-200:])
    r = inside("sb-docker", "ls -A /home; ls /var/lib/docker > /dev/null && echo own-docker-root")
    row("what the Sysbox container sees of the host (/home holds the image's users)", None, " ".join(r.stdout.split()))
    sh("docker rm --force sb-docker > /dev/null", check=False)


def k3s_check():
    if start("sb-k3s"):
        t0 = time.time()
        r = inside("sb-k3s", "curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC='--disable=traefik' sh - 2>&1 | tail -3", timeout=900)
        ok, detail = wait_pod("sb-k3s", "k3s kubectl")
        row(f"k3s in a Sysbox container: node Ready, pod runs ({time.time() - t0:.0f} s)", ok, detail if not ok else
            inside("sb-k3s", "k3s --version | head -1").stdout.strip())
        sh("docker rm --force sb-k3s > /dev/null", check=False)


def k0s_check():
    if start("sb-k0s"):
        t0 = time.time()
        r = inside("sb-k0s", f"""set -e; cd /tmp
v=$(curl -fsSL https://api.github.com/repos/k0sproject/k0s/releases/latest | sed -n 's/.*"tag_name": *"\\([^"]*\\)".*/\\1/p')
curl -fsSLo k0s https://github.com/k0sproject/k0s/releases/download/$v/k0s-$v-{ARCH}
h=$(curl -fsSL https://github.com/k0sproject/k0s/releases/download/$v/sha256sums.txt | awk -v f="k0s-$v-{ARCH}" '$2 == f || $2 == "*" f {{ print $1 }}')
[ -n "$h" ] && echo "$h  k0s" | sha256sum --check
install -m 755 k0s /usr/local/bin/k0s
# Its pre-flight checks load an eBPF device filter, which a user namespace refuses.
k0s install controller --single --ignore-pre-flight-checks && k0s start && echo "k0s $v started" """, timeout=900)
        if r.returncode != 0:
            row("k0s in a Sysbox container: install", False, (r.stdout + r.stderr).strip()[-400:])
        else:
            ok, detail = wait_pod("sb-k0s", "k0s kubectl")
            row(f"k0s in a Sysbox container: node Ready, pod runs ({time.time() - t0:.0f} s)", ok,
                detail if not ok else r.stdout.strip().splitlines()[-1])
        sh("docker rm --force sb-k0s > /dev/null", check=False)


REPO = Path(__file__).resolve().parents[2]
HELPER = Path("/usr/local/libexec/sv-claude-sysbox")


def install_helper(user):
    """sv-claude's root helper and the sudoers rule for USER, as docs/linux.md
    says, plus k3d in /usr/local/bin, which the box sees."""
    if os.getuid() != 0:
        sys.exit("Run as root.")
    HELPER.parent.mkdir(parents=True, exist_ok=True)
    sh(["install", "-o", "root", "-g", "root", "-m", "755", str(REPO / "linux" / "sv_claude_sysbox.py"), str(HELPER)])
    rule = Path("/etc/sudoers.d/sv-claude-sysbox")
    tmp = rule.with_suffix(".tmp")
    tmp.write_text(f"{user} ALL=(root) NOPASSWD: {HELPER}\n")
    os.chmod(tmp, 0o440)
    sh(["visudo", "-cf", str(tmp)])
    os.replace(tmp, rule)
    row("helper and sudoers rule installed", True, f"{HELPER}, {rule}")
    v = json.load(urllib.request.urlopen(urllib.request.Request(
        "https://api.github.com/repos/k3d-io/k3d/releases/latest", headers={"User-Agent": "sv-claude-tests"}), timeout=60))["tag_name"]
    tmpd = Path(tempfile.mkdtemp())
    fetch(f"https://github.com/k3d-io/k3d/releases/download/{v}/k3d-linux-{ARCH}", tmpd / "k3d")
    sums = urllib.request.urlopen(urllib.request.Request(
        f"https://github.com/k3d-io/k3d/releases/download/{v}/checksums.txt", headers={"User-Agent": "sv-claude-tests"}), timeout=60).read().decode()
    want = next((l.split()[0] for l in sums.splitlines() if l.split()[-1].lstrip("*").endswith(f"k3d-linux-{ARCH}")), "")
    if sha256(tmpd / "k3d") != want:
        sys.exit("FAIL  k3d doesn't match its published SHA-256")
    sh(["install", "-o", "root", "-g", "root", "-m", "755", str(tmpd / "k3d"), "/usr/local/bin/k3d"])
    row("k3d installed in /usr/local/bin", True, v)


def helper_check(user):
    """What the helper left on the host after a session: the socket's owner and
    mode, another user refused, and a link planted in the shared folder refused."""
    if os.getuid() != 0:
        sys.exit("Run as root.")
    import pwd
    pw = pwd.getpwnam(user)
    start = int(next(l.split(":")[1] for l in Path("/etc/subuid").read_text().splitlines() if l.split(":")[0] == user))
    socks = sorted((Path("/run/sv-claude-sysbox") / str(pw.pw_uid)).glob("*.sock"))
    if not socks:
        row("the helper's socket exists", False, "none under /run/sv-claude-sysbox")
        return
    sock = socks[0]
    hsh = sock.stem
    name = f"sv-claude-sysbox-{pw.pw_uid}-{hsh}"
    state = sh(f"docker inspect --format '{{{{.State.Status}}}}' {name}", check=False).stdout.strip()
    row("after the session, the Sysbox container", state in ("exited", "stopped"), state or "missing")
    # Start it as the user would, then look at the socket.
    r = subprocess.run(["sudo", "-n", "-u", user, "sudo", "-n", str(HELPER), "start", hsh], text=True, capture_output=True)
    row("the helper starts it again, through sudo, as the user", r.returncode == 0, (r.stdout + r.stderr).strip()[-300:])
    st = os.stat(sock)
    row("the socket belongs to the box's user only (mode 0600)",
        st.st_uid == start + 59999 and (st.st_mode & 0o777) == 0o600, f"uid {st.st_uid}, mode {oct(st.st_mode & 0o777)}")
    for who in ("nobody", user):
        r = subprocess.run(["runuser", "-u", who, "--", "curl", "-sS", "-m", "5", "--unix-socket", str(sock), "http://d/version"],
                           text=True, capture_output=True)
        row(f"{who} can't use the socket from the host", r.returncode != 0 or "ApiVersion" not in r.stdout,
            (r.stdout + r.stderr).strip()[-150:])
    # A link planted in the shared folder, where the socket goes: the helper must refuse it.
    before = os.stat("/etc/hostname")
    # Planted from the host, as root: the state a container that won the race
    # between the inner Docker's start and the helper's chown would leave.
    planted = Path("/run/sv-claude-sysbox") / str(pw.pw_uid) / hsh / "docker.sock"
    planted.unlink(missing_ok=True)
    os.symlink("/etc/hostname", planted)
    r = subprocess.run([str(HELPER), "start", hsh], text=True, capture_output=True, env={"SUDO_UID": str(pw.pw_uid), "PATH": "/usr/bin:/bin"})
    after = os.stat("/etc/hostname")
    row("a link planted where the socket goes is refused, and its target untouched",
        r.returncode != 0 and (before.st_uid, before.st_mode) == (after.st_uid, after.st_mode),
        (r.stdout + r.stderr).strip()[-200:])
    planted.unlink(missing_ok=True)
    sh(f"docker exec {name} systemctl restart docker", check=False)
    subprocess.run([str(HELPER), "stop", hsh], env={"SUDO_UID": str(pw.pw_uid), "PATH": "/usr/bin:/bin"}, capture_output=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "install":
        install()
    elif cmd == "check":
        check(sys.argv[2:])
    elif cmd == "install-helper" and len(sys.argv) == 3:
        install_helper(sys.argv[2])
    elif cmd == "helper-check" and len(sys.argv) == 3:
        helper_check(sys.argv[2])
    else:
        sys.exit(__doc__.split("\n\n")[1])
