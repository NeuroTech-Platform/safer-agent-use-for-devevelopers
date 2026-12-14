#!/usr/bin/env python3
"""The sv-claude box on Linux: rootless Podman around Claude Code and its copy.
sv-claude runs this; you don't need to.

    python3 -I sv_claude_box.py start BOX ID online|offline STATE COPY
    python3 -I sv_claude_box.py stop BOX

start builds the box and starts it, or exits non-zero with the reason, leaving
no box behind. It prints "new-copy" when it created the copy's volume. BOX is sv-claude-ID, or sv-claude-ID-sync for a sync between
sessions; ID is the 8-character hash in the copy's name; STATE is sv-claude's
folder for this copy, on your side; COPY is the copy's path in the box.

The box: the host's /usr and /opt read-only, a short list of /etc entries, a
user ID that isn't yours, no capabilities, no-new-privileges, the box's seccomp
profile and SELinux type, its own network namespace with an nftables table that
drops the host's own addresses, and two volumes: Claude's home folder, shared by
all copies, and this copy. Nothing else of the host is in it: no /home, no
/var, no /run, no sockets. Settings you give the box live in
~/.config/sv-claude/: see docs/linux.md.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOX_UID = 59999
# With --userns=nomap, the box's UID N is Podman's UID N + 1 (the box's uid_map
# is "0 1 65536"): podman unshare chown takes Podman's.
PODMAN_UID = BOX_UID + 1
HOME = "/home/claude"
BOX_PATH = "/run/sv-claude/bin:/usr/local/bin:/usr/bin:/bin"
HOME_VOLUME = "sv-claude-home"
# This repository's plugin marketplace, installed beside this file
# (SV_CLAUDE_MARKETPLACE for the tests), and its place in the box.
MARKETPLACE_SRC = Path(os.environ.get("SV_CLAUDE_MARKETPLACE") or HERE / "marketplace")
MARKETPLACE = "/run/sv-claude/marketplace"
CONF = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "sv-claude"
SEED = CONF / "home"

# The host's /etc entries the box sees, read-only. Measured on Fedora, Ubuntu
# and Debian: shells, the dynamic linker, names and time, certificates and
# crypto policies, git, locales, and the usual toolchains (Java, R, Python,
# environment modules). Everything else, such as a proxy password in a package
# manager's settings, stays out. ~/.config/sv-claude/etc adds entries, one per line.
ETC_ALLOW = """alternatives bash.bashrc bashrc profile profile.d ld.so.cache ld.so.conf ld.so.conf.d
nsswitch.conf host.conf gai.conf localtime timezone os-release lsb-release debian_version
redhat-release fedora-release system-release ssl pki ca-certificates ca-certificates.conf
crypto-policies gitconfig inputrc mime.types magic protocols services shells locale.conf
locale.alias terminfo java jvm R python3 modulefiles lmod environment-modules vimrc nanorc
manpath.config fonts""".split()
# Generated for the box: its users, no subordinate IDs, its own machine ID.
ETC_GEN = "passwd group subuid subgid machine-id".split()
# Podman binds its own over these.
ETC_PODMAN = "hosts hostname resolv.conf".split()
# Never bound from the host, whatever the settings say.
ETC_NEVER = set(ETC_GEN + ETC_PODMAN + "shadow gshadow sudoers sudoers.d claude-code ssh".split())
# Folders that ~/.config/sv-claude/roots can't add, nor anything in them.
ROOTS_NEVER = "/etc /home /root /run /proc /sys /dev /tmp /var/tmp /var/run /boot /work /mnt/wsl /mnt/c".split()
# The init process (PID 1) that reaps zombies: catatonit, where distributions put it.
INIT_PATHS = "/usr/libexec/podman/catatonit /usr/bin/catatonit /usr/libexec/catatonit/catatonit".split()

# Claude Code's sandbox at full strength, whatever a project's settings ask:
# passed with --settings, above user and project settings.
PINS = {
    "sandbox": {
        "enabled": True,
        "failIfUnavailable": True,
        "enableWeakerNestedSandbox": False,
        "allowNestedUserNamespaces": False,
        "network": {"allowAllUnixSockets": False},
    },
    "env": {"DISABLE_UPDATES": "1"},
}


def die(msg):
    print(f"sv-claude: {msg}", file=sys.stderr)
    sys.exit(1)


def podman_env():
    env = {k: v for k, v in os.environ.items()
           if k not in ("CONTAINERS_CONF_OVERRIDE", "CONTAINER_HOST", "CONTAINER_CONNECTION", "DOCKER_HOST")}
    if not env.get("CONTAINERS_CONF"):
        die("CONTAINERS_CONF isn't set: run the box through sv-claude")
    return env


def run(*args, check=True, quiet=True, **kw):
    r = subprocess.run(list(args), text=True, env=podman_env(), capture_output=quiet, **kw)
    if check and r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()[-3:] if quiet else []
        die(f"{' '.join(args[:3])} failed: {' / '.join(detail)}")
    return r


def out(*args):
    return run(*args).stdout.strip()


def sbin(name):
    path = shutil.which(name, path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    if not path:
        die(f"{name} isn't installed. See docs/linux.md, Install.")
    return path


def selinux_on():
    try:
        return Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    except OSError:
        return False


def listed(path):
    """Lines of a settings file in ~/.config/sv-claude, without comments and blanks."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return []
    return [l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]


def version(text):
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


# --- Checks before anything starts ---

def preflight():
    if os.getuid() == 0:
        die("don't run sv-claude as root")
    for tool in ("podman", "bwrap", "socat", "git", "tar"):
        if not shutil.which(tool):
            die(f"{tool} isn't installed. See docs/linux.md, Install.")
    if out("podman", "info", "--format", "{{.Host.Security.Rootless}}") != "true":
        die("Podman isn't rootless here")
    v = version(out("podman", "version", "--format", "{{.Client.Version}}"))
    if v < (4, 9):
        die(f"the box needs Podman 4.9 or later, not {'.'.join(map(str, v))}")
    if not Path(sbin("pasta")).exists():
        die("pasta isn't installed: install the passt package")
    claude = shutil.which("claude", path="/usr/local/bin:/usr/bin:/bin")
    if not claude or not re.match(r"/(usr|opt)/", os.path.realpath(claude)):
        die("Claude Code isn't installed in /usr or /opt, where the box sees it. "
            "Install it from Anthropic's apt or dnf repository: see docs/linux.md.")
    if not (MARKETPLACE_SRC / ".claude-plugin" / "marketplace.json").is_file():
        die(f"the no-email mod isn't installed in {MARKETPLACE_SRC}. See docs/linux.md, Install.")
    if not (SEED / ".claude" / "settings.json").is_file():
        die(f"{SEED}/.claude/settings.json is missing: Claude would start in the box without "
            "your settings. See docs/linux.md, Settings for the box.")


# --- The root filesystem ---

def skeleton(rootfs, copy, roots):
    """Empty mountpoints and the host's merged-/usr links. Podman can't create
    a mountpoint in it later: the box runs as a UID that doesn't own it."""
    shutil.rmtree(rootfs, ignore_errors=True)
    binds = []
    for d in ["usr", "etc", "etc/claude-code", "opt", "proc", "sys", "dev", "run", "tmp", "var", "var/tmp",
              "home", HOME.lstrip("/"), "work", copy.lstrip("/")]:
        (rootfs / d).mkdir(parents=True, exist_ok=True)
    binds += usr_links(rootfs)
    for root in roots:
        (rootfs / root.lstrip("/")).mkdir(parents=True, exist_ok=True)
        binds.append((root, root))
    return binds


def usr_links(rootfs):
    """The host's links into /usr (merged /usr), or binds of its folders."""
    binds = []
    for name in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        host = Path("/") / name
        if host.is_symlink():
            os.symlink(os.readlink(host), rootfs / name)
        elif host.is_dir():  # a system without merged /usr
            (rootfs / name).mkdir()
            binds.append((str(host), "/" + name))
    return binds


def extra_roots():
    """~/.config/sv-claude/roots: more read-only folders, such as /apps or /cvmfs."""
    home = os.path.realpath(Path.home())
    roots = []
    for line in listed(CONF / "roots"):
        real = os.path.realpath(line)
        if not line.startswith("/") or not os.path.isdir(real):
            die(f"{CONF / 'roots'}: {line} isn't an absolute path to a folder")
        if (real in ("/", "/usr", "/opt", "/var", "/mnt", "/media")
                or any(real == p or real.startswith(p + "/") for p in ROOTS_NEVER)
                or real == home or home.startswith(real + "/") or real.startswith(home + "/")):
            die(f"{CONF / 'roots'}: {line} can't be shared with the box")
        if not real.startswith(("/usr/", "/opt/")):  # already in the box
            roots.append(real)
    return roots


def etc_entries(rootfs, gen):
    """The /etc allowlist, the generated files and the mountpoints Podman needs."""
    binds = []
    names = ETC_ALLOW + listed(CONF / "etc")
    for name in dict.fromkeys(names):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", name) or name in ETC_NEVER:
            die(f"/etc/{name} can't be shared with the box")
        src = Path("/etc") / name
        if not src.exists():
            continue
        dst = rootfs / "etc" / name
        dst.mkdir() if src.is_dir() else dst.touch()
        binds.append((str(src), f"/etc/{name}"))
    gen.mkdir(parents=True, exist_ok=True)
    passwd = [l for l in Path("/etc/passwd").read_text().splitlines()
              if l.split(":")[0] != "claude" and l.split(":")[2:3] != [str(BOX_UID)]]
    group = [l for l in Path("/etc/group").read_text().splitlines()
             if l.split(":")[0] != "claude" and l.split(":")[2:3] != [str(BOX_UID)]]
    files = {
        "passwd": "\n".join(passwd + [f"claude:x:{BOX_UID}:{BOX_UID}:Claude:{HOME}:/bin/bash"]) + "\n",
        "group": "\n".join(group + [f"claude:x:{BOX_UID}:"]) + "\n",
        "subuid": "",
        "subgid": "",
        "machine-id": secrets.token_hex(16) + "\n",
    }
    for name, text in files.items():
        (gen / name).write_text(text)
        (rootfs / "etc" / name).touch()
        binds.append((str(gen / name), f"/etc/{name}"))
    for name in ETC_PODMAN:
        (rootfs / "etc" / name).touch()
    return binds


def jsonc(path):
    lines = [l for l in path.read_text().splitlines() if not re.match(r"\s*//", l)]
    return json.loads("\n".join(lines))


def managed_settings(rootfs):
    """The box's managed settings, in its own /etc/claude-code: the host's, if
    any, plus allowManagedDomainsOnly, so that a project can't add hosts,
    excluded commands or writable paths to the sandbox. The hosts come from the
    host's managed settings if they list some, else from your settings for the box."""
    dst = rootfs / "etc" / "claude-code"
    host = Path("/etc/claude-code")
    org_domains = org_plugins = False
    if (host / "managed-settings.json").is_file():
        base = json.loads((host / "managed-settings.json").read_text())
        org_domains = "allowedDomains" in base.get("sandbox", {}).get("network", {})
        org_plugins = "prependPlugins" in base
        (dst / "managed-settings.json").write_text(json.dumps(base, indent=1) + "\n")
    drop = dst / "managed-settings.d"
    drop.mkdir()
    if (host / "managed-settings.d").is_dir():
        for f in sorted((host / "managed-settings.d").glob("*.json")):
            data = json.loads(f.read_text())
            org_domains = org_domains or "allowedDomains" in data.get("sandbox", {}).get("network", {})
            org_plugins = org_plugins or "prependPlugins" in data
            (drop / f.name).write_text(json.dumps(data, indent=1) + "\n")
    network = {"allowManagedDomainsOnly": True}
    if not org_domains:
        mine = jsonc(SEED / ".claude" / "settings.json")
        network["allowedDomains"] = mine.get("sandbox", {}).get("network", {}).get("allowedDomains", [])
    box = {"sandbox": {"network": network}}
    # Where managed settings exist, Claude Code runs the no-email mod only as
    # the organisation's plugin (docs/managed-settings.md): from the
    # marketplace installed with sv-claude, bound read-only in the box. An
    # organisation that lists its own prepended plugins handles it there.
    if not org_plugins:
        box.update({
            "extraKnownMarketplaces": {"safer-claude-use": {"source": {"source": "directory", "path": MARKETPLACE}}},
            "enabledPlugins": {"no-email@safer-claude-use": True},
            "prependPlugins": ["no-email@safer-claude-use", "sec-default@builtin"],
        })
    (drop / "zz-sv-claude-box.json").write_text(json.dumps(box, indent=1) + "\n")


# --- Network ---

def addresses():
    ip = sbin("ip")
    v4, v6 = [], []
    for line in out(ip, "-o", "addr", "show").splitlines():
        m = re.search(r"\binet6? ([0-9a-f.:]+)/", line)
        if not m:
            continue
        a = m.group(1)
        if ":" in a:
            if a != "::1" and not a.startswith("fe80:"):
                v6.append(a)
        elif not a.startswith("127."):
            v4.append(a)
    if not v4:
        die("no IPv4 address found on this machine: the box won't start without its network table")
    return v4, v6


def nft_table():
    """Drop what the box must not reach: the host's own addresses, link-local and
    metadata addresses, multicast; with SV_CLAUDE_LAN=block, private networks
    too, except the hosts in ~/.config/sv-claude/lan-allow."""
    v4, v6 = addresses()
    v4 += ["169.254.0.0/16", "100.100.100.200", "168.63.129.16", "224.0.0.0/4", "255.255.255.255"]
    v6 += ["fe80::/10", "fd00:ec2::/32", "ff00::/8"]
    allow4, allow6 = [], []
    lan = os.environ.get("SV_CLAUDE_LAN", "open")
    if lan == "block":
        v4 += ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"]
        v6 += ["fc00::/7"]
        for a in listed(CONF / "lan-allow"):
            if not re.fullmatch(r"[0-9a-fA-F.:]+(/\d{1,3})?", a):
                die(f"{CONF / 'lan-allow'}: {a} isn't an address or a network")
            (allow6 if ":" in a else allow4).append(a)
    elif lan != "open":
        die(f"SV_CLAUDE_LAN={lan}: use block, or leave it unset")
    rules = ['oifname "lo" accept',
             "ip daddr 169.254.1.1 meta l4proto { tcp, udp } th dport 53 accept"]
    if allow4:
        rules.append(f"ip daddr {{ {', '.join(allow4)} }} accept")
    if allow6:
        rules.append(f"ip6 daddr {{ {', '.join(allow6)} }} accept")
    rules.append(f"ip daddr {{ {', '.join(v4)} }} drop")
    rules.append(f"ip6 daddr {{ {', '.join(v6)} }} drop")
    body = "\n".join("        " + r for r in rules)
    return ("table inet sv_claude_box {\n    chain output {\n"
            "        type filter hook output priority 0; policy accept;\n" + body + "\n    }\n}\n")


def network_opts(mode):
    if mode == "offline":
        return ["--network=none"]
    help_text = subprocess.run([sbin("pasta"), "--help"], text=True, capture_output=True).stdout
    # Podman 5.3 and later map 169.254.1.2 to the host unless told not to.
    net = "pasta:--map-guest-addr,none" if "--map-guest-addr" in help_text else "pasta"
    opts = [f"--network={net}"]
    for p in os.environ.get("SV_CLAUDE_PORTS", "").split():
        if not p.isdigit() or not 0 < int(p) < 65536:
            die(f"SV_CLAUDE_PORTS: {p} isn't a port number")
        opts += ["--publish", f"127.0.0.1:{p}:{p}"]
    return opts


# --- Volumes ---

def volume(name):
    """A volume owned by the box's user: its top folder only. The content is the
    box's, and sv-claude never reads or writes it from your side. True if the
    volume is new."""
    new = run("podman", "volume", "exists", name, check=False).returncode != 0
    if new:
        run("podman", "volume", "create", "--label", "sv-claude=1", name)
    mp = out("podman", "volume", "inspect", "--format", "{{.Mountpoint}}", name)
    owner = out("podman", "unshare", "stat", "--format", "%u:%g", mp)
    if owner != f"{PODMAN_UID}:{PODMAN_UID}":
        run("podman", "unshare", "chown", "--no-dereference", f"{PODMAN_UID}:{PODMAN_UID}", mp)
    return new


KEEPER = "sv-claude-keep"


def keeper(state_root):
    """A running container that uses every sv-claude volume, read-only, so that
    podman system prune --volumes and podman volume prune keep them: Podman
    prunes the volumes of stopped containers. It sleeps, without a network or
    capabilities. A failure only warns: the session doesn't depend on it."""
    vols = sorted(out("podman", "volume", "ls", "--filter", "label=sv-claude=1", "--format", "{{.Name}}").split())
    vols = [v for v in vols if re.fullmatch(r"sv-claude-(home|[0-9a-f]{8})", v)]
    r = run("podman", "container", "inspect", KEEPER, check=False)
    if r.returncode == 0:
        info = json.loads(r.stdout)[0]
        have = sorted(m.get("Name", "") for m in info.get("Mounts", []) if m.get("Type") == "volume")
        if info.get("State", {}).get("Running") and have == vols:
            return
    run("podman", "rm", "--force", "--time", "0", KEEPER, check=False)
    root = state_root / "keep-rootfs"
    if root.exists():
        run("podman", "unshare", "rm", "-rf", "--one-file-system", "--", str(root))
    for d in ["usr", "etc", "proc", "sys", "dev", "run", "tmp", "var/tmp"] + [f"k/{v}" for v in vols]:
        (root / d).mkdir(parents=True)
    for f in ETC_PODMAN + ["passwd", "group"]:
        (root / "etc" / f).touch()
    opts = []
    for src, dst in usr_links(root):
        opts += ["--volume", f"{src}:{dst}:ro"]
    if selinux_on():
        run("chcon", "-R", "-h", "-t", "container_file_t", str(root))
        opts = ["--security-opt", "label=type:sv_claude_box_t"]
    # A volume mounted here first gets its owner from the mountpoint: the box's user.
    run("podman", "unshare", "chown", f"{PODMAN_UID}:{PODMAN_UID}", *[str(root / "k" / v) for v in vols])
    for v in vols:
        opts += ["--volume", f"{v}:/k/{v}:ro"]
    r = run("podman", "run", "--detach", "--name", KEEPER, "--label", "sv-claude=1", "--restart=always",
            "--rootfs", "--read-only", "--userns=nomap", "--user", f"{BOX_UID}:{BOX_UID}", "--cap-drop=all",
            "--security-opt=no-new-privileges", "--network=none", "--no-hosts", "--log-driver=none",
            "--volume", "/usr:/usr:ro", *opts, str(root), "/usr/bin/sleep", "infinity", check=False)
    if r.returncode != 0:
        print(f"sv-claude: warning: the container that keeps the box's volumes didn't start, so "
              f"podman system prune --volumes would delete them: {r.stderr.strip()[-200:]}", file=sys.stderr)


# --- The box ---

def check_inspect(box, expected_mounts, network):
    """What Podman made matches what was asked: no extra mounts, devices,
    capabilities or environment from a configuration file."""
    info = json.loads(out("podman", "container", "inspect", box))[0]
    hc = info.get("HostConfig", {})
    problems = []
    if hc.get("Privileged"):
        problems.append("privileged")
    if info.get("EffectiveCaps") or hc.get("CapAdd"):
        problems.append(f"capabilities {info.get('EffectiveCaps') or hc.get('CapAdd')}")
    if hc.get("Devices"):
        problems.append(f"devices {hc.get('Devices')}")
    if info.get("Config", {}).get("User") != f"{BOX_UID}:{BOX_UID}":
        problems.append(f"user {info.get('Config', {}).get('User')}")
    got = {}
    for m in info.get("Mounts", []):
        got[m["Destination"]] = (m.get("Name") or m.get("Source"), bool(m.get("RW")))
    if got != expected_mounts:
        extra = {k: v for k, v in got.items() if expected_mounts.get(k) != v}
        missing = {k: v for k, v in expected_mounts.items() if got.get(k) != v}
        problems.append(f"mounts differ: got {extra}, expected {missing}")
    allowed_env = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "container", "HOSTNAME"}
    env_names = {e.split("=", 1)[0] for e in info.get("Config", {}).get("Env") or []}
    if env_names - allowed_env:
        problems.append(f"environment {sorted(env_names - allowed_env)}")
    if hc.get("NetworkMode", "").split(":")[0] != network.split("=", 1)[1].split(":")[0]:
        problems.append(f"network {hc.get('NetworkMode')}")
    if problems:
        die("the box isn't what sv-claude asked Podman for: " + "; ".join(problems))


def box_exec(box, *cmd, stdin=None):
    return run("podman", "exec", "--interactive", "--workdir", "/", box,
               "/usr/bin/env", "-i", f"PATH={BOX_PATH}", f"HOME={HOME}", *cmd, check=False, input=stdin)


def seed_home(box):
    """Your settings for the box, from ~/.config/sv-claude/home, copied into its
    home folder at each start, as SandVault does on macOS."""
    with tempfile.TemporaryFile() as buf:
        # Not the folder itself: its mode would replace the home folder's.
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for child in sorted(SEED.iterdir()):
                tar.add(child, arcname=child.name, filter=lambda t: None if t.isdev() else t)
        buf.seek(0)
        # GNU tar replaces a link the box put where a seeded file or folder
        # goes; it doesn't follow it.
        r = subprocess.run(["podman", "exec", "--interactive", "--workdir", "/", box, "tar", "--extract",
                            "--file=-", f"--directory={HOME}", "--no-same-owner"],
                           stdin=buf, env=podman_env(), capture_output=True, text=True)
    if r.returncode != 0:
        die(f"couldn't copy {SEED} into the box: {r.stderr.strip()[-200:]}")


SELF_TEST = r"""
set -u
fail() { echo "$1"; exit 1; }
[ "$(id -u)" = "%(uid)d" ] || fail "runs as $(id -u), not %(uid)d"
touch "%(home)s/.sv-claude-probe" "%(copy)s/.sv-claude-probe" 2> /dev/null || fail "can't write its home folder or the copy"
rm -f "%(home)s/.sv-claude-probe" "%(copy)s/.sv-claude-probe"
[ "$(ls -A /home)" = claude ] || fail "/home shows more than claude: $(ls -A /home | head -3 | tr '\n' ' ')"
command -v claude > /dev/null || fail "claude isn't on PATH in the box"
[ "$(command -v bwrap)" = /run/sv-claude/bin/bwrap ] || fail "bwrap isn't the host's, bound at /run/sv-claude/bin"
bwrap --unshare-all --die-with-parent --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp -- /usr/bin/true 2>&1 \
    || fail "Claude Code's sandbox can't start: bwrap with a fresh /proc fails"
python3 -I -c '
import ctypes, os, platform, socket, sys
try:
    socket.socket(40, socket.SOCK_STREAM)
    sys.exit("AF_VSOCK sockets are allowed")
except PermissionError:
    pass
libc = ctypes.CDLL(None, use_errno=True)
nr = 41 if platform.machine() == "x86_64" else 198
if libc.syscall(nr, ctypes.c_long((1 << 32) | 40), 1, 0) >= 0:
    sys.exit("AF_VSOCK sockets are allowed with upper bits set")
' || fail "the seccomp profile doesn't refuse AF_VSOCK"
echo ok
"""


def start(box, box_id, mode, state, copy):
    if not re.fullmatch(r"[0-9a-f]{8}", box_id) or box not in (f"sv-claude-{box_id}", f"sv-claude-{box_id}-sync"):
        die(f"bad box name {box}")
    if mode not in ("online", "offline") or not re.fullmatch(r"/work/[A-Za-z0-9._-]+", copy):
        die("bad arguments")
    state = Path(state)
    preflight()
    run("podman", "rm", "--force", "--time", "0", box, check=False)

    work = state / ("box-sync" if box.endswith("-sync") else "box")
    rootfs, gen = work / "rootfs", work / "gen"
    # The last start left mountpoints owned by the box's user: remove as Podman's root.
    if work.exists():
        run("podman", "unshare", "rm", "-rf", "--one-file-system", "--", str(work))
    binds = [("/usr", "/usr")]
    if Path("/opt").is_dir():
        binds.append(("/opt", "/opt"))
    binds += skeleton(rootfs, copy, extra_roots())
    binds += etc_entries(rootfs, gen)
    managed_settings(rootfs)
    (gen / "pins.json").write_text(json.dumps(PINS, indent=1) + "\n")
    r = subprocess.run([sys.executable, "-I", str(HERE / "seccomp_profile.py"), str(gen / "seccomp.json")],
                       env=podman_env(), capture_output=True, text=True)
    if r.returncode != 0:
        die(f"couldn't build the box's seccomp profile: {r.stderr.strip()[-300:]}")
    binds += [(os.path.realpath(shutil.which("bwrap")), "/run/sv-claude/bin/bwrap"),
              (str(gen / "pins.json"), "/run/sv-claude/pins.json"),
              (str(gen / "marketplace"), MARKETPLACE)]
    # A copy, so that it gets the box's SELinux label below.
    shutil.copytree(MARKETPLACE_SRC, gen / "marketplace", symlinks=True)
    label = []
    if selinux_on():
        run("chcon", "-R", "-h", "-t", "container_file_t", str(work))
        label = ["--security-opt", "label=type:sv_claude_box_t"]
    # Podman gives a new volume the owner of its mountpoint: the box's user.
    run("podman", "unshare", "chown", f"{PODMAN_UID}:{PODMAN_UID}", str(rootfs / HOME.lstrip("/")), str(rootfs / copy.lstrip("/")))

    volume(HOME_VOLUME)
    new_copy = volume(f"sv-claude-{box_id}")
    keeper(state.parent)

    net = network_opts(mode)
    init = next((p for p in INIT_PATHS if os.access(p, os.X_OK)), None)
    if not init:
        die("catatonit isn't installed: see docs/linux.md, Install")
    opts = ["--name", box, "--label", "sv-claude=1", "--rootfs", "--read-only",
            "--userns=nomap", "--user", f"{BOX_UID}:{BOX_UID}", "--cap-drop=all",
            "--security-opt=no-new-privileges", "--security-opt=unmask=/proc/*",
            "--security-opt", f"seccomp={gen / 'seccomp.json'}", *label, "--init", "--init-path", init, "--ipc=private",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777", "--tmpfs", "/var/tmp:rw,exec,nosuid,nodev,mode=1777",
            *net, "--no-hosts", "--hostname", "sv-claude", "--http-proxy=false", "--log-driver=none",
            "--env", f"HOME={HOME}", "--env", f"PATH={BOX_PATH}", "--env", "USER=claude", "--env", "LOGNAME=claude",
            "--env", "SHELL=/bin/bash", "--workdir", copy]
    if "pids" in out("podman", "info", "--format", "{{.Host.CgroupControllers}}"):
        opts += ["--pids-limit", "8192"]
    expected = {}
    for src, dst in binds:
        opts += ["--volume", f"{src}:{dst}:ro"]
        expected[dst] = (src, False)
    for vol, dst in ((HOME_VOLUME, HOME), (f"sv-claude-{box_id}", copy)):
        opts += ["--volume", f"{vol}:{dst}"]
        expected[dst] = (vol, True)

    ok = False
    try:
        r = run("podman", "create", *opts, str(rootfs), "/usr/bin/sleep", "infinity", check=False)
        if r.returncode != 0:
            hint = " Is the box's SELinux type loaded? See docs/linux.md." if selinux_on() else ""
            die(f"podman create failed: {r.stderr.strip()[-300:]}{hint}")
        check_inspect(box, expected, net[0])
        run("podman", "init", box)
        if mode == "online":
            key = out("podman", "inspect", "--format", "{{.NetworkSettings.SandboxKey}}", box)
            if not key:
                die("the box has no network namespace")
            nft = sbin("nft")
            run("podman", "unshare", "nsenter", f"--net={key}", nft, "-f", "-", input=nft_table())
            if "sv_claude_box" not in out("podman", "unshare", "nsenter", f"--net={key}", nft, "list", "tables"):
                die("the box's network table didn't load")
        run("podman", "start", box)
        seed_home(box)
        r = box_exec(box, "/bin/sh", "-c", f"chmod 0700 {HOME} {copy}")
        if r.returncode != 0:
            die(f"the box's volumes aren't its own: {r.stderr.strip()[-200:]}")
        r = box_exec(box, "/bin/bash", "-c", SELF_TEST % {"uid": BOX_UID, "home": HOME, "copy": copy})
        if r.stdout.strip().splitlines()[-1:] != ["ok"]:
            die(f"the box failed its self-test: {(r.stdout + r.stderr).strip()[-300:]}")
        ok = True
        # sv-claude must then start the copy from your folder again: an empty
        # copy would otherwise look like Claude deleted every file.
        if new_copy:
            print("new-copy")
    finally:
        if not ok:
            run("podman", "rm", "--force", "--time", "0", box, check=False)


def stop(box):
    if not re.fullmatch(r"sv-claude-[0-9a-f]{8}(-sync)?", box):
        die(f"bad box name {box}")
    run("podman", "rm", "--force", "--time", "0", box, check=False)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["start"] and len(args) == 6:
        start(*args[1:])
    elif args[:1] == ["stop"] and len(args) == 2:
        stop(args[1])
    else:
        sys.exit(__doc__.split("\n\n")[1])
