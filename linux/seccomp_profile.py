#!/usr/bin/env python3
"""The sv-claude box's seccomp profile: the distribution's Podman profile, with
socket() handled as Podman does since its 2026 fix, so that the box can't open
AF_VSOCK sockets (on WSL2 and in VMs they lead out of the machine). Older Podman
profiles allow socket() for every family; the 2026 rule compared the full 64-bit
argument, which a call with upper bits set got past.

    python3 -I linux/seccomp_profile.py OUTPUT [INPUT]

INPUT defaults to the profile Podman uses. Exits non-zero, writing nothing, when
the input doesn't allow what bubblewrap needs inside the box, so the box never
starts with a profile that would weaken Claude Code's own sandbox.
"""
import json
import os
import subprocess
import sys

AF_VSOCK = 40
AF_NETLINK = 16
NETLINK_AUDIT = 9
LOW32 = 0xFFFFFFFF

# Podman's rules for socket(), from podman-container-tools/container-libs,
# common/pkg/seccomp/seccomp.json, after the fix for CVE-2026-123876.
SOCKET_RULES = [
    {"names": ["socket"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1,
     "args": [{"index": 0, "value": LOW32, "valueTwo": AF_VSOCK, "op": "SCMP_CMP_MASKED_EQ"}]},
    {"names": ["socket"], "action": "SCMP_ACT_ERRNO", "errnoRet": 22,
     "args": [{"index": 0, "value": LOW32, "valueTwo": AF_NETLINK, "op": "SCMP_CMP_MASKED_EQ"},
              {"index": 2, "value": LOW32, "valueTwo": NETLINK_AUDIT, "op": "SCMP_CMP_MASKED_EQ"}],
     "excludes": {"caps": ["CAP_AUDIT_WRITE"]}},
    {"names": ["socket"], "action": "SCMP_ACT_ALLOW",
     "args": [{"index": 0, "value": AF_NETLINK, "op": "SCMP_CMP_EQ"},
              {"index": 2, "value": NETLINK_AUDIT, "op": "SCMP_CMP_NE"}],
     "excludes": {"caps": ["CAP_AUDIT_WRITE"]}},
    {"names": ["socket"], "action": "SCMP_ACT_ALLOW",
     "args": [{"index": 0, "value": AF_NETLINK, "op": "SCMP_CMP_NE"}],
     "excludes": {"caps": ["CAP_AUDIT_WRITE"]}},
    {"names": ["socket"], "action": "SCMP_ACT_ALLOW",
     "args": [{"index": 0, "value": AF_VSOCK, "op": "SCMP_CMP_NE"}],
     "includes": {"caps": ["CAP_AUDIT_WRITE"]}},
]

# What bubblewrap needs inside the box, without CAP_SYS_ADMIN.
NEEDED = ["unshare", "clone", "mount", "umount2", "pivot_root"]


def podman_profile():
    try:
        path = subprocess.run(
            ["podman", "info", "--format", "{{.Host.Security.SECCOMPProfilePath}}"],
            capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        path = ""
    return path or "/usr/share/containers/seccomp.json"


def unconditionally_allowed(profile):
    names = set()
    for rule in profile.get("syscalls", []):
        if (rule.get("action") == "SCMP_ACT_ALLOW" and not rule.get("args")
                and not (rule.get("includes") or {}).get("caps")):
            names.update(rule.get("names", []))
    return names


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: python3 -I linux/seccomp_profile.py OUTPUT [INPUT]")
    out = sys.argv[1]
    src = sys.argv[2] if len(sys.argv) == 3 else podman_profile()
    with open(src, encoding="utf-8") as f:
        profile = json.load(f)

    missing = [n for n in NEEDED if n not in unconditionally_allowed(profile)]
    if missing:
        sys.exit(f"{src} doesn't allow {', '.join(missing)}: bubblewrap couldn't run in the box. Not writing a profile.")

    syscalls, first = [], None
    for rule in profile["syscalls"]:
        if "socket" in rule.get("names", []):
            if first is None:
                first = len(syscalls)
            rest = [n for n in rule["names"] if n != "socket"]
            if rest:
                syscalls.append(dict(rule, names=rest))
            continue
        syscalls.append(rule)
    if first is None:
        first = len(syscalls)
    profile["syscalls"] = syscalls[:first] + SOCKET_RULES + syscalls[first:]

    tmp = f"{out}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(profile, f, indent=1)
        f.write("\n")
    os.replace(tmp, out)
    print(f"{out}: {src}, socket() rules replaced; AF_VSOCK refused")


if __name__ == "__main__":
    main()
