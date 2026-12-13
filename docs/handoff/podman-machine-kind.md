# Handoff: containers and kind for Claude in the Linux box, with `podman machine`

For an agent, or a person, who continues this work on a Linux workstation with KVM. This file is complete on its own: read it, then [docs/linux.md](../linux.md). Ask the user before any decision marked **ask**.

## Where things stand

`sv-claude` on Linux runs all of Claude Code in a box: a rootless Podman container on a synced copy of the user's folder ([docs/linux.md](../linux.md)). The box has **no `podman` or `docker`**. Claude can't build or run containers, or create kind clusters. This work adds that.

| File | Role |
| --- | --- |
| `bin/sv-claude` | The launcher, bash. On Linux: the sync, `start_box`, `launch`, `sv_side` through `podman exec`. |
| `linux/sv_claude_box.py` | Builds, checks and starts the box: skeleton root, `/etc` allowlist, pins, managed settings, seccomp, nftables, volumes, keeper, self-test. |
| `linux/seccomp_profile.py` | The box's seccomp profile: Podman's, plus `AF_VSOCK` refused. |
| `linux/sv_claude_box.cil` | SELinux types for Fedora: `sv_claude_box_t`, and `sv_claude_box_containers_t` (unused, from the nested-Podman spike). |
| `tests/linux/provision.sh` | Prepares a test machine, as root: packages, Claude Code from Anthropic's repository, the test user `svtest` (UID 2001). |
| `tests/linux/box.py` | 38 end-to-end checks of the box and the sync. |
| `tests/linux/docs.py` | Runs docs/linux.md's install steps as written, then a session. |
| `tests/linux/tools.py` | Toolchains in the box against the host. |
| `tests/linux/spike.sh` | Feasibility checks; its `machine` stage is the starting point here. |
| `tests/linux/sysbox.py` | The Sysbox fallback's checks (see below). |
| `tests/linux/vm.sh` | Mac-only Lima driver. Not needed on a Linux host. |

Tested so far, on Fedora 45, Ubuntu 24.04 (git from ppa:git-core/ppa), Ubuntu 26.04 and Debian 13, aarch64 (Lima VMs) and x86-64 (UpCloud): `box.py` 38/38, `docs.py`, `tools.py`, Claude Code's sandbox runtime (srt) in the box. Not yet: a logged-in Claude session in the box.

## Rules that hold for this work

Decided by the user. Don't change them without asking.

- **No daemon running as root** on the default path. `podman machine` qualifies: QEMU, gvproxy and virtiofsd run as the user.
- **Security first.** When a step needs a weaker setting, stop and ask, with the trade-off measured. Fail closed: refuse to start rather than run with a check missing.
- The machine shares **only the copy** of the user's folder. Never the user's home folder, never the box's home volume (`sv-claude-home`), which holds Claude's settings and logins.
- The user's account never reads or writes the copy (a link planted there could lead it to the user's files). The copy lives in a Podman volume owned by a subordinate UID.
- Never weaken Claude Code's own sandbox in the box: no `enableWeakerNestedSandbox`, no Unix sockets for sandboxed commands.
- New scripts in Python, not bash. Don't rewrite existing bash scripts.
- Tests reach nothing outside the machine, except downloading packages and images.
- `bin/sv-claude`, `linux/sv_claude_box.py` and `linux/seccomp_profile.py` are protected from Claude by the settings. Write `bin/sv-claude.new`, `linux/sv_claude_box.py.new` and so on; the user reviews and moves them.
- Don't commit, push or switch branches. The user does.

## Goal

1. Claude, in the box, runs `podman` and `docker` commands against a `podman machine` VM: pull, build, run, compose, with the copy mountable into containers at its box path `/work/<name>`.
2. kind clusters inside that VM, reachable by Claude's `kubectl`.
3. Every distribution in docs/linux.md's table, with each one's shortfalls written down.

## Design questions to settle by measurement

Each has a proposal. Measure, then report to the user with the numbers, and ask where marked.

### A. How the machine sees the copy (the hard one)

The copy is the volume `sv-claude-<hash>`, under `~/.local/share/containers/storage/volumes/sv-claude-<hash>/_data`, owned by the user's subordinate UID that maps to box UID 59999 (Podman UID 60000; directories mode 0700). `podman machine init --volume SRC:DST` shares a host folder through virtiofsd, which runs as the user: it can't read that folder.

Options to measure:

1. virtiofsd inside the user's Podman user namespace (`podman unshare`), where the subordinate UIDs are readable. Find out whether `podman machine` can be told to start it that way, or whether sv-claude must start virtiofsd and the VM itself.
2. One machine per folder, created with the volume's `_data` as its only share, if option 1 works.
3. No shared folder: build contexts travel over the API (`podman build` sends them), but `-v /work/<name>:…` bind mounts then fail. Measure what breaks for typical projects (compose files with bind mounts).

Rejected: moving the copy to a folder the user's account owns (breaks the rule above).

### B. The API socket into the box

`podman machine` exposes its API on a Unix socket on the host (`podman machine inspect --format '{{.ConnectionInfo.PodmanSocket.Path}}'`). Proposal: `linux/sv_claude_box.py` binds that socket into the box at `/run/sv-claude/podman.sock`, and Claude's exec gets `CONTAINER_HOST=unix:///run/sv-claude/podman.sock` and `DOCKER_HOST` the same.

- Claude Code's sandbox refuses Unix sockets, so `podman` and `docker` must be excluded commands in the box's settings, with ask rules before `run`, `exec`, `build`, `compose` and the like, as `settings.jsonc` does for docker on macOS. **Ask** the user before changing the box's settings.
- Check what the socket lets Claude do to the VM: the VM itself must hold nothing but the copy.
- On Fedora: the socket's SELinux label in the box (`sv_claude_box_t` must be allowed to connect; add the smallest rule to the CIL module).
- Check `check_inspect()` in `linux/sv_claude_box.py`: the new mount must be in the expected list.

### C. The network of the machine's containers

gvproxy gives the VM a route to the host's loopback (`host.containers.internal`, 192.168.127.254). The box is kept off the host's services; containers Claude runs in the VM must be too. Measure with `spike.sh prepare`'s fixtures (HTTP servers on 127.0.0.1:8001, 0.0.0.0:8002, `[::]:8003`, a dummy interface with 10.99.0.1, fd99::1 and 169.254.169.254). Find a way to drop that traffic inside the VM (nftables in the VM, set up through `podman machine ssh`) and test that a container can't undo it. **Ask** if it can't be closed.

### D. kind in the machine

Proposal: kind with its Podman provider inside the VM (`KIND_EXPERIMENTAL_PROVIDER=podman`), the machine in rootful mode (`podman machine set --rootful`), which is root inside the VM only. Measure memory: the VM may need 4–6 GB.

`kubectl` from the box: the box can't reach the host's loopback, where gvproxy forwards the API server's port, and must not. Proposal: run `kubectl` inside the kind node through the socket (`podman exec kind-control-plane kubectl …`), or a wrapper doing so. Measure what works for `kubectl apply`, `logs`, `port-forward` and Helm. **Ask** before opening any network path from the box to the host.

### E. Lifecycle

One machine per user or per folder (follows from A). Started by `sv-claude` at session start, or by the user once (`sv-claude shell` can't: it runs in the box). Stopped at session end or kept running. Measure start time and memory, and report.

## Steps, with what each must show

1. **Host.** Run `tests/linux/provision.sh` as root. Install `podman-machine` (Fedora) or QEMU, virtiofsd and gvproxy (Ubuntu, Debian). Check `/dev/kvm` is usable by the user. Install sv-claude as docs/linux.md says, and run `box.py`, `docs.py` and `tools.py`: 38/38 and PASS before changing anything.
2. **Baseline.** `tests/linux/spike.sh machine` as the test user: init and start time, mounts, a container reading the project folder, a container refused the user's home, memory. Record the numbers.
3. **A, B, C, D, E**, in that order, each measured with a small script under `tests/linux/`, results written down.
4. **Report to the user** with the numbers and the questions marked **ask**. Wait for decisions.
5. **Implement** in the `.new` files: an option such as `SV_CLAUDE_CONTAINERS=machine`, preflight that refuses to start when the machine or the socket isn't right, the self-test extended (the socket answers, the VM's mounts are only the copy).
6. **Test**: a new `tests/linux/machine.py`, in the style of `box.py`, with at least these checks, on every distribution in the table:
   - From the box, outside Claude's sandbox: `podman info` through the socket answers; `docker` through `DOCKER_HOST` too.
   - Inside Claude's sandbox: the socket is refused (srt blocks Unix sockets).
   - A container with `-v /work/<name>:/src` sees the project, and a file it writes there reaches the user's folder through the sync.
   - A container can't see the user's home folder, the box's home volume, or the host's root.
   - A container can't reach the host's services (the fixtures above), metadata addresses, or the host's other addresses.
   - kind: a cluster comes up, a pod runs and prints, `kubectl` works by the chosen path.
   - Lifecycle: the machine after a session ends, after a reboot, after `podman system prune --volumes`.
   - The existing `box.py` still passes 38/38.
7. **Docs**: docs/linux.md's Containers section and its kind paragraph, `settings.jsonc` (ask rules), `rules/box.md` (what Claude may run), with each distribution's shortfalls.

## The other route: Sysbox, for machines without KVM

Built and tested: an **informed opt-in**, `SV_CLAUDE_CONTAINERS=sysbox`, described in [docs/linux.md](../linux.md), "Containers with Sysbox". It needs four daemons running as root on the host (containerd, dockerd, sysbox-mgr, sysbox-fs). The same questions as B and D above were settled there; reuse the answers where they fit:

- A root helper, `linux/sv_claude_sysbox.py`, installed as `/usr/local/libexec/sv-claude-sysbox` with a sudoers rule for it alone, starts one Sysbox container per folder and hands its inner Docker's socket to the box: owned by the box user's host ID, mode 0600, opened without following links, then bind-mounted where the container can't reach (`/run/sv-claude-sysbox/<uid>/<hash>.sock`).
- The box binds that socket at `/run/sv-claude/docker.sock` and sets `DOCKER_HOST`.
- `kubectl` runs through `docker exec` in the Kubernetes node container (k3d or k0s). No network path from the box.
- A host-side nftables table keeps the Sysbox container's network off the host's addresses, link-local and metadata addresses.
- The copy isn't shared with the Sysbox container (bind mounts of `/work/<name>` are empty): the same question as A.

Measured with `tests/linux/sysbox.py` and `tests/linux/containers.py` (Sysbox 0.7.2, x86-64, UpCloud):

| Distribution | Install | `containers.py` | `sysbox.py helper-check` |
| --- | --- | --- | --- |
| Ubuntu 24.04 | `.deb` | 9/9: Docker run and build, network blocked, k3d and k0s pods | 6/6 |
| Ubuntu 26.04 | `.deb`, plus an AppArmor rule for `fusermount3` | 9/9 | 6/6 |
| Debian 13 | `.deb`, plus `docker-cli` | 9/9 | 6/6 |
| Fedora 45 | binaries from the `.deb` | the Sysbox container doesn't start: `binfmt_misc` can't be mounted on kernel 7.3 | |

Stock kind and kindbox don't work inside Sysbox; k3d (k3s) and k0s (`--ignore-pre-flight-checks`) do, as containers of the inner Docker.

## Running the existing tests

As root, once per machine: `bash tests/linux/provision.sh`; for the network checks, after each boot: `bash tests/linux/spike.sh prepare`; on Fedora: `bash tests/linux/spike.sh load` (the SELinux module).

As the test user (`svtest`, with a login session or `XDG_RUNTIME_DIR=/run/user/2001`), from the repository: `python3 -I tests/linux/box.py`, `python3 -I tests/linux/docs.py`, `python3 -I tests/linux/tools.py`, `bash tests/linux/spike.sh machine`.
