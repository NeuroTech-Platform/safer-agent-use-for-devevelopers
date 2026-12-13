#!/usr/bin/python3 -I
"""sv-claude's Sysbox helper: containers for Claude where there is no KVM. An
opt-in; read docs/linux.md, "Containers with Sysbox", before installing it.

It runs as root, through one sudoers rule, and does only this: start, stop or
remove one Sysbox container per user and folder, with Docker inside, and hand
that inner Docker's socket to the user's sv-claude box. The user names only the
folder's 8-character hash; everything else is fixed here.

    sudo /usr/local/libexec/sv-claude-sysbox start HASH [--lan block]   prints the socket's path
    sudo /usr/local/libexec/sv-claude-sysbox stop HASH                  keeps the container and its images
    sudo /usr/local/libexec/sv-claude-sysbox remove HASH                deletes them
"""
import ipaddress
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

# The system container: systemd and Docker, from Nestybox, pinned.
IMAGE = "nestybox/ubuntu-noble-systemd-docker@sha256:8b1c4409fe89bc110e1e468767074fe4403ba6bb2d1b34881fec5df8b6c2f9c3"
RUN = Path("/run/sv-claude-sysbox")
# The box's user, 59999, is the user's subordinate ID number 59999 + 1 with
# --userns=nomap (linux/sv_claude_box.py).
BOX_UID = 59999
DROPIN = """[Service]
ExecStart=
ExecStart=/usr/bin/dockerd -H fd:// -H unix:///run/sv-claude-host/docker.sock --containerd=/run/containerd/containerd.sock
"""
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}


def die(msg):
    print(f"sv-claude-sysbox: {msg}", file=sys.stderr)
    sys.exit(1)


def run(*args, check=True, **kw):
    r = subprocess.run(list(args), text=True, capture_output=True, env=ENV, **kw)
    if check and r.returncode != 0:
        die(f"{' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def caller():
    if os.geteuid() != 0:
        die("run it with sudo")
    uid = os.environ.get("SUDO_UID", "")
    if not uid.isdigit() or int(uid) == 0:
        die("run it with sudo, from your own account")
    return pwd.getpwuid(int(uid))


def sub_start(path, user):
    """The start of the user's first subordinate range, which must hold the box's ID."""
    for line in Path(path).read_text().splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[0] in (user.pw_name, str(user.pw_uid)) and parts[1].isdigit() and parts[2].isdigit():
            if int(parts[2]) <= BOX_UID + 1:
                die(f"{path}: your first range is too small for the box")
            return int(parts[1])
    die(f"{path} has no range for {user.pw_name}")


def host_addresses():
    v4, v6 = [], []
    for line in run("ip", "-o", "addr", "show").stdout.splitlines():
        m = re.search(r"\binet6? ([0-9a-f.:]+)/", line)
        if not m:
            continue
        a = ipaddress.ip_address(m.group(1))
        if a.is_loopback or (a.version == 6 and a.is_link_local):
            continue
        (v6 if a.version == 6 else v4).append(str(a))
    if not v4:
        die("no IPv4 address on this machine: refusing to start without the network table")
    return v4, v6


def network(user, lan):
    """A Docker network of the user's own, and a host-side nftables table that keeps
    it off the host's addresses, link-local and metadata addresses and multicast.
    The rules sit on the host: root in the Sysbox container could flush its own."""
    name = f"sv-claude-sysbox-{user.pw_uid}"
    bridge = f"svsb{user.pw_uid}"[:15]
    if run("docker", "network", "inspect", name, check=False).returncode != 0:
        run("docker", "network", "create", "--label", "sv-claude-sysbox=1",
            "--opt", f"com.docker.network.bridge.name={bridge}", name)
    v4, v6 = host_addresses()
    v4 += ["169.254.0.0/16", "100.100.100.200", "168.63.129.16", "224.0.0.0/4"]
    v6 += ["fe80::/10", "fd00:ec2::/32", "ff00::/8"]
    if lan == "block":
        v4 += ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"]
        v6 += ["fc00::/7"]
    table = f"sv_claude_sysbox_{user.pw_uid}"
    rules = f"""table inet {table} {{
    chain input {{
        type filter hook input priority -10; policy accept;
        iifname "{bridge}" drop
    }}
    chain forward {{
        type filter hook forward priority -10; policy accept;
        iifname "{bridge}" ip daddr {{ {", ".join(v4)} }} drop
        iifname "{bridge}" ip6 daddr {{ {", ".join(v6)} }} drop
    }}
}}
"""
    run("nft", "delete", "table", "inet", table, check=False)
    run("nft", "-f", "-", input=rules)
    return name


def open_socket(folder):
    """The inner Docker's socket, opened without following links: the folder is
    writable from inside the Sysbox container."""
    dfd = os.open(folder, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open("docker.sock", os.O_PATH | os.O_NOFOLLOW, dir_fd=dfd)
    finally:
        os.close(dfd)
    if not stat.S_ISSOCK(os.fstat(fd).st_mode):
        os.close(fd)
        die("the inner Docker's socket isn't a socket")
    return fd


def unmount(target):
    """Every bind left on TARGET by earlier sessions. os.path.ismount can't see a
    bind of a file from the same file system, so unmount until umount fails."""
    for _ in range(20):
        if run("umount", str(target), check=False).returncode != 0:
            break


def drop_socket(folder):
    """Remove the last session's socket. Its owner, the box's user, doesn't exist
    in the Sysbox container, so the inner Docker can't replace it itself.
    unlink doesn't follow a link that the container may have put there."""
    try:
        dfd = os.open(folder, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        os.unlink("docker.sock", dir_fd=dfd)
    except FileNotFoundError:
        pass
    finally:
        os.close(dfd)


def start(user, hsh, lan):
    name = f"sv-claude-sysbox-{user.pw_uid}-{hsh}"
    sub_uid = sub_start("/etc/subuid", user) + BOX_UID
    sub_gid = sub_start("/etc/subgid", user) + BOX_UID
    for d in (RUN, RUN / str(user.pw_uid)):
        d.mkdir(mode=0o711, exist_ok=True)
        os.chown(d, 0, 0)
        os.chmod(d, 0o711)
    share = RUN / str(user.pw_uid) / hsh          # bound into the Sysbox container
    target = RUN / str(user.pw_uid) / f"{hsh}.sock"  # the box binds this one
    share.mkdir(mode=0o700, exist_ok=True)
    unmount(target)
    net = network(user, lan)
    state = run("docker", "inspect", "--format", "{{.State.Running}}", name, check=False)
    if state.returncode != 0:
        run("docker", "run", "--runtime=sysbox-runc", "--detach", "--name", name, "--hostname", "sv-claude-containers",
            "--network", net, "--label", "sv-claude-sysbox=1", "--label", f"sv-claude-sysbox.uid={user.pw_uid}",
            "--restart=no", "--volume", f"{share}:/run/sv-claude-host", IMAGE)
    elif state.stdout.strip() != "true":
        drop_socket(share)
        run("docker", "start", name)
    # The inner Docker also listens on a socket in the shared folder.
    retried = False
    for _ in range(60):
        st = run("docker", "exec", name, "systemctl", "is-active", "docker", check=False).stdout.strip()
        if st == "active":
            break
        if st == "failed" and not retried:  # for instance on the last session's socket
            retried = True
            drop_socket(share)
            run("docker", "exec", name, "sh", "-c", "systemctl reset-failed docker docker.socket; systemctl start docker", check=False)
        time.sleep(2)
    else:
        die("the Docker inside the Sysbox container didn't start")
    current = run("docker", "exec", name, "cat", "/etc/systemd/system/docker.service.d/sv-claude.conf", check=False).stdout
    if current != DROPIN:
        run("docker", "exec", "-i", name, "sh", "-c",
            "mkdir -p /etc/systemd/system/docker.service.d && cat > /etc/systemd/system/docker.service.d/sv-claude.conf",
            input=DROPIN)
        run("docker", "exec", name, "systemctl", "stop", "docker")
        drop_socket(share)
        run("docker", "exec", name, "sh", "-c", "systemctl daemon-reload && systemctl start docker")
    for _ in range(60):
        try:
            fd = open_socket(share)
            break
        except FileNotFoundError:
            time.sleep(1)
    else:
        die("the inner Docker's socket didn't appear")
    # Owned by the box's user only, then bound where the container can't reach.
    try:
        os.chown(f"/proc/self/fd/{fd}", sub_uid, sub_gid)
        os.chmod(f"/proc/self/fd/{fd}", 0o600)
        # A fresh mountpoint: a root-owned file in a root-owned folder.
        target.unlink(missing_ok=True)
        target.touch(mode=0o600)
        run("mount", "--bind", f"/proc/self/fd/{fd}", str(target), pass_fds=(fd,))
    finally:
        os.close(fd)
    print(target)


def stop(user, hsh, remove):
    name = f"sv-claude-sysbox-{user.pw_uid}-{hsh}"
    target = RUN / str(user.pw_uid) / f"{hsh}.sock"
    unmount(target)
    if remove:
        run("docker", "rm", "--force", name, check=False)
        share = RUN / str(user.pw_uid) / hsh
        for p in (target, share / "docker.sock"):
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            share.rmdir()
        except OSError:
            pass
    else:
        run("docker", "stop", "--time", "10", name, check=False)


def main():
    user = caller()
    args = sys.argv[1:]
    if len(args) < 2 or args[0] not in ("start", "stop", "remove") or not re.fullmatch(r"[0-9a-f]{8}", args[1]):
        die(__doc__.split("\n\n")[2])
    lan = "open"
    if args[2:] == ["--lan", "block"]:
        lan = "block"
    elif args[2:]:
        die(__doc__.split("\n\n")[2])
    if args[0] == "start":
        start(user, args[1], lan)
    else:
        stop(user, args[1], args[0] == "remove")


if __name__ == "__main__":
    main()
