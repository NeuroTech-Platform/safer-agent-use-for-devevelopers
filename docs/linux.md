# Linux

On Linux, `sv-claude` runs all of Claude Code in a box: a rootless Podman container that sees a copy of your folder and nothing else of your home folder. Claude Code's own sandbox still runs inside it, for shell commands. It is the counterpart of SandVault on macOS, without a separate account and without a daemon running as root.

> [!WARNING]
> The box is new. It is tested on Fedora 45, Ubuntu 24.04, Ubuntu 26.04 and Debian 13, on ARM VMs, without a logged-in Claude session. Until it has run on real workstations, keep Claude Code's sandbox settings installed in your own account too: [Without the box](#without-the-box-claude-codes-sandbox-alone).

To use Claude Code's sandbox without the box, skip to [Without the box](#without-the-box-claude-codes-sandbox-alone).

## What the box adds

Claude Code's sandbox covers shell commands only. The box covers all of Claude Code, so what the sandbox doesn't cover is still kept out of your home folder:

- Claude's file edits, hooks, MCP servers and plugins see the copy of your folder, Claude's own home folder, the host's `/usr` and `/opt`, read-only, and a short list of `/etc` entries. Not your home folder, other projects, SSH keys, cloud credentials, `/var` or `/run`.
- Commands that run outside Claude Code's sandbox, such as approved retries and `gh`, run in the box too.
- The box runs as a user ID that isn't yours, with no capabilities and no way to gain privileges. On Fedora, SELinux confines it with a type of its own.
- The box can't reach the host's own addresses, including services on `localhost`, link-local and cloud metadata addresses, or the host's sockets, such as X11, D-Bus or Docker's.
- Its seccomp profile refuses `AF_VSOCK` sockets, which lead out of VMs and WSL2.
- A repository's settings can't loosen Claude Code's sandbox in the box: the box pins it at full strength, and its own managed settings stop a project from adding hosts, excluded commands or writable paths.

Limits:

- Commands that run outside Claude Code's sandbox reach the internet and your local network. Claude Code's sandbox limits the hosts for the others. To block the local network too, see [Network](#network).
- The box has no `docker` or `podman`, except through Sysbox, an opt-in with root daemons. See [Containers](#containers).
- Remote Control and claude.ai connectors don't work with the login token ([step 3](#3-log-in)).

## Supported systems

| System | Podman | What confines the box | What to know |
| --- | --- | --- | --- |
| Fedora 44 and later | 6.x | SELinux, with the box's own type | Load the type once: [step 1](#1-install). |
| Ubuntu 26.04 | 5.7 | User ID, capabilities, seccomp | No MAC layer: rootless Podman applies no AppArmor profile. Ubuntu's AppArmor rule for `bwrap` would break Claude Code's sandbox in the box, so the box runs the host's `bwrap` from another path, `/run/sv-claude/bin/bwrap`, which the rule doesn't match. |
| Ubuntu 24.04 | 4.9 | User ID, capabilities, seccomp | No MAC layer. Its git, 2.43, is too old for the sync: install git from the git-core PPA ([step 1](#1-install)), a source outside Ubuntu. |
| Debian 13 | 5.4 | User ID, capabilities, seccomp | No MAC layer. |
| WSL2, Ubuntu 24.04 or 26.04 | | As Ubuntu | Untested. See [windows.md](windows.md). |

Not supported: Ubuntu 22.04 and Debian 12 (git and Podman too old), RHEL, Rocky and Alma (seen working in early tests, not tested with `sv-claude`). Use [Claude Code's sandbox alone](#without-the-box-claude-codes-sandbox-alone) there.

What the box gives up to let Claude Code's sandbox run inside it, on every system:

- Podman hides some `/proc` files from containers. The box shows them (`unmask=/proc/*`), because Claude Code's sandbox mounts a fresh `/proc` and Linux refuses that over a partly hidden one. Tested: none of them is writable; they show only what any user on the host can read.
- On Fedora, the box's SELinux type adds to Podman's default container type: mounting a fresh `/proc` and `/dev/pts` in its own namespaces, running programs from library folders (R needs it), and reading the host's CA certificates.

## 1. Install

Packages, as root:

```bash
# Fedora
sudo dnf install podman crun passt catatonit bubblewrap socat git nftables python3
# Ubuntu, Debian
sudo apt-get install podman crun passt catatonit uidmap bubblewrap socat git nftables python3
```

Ubuntu 24.04 only, a newer git:

```bash
sudo add-apt-repository ppa:git-core/ppa
sudo apt-get install git
```

Claude Code, from Anthropic's signed repository. The box sees only programs in `/usr` and `/opt`: the installer script puts Claude Code in your home folder, where the box can't run it. First the signing key; its fingerprint must be `31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`:

```bash
curl -fsSL https://downloads.claude.ai/keys/claude-code.asc -o claude-code.asc
gpg --show-keys claude-code.asc
```

Then:

```bash
# Fedora
sudo rpm --import claude-code.asc
sudo tee /etc/yum.repos.d/claude-code.repo > /dev/null <<'EOF'
[claude-code]
name=Claude Code
baseurl=https://downloads.claude.ai/claude-code/rpm/stable
enabled=1
gpgcheck=1
gpgkey=https://downloads.claude.ai/keys/claude-code.asc
EOF
sudo dnf install claude-code
# Ubuntu, Debian
sudo install -D -m 644 claude-code.asc /etc/apt/keyrings/claude-code.asc
echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/stable stable main" \
    | sudo tee /etc/apt/sources.list.d/claude-code.list > /dev/null
sudo apt-get update
sudo apt-get install claude-code
```

Claude Code then updates with your system's packages, not by itself.

Fedora only, from this repository's folder, the box's SELinux type:

```bash
sudo semodule -i linux/sv_claude_box.cil
```

Your account needs a range of subordinate user IDs, which Podman uses for the box. Check:

```bash
grep "^$USER:" /etc/subuid /etc/subgid
```

Each file must show a range of 65536. If one is missing, add both, with a start that no other line in those files uses, then let Podman see them:

```bash
sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 "$USER"
podman system migrate
```

## 2. Settings for the box

The box has its own home folder, so your `~/.claude` folder doesn't reach it. At each start, `sv-claude` copies `~/.config/sv-claude/home/` into that home folder. From this repository's folder:

```bash
mkdir -p ~/.config/sv-claude/home/.claude/rules
grep -v '^[[:space:]]*//' settings.jsonc > ~/.config/sv-claude/home/.claude/settings.json
cp rules/sandbox.md rules/commands.md rules/box.md ~/.config/sv-claude/home/.claude/rules/
```

`box.md` covers git in the synced copy, and what the box has and hasn't. The hosts Claude Code's sandbox allows in the box come from this `settings.json`: repeat this step after every change to `settings.jsonc` or a file in `rules/`. `sv-claude` refuses to start without it.

The `no-email` mod runs in the box as its organisation's plugin, from [step 4](#4-install-sv-claude): where managed settings exist, Claude Code runs it only that way ([managed-settings.md](managed-settings.md)).

## 3. Log in

Give the box a login token. Run:

```bash
claude setup-token
```

It opens your browser, then prints a token that is valid for one year. Save it, readable by you only:

```bash
mkdir -p ~/.config/sv-claude
read -rs TOKEN && printf '%s\n' "$TOKEN" > ~/.config/sv-claude/token && unset TOKEN
chmod 600 ~/.config/sv-claude/token
```

`sv-claude` passes it to Claude's process only, in the environment, never on a command line. Claude Code hides it from shell commands. When the token expires, repeat this step. The token uses your subscription but can only make model requests: claude.ai connectors and Remote Control don't work. MCP servers you configure yourself still do.

Without a token file, Claude asks you to log in, in the box, and saves the login in the box's home folder. This is untested.

## 4. Install `sv-claude`

From this repository's folder:

```bash
mkdir -p ~/.local/bin ~/.local/share/sv-claude
install -m 755 bin/sv-claude ~/.local/bin/
install -m 644 linux/sv_claude_box.py linux/seccomp_profile.py ~/.local/share/sv-claude/
rm -rf ~/.local/share/sv-claude/marketplace && mkdir ~/.local/share/sv-claude/marketplace
cp -R .claude-plugin plugins ~/.local/share/sv-claude/marketplace/
```

If `~/.local/bin` isn't on your PATH, add `export PATH="$HOME/.local/bin:$PATH"` to `~/.profile` and open a new terminal. To update `sv-claude`, run these lines again. The settings stop Claude from changing these files, so update them yourself.

## 5. Start Claude

In your repository's top folder, or in a folder whose subfolders are repositories:

```bash
sv-claude
```

It refuses your home folder. Options go to Claude, for example `sv-claude --continue` or `sv-claude --resume`. Each folder keeps the same copy, so earlier conversations stay available.

A container, `sv-claude-keep`, keeps the box's volumes, Claude's home folder and the copies, safe from `podman system prune --volumes`. To keep it running after your computer restarts, run once:

```bash
systemctl --user enable podman-restart.service
```

Without it, the volumes are unprotected from a restart until the next `sv-claude` start.

`sv-claude` builds the box, checks it, then starts Claude in it. The check: the box runs as its own user, can write only its home folder and the copy, sees no other home folder, runs the host's `bwrap` with a fresh `/proc` as Claude Code's sandbox needs, and refuses `AF_VSOCK` sockets; its network table is loaded. If any of these fails, `sv-claude` stops, saying why, and Claude doesn't start. When the session ends, the box is removed. Claude's home folder and the copy stay, as Podman volumes.

### Sync

The sync works as on macOS: [macos.md, Sync](macos.md#sync), with these differences:

- The copy is a Podman volume, `sv-claude-<hash>`, at `/work/<folder>-<hash>` in the box. Your account never reads or writes it: every step on the copy's side runs in the box, through `podman exec`, as the box's user, with an empty environment.
- The log is `~/.local/state/sv-claude/<folder>/sync.log`. Notifications use `notify-send`, where it is installed; otherwise only the log has them.
- `sv-claude sync` between sessions starts a box of its own, without a network, and removes it at the end. During a session, it uses the session's box.
- If the copy's volume is gone, for instance after `podman volume rm`, the next start builds a new copy from your folder and says so. Claude's work in the copy that hadn't reached your folder is lost.

### Use other software in the box

To run other software in the box on the same copy, for example to install dependencies or run the project yourself:

```bash
sv-claude shell
```

To run one command instead, such as `sv-claude shell npm install`, put it after `shell`. During a session, in the same folder, `sv-claude shell` opens a shell in the session's box. Commands you type there run as the box's user, without Claude Code's sandbox, with the box's network limits.

### Tools in the box

The box runs the host's programs: `/usr`, `/opt`, and the folders listed in `~/.config/sv-claude/roots`, read-only. What lives in your home folder doesn't carry over:

- **Configs and logins**, such as `~/.npmrc`, `~/.gitconfig` or a `gh` token: put a copy in `~/.config/sv-claude/home/`, at the same path under it. Give them the least rights that work: Claude can read them there.
- **Programs in your home folder**, such as nvm, pyenv or conda there: install them in the box with `sv-claude shell`, in its home folder, or system-wide.
- **More folders of programs**, such as `/apps` or `/cvmfs`: list them, one per line, in `~/.config/sv-claude/roots`. Your home folder, `/etc`, `/run`, `/var/tmp` and the like are refused.
- **`/etc` entries** beyond the box's list, such as a tool's configuration: list their names, one per line, in `~/.config/sv-claude/etc`. The list is in [`linux/sv_claude_box.py`](../linux/sv_claude_box.py). `shadow`, `sudoers`, `ssh` and the files the box writes itself are refused.
- **Ports**: a server you start in the box with `sv-claude shell` is reachable from your browser on `localhost` when you start the session with its ports: `SV_CLAUDE_PORTS="5173 8000" sv-claude`. A server Claude starts in its sandbox isn't reachable.

### Network

The box has its own network. Its nftables table, loaded before the box starts, drops traffic to the host's own addresses, link-local addresses, cloud metadata addresses and multicast. The box can't change it. The internet and your local network stay open.

To block the local network too (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, fc00::/7), start with `SV_CLAUDE_LAN=block sv-claude`. Hosts it must still reach, such as a proxy or an internal Git server, go in `~/.config/sv-claude/lan-allow`, one address or network per line.

### Containers

By default, the box has no `docker` or `podman`: running containers from inside the box would need the box to hold more rights than it does. Two routes give Claude containers:

- **A VM of their own**, run by `podman machine` as you, with no daemon running as root, which mounts only the copy, as SandVault's own Colima VM does on macOS. It needs KVM, and it isn't ready: [handoff/podman-machine-kind.md](handoff/podman-machine-kind.md) says what remains.
- **Sysbox**, an opt-in for now, and later the fallback where there is no KVM. It runs daemons as root. Read the next section before you install it.

**Kubernetes with kind: not yet.** kind needs several user IDs, systemd in its node containers and cgroup delegation; the box gives none of them. It follows in the containers VM. With Sysbox, k3d and k0s work instead. Running kind on the host, outside the box, works as before, without the box's protection.

### Containers with Sysbox (opt-in, root daemons)

With Sysbox, each folder gets a container of its own with Docker inside, and Claude, in the box, reaches only that Docker. Read what you accept before you install it.

**What you accept:**

- **Four daemons run as root on your computer, all the time:** `containerd` and `dockerd` (Docker), and `sysbox-mgr` and `sysbox-fs` (Sysbox). A flaw in any of them is a way to root. Sysbox 0.7.2, from November 2026, fixed escapes from earlier versions, including its root daemon reading, overwriting or deleting host files through links. Keep it updated.
- **Sysbox is sponsored by Docker but not supported by it:** fixes come "on a best effort basis".
- **Containers share your computer's kernel.** That is weaker than the VM route.
- **Docker changes your network setup:** its own bridges and firewall rules.
- **A sudo rule for your account:** it lets programs running as you start and stop sv-claude's Sysbox containers through sv-claude's helper, and nothing else as root. Don't join the `docker` group instead: that group is the same as root.
- **On Ubuntu 26.04, a rule added to AppArmor's profile for `fusermount3`:** without it, Sysbox's containers don't start.

**What it gives:**

- One Sysbox container per folder, with Docker inside. Root in it is an ordinary user ID on your computer, without privileges.
- Claude reaches that Docker through one socket, which only the box's user can use: not your account, not other users.
- Its network can't reach your computer's own addresses, link-local and cloud metadata addresses, or multicast. With `SV_CLAUDE_LAN=block`, it can't reach your local network either. These rules are on your computer, out of the container's reach.
- `docker build` and `docker run`, and Kubernetes with k3d (k3s) or k0s, as containers of that Docker. Images stay in the container between sessions.

**Limits:**

- Your copy isn't in the Sysbox container: `docker run -v /work/…` gets an empty folder. Builds work, because the build context travels with the request.
- kind doesn't run there; k3d and k0s do.
- Tested on Ubuntu 24.04, Ubuntu 26.04 and Debian 13, on x86-64. **Fedora 45: doesn't work:** on its kernel, Sysbox can't mount `binfmt_misc` in a new container.

**Install**, with sudo, from this repository's folder. Docker and Sysbox's package, checked against the SHA-256 published with the release:

```bash
# Ubuntu
sudo apt-get install docker.io jq fuse3 rsync iptables crun
# Debian 13: docker-cli too
sudo apt-get install docker.io docker-cli jq fuse3 rsync iptables crun
curl -fsSLO https://github.com/nestybox/sysbox/releases/download/v0.7.2/sysbox-ce_0.7.2.linux_amd64.deb
echo "50cde0e1124c2f028792ca66ab6b3949730ec38768dca1ef93d669802275ddd9  sysbox-ce_0.7.2.linux_amd64.deb" | sha256sum --check
sudo apt-get install ./sysbox-ce_0.7.2.linux_amd64.deb
```

On ARM, the package is `sysbox-ce_0.7.2.linux_arm64.deb`, SHA-256 `b565c1ae4fbd4df4892e771edf121e4308db5b4699402b45768d00cda52ea2e9` (untested).

Ubuntu 26.04 only, the AppArmor rule:

```bash
printf '%s\n' '# Sysbox: sysbox-fs mounts its FUSE file system for each container here.' \
    'mount fstype=fuse* -> /var/lib/sysboxfs/**,' 'umount /var/lib/sysboxfs/**,' \
    | sudo tee -a /etc/apparmor.d/local/fusermount3
sudo apparmor_parser -r /etc/apparmor.d/fusermount3
```

sv-claude's helper, root-owned, and the sudo rule for it alone:

```bash
sudo install -o root -g root -m 755 linux/sv_claude_sysbox.py /usr/local/libexec/sv-claude-sysbox
echo "$USER ALL=(root) NOPASSWD: /usr/local/libexec/sv-claude-sysbox" | sudo tee /etc/sudoers.d/sv-claude-sysbox
sudo chmod 440 /etc/sudoers.d/sv-claude-sysbox
sudo visudo -c
```

For Kubernetes with k3s, install k3d in `/usr/local/bin` from [its releases](https://github.com/k3d-io/k3d/releases), checking `checksums.txt`. k0s needs nothing installed: it runs from its image.

**Start** with the option:

```bash
SV_CLAUDE_CONTAINERS=sysbox sv-claude
```

`sv-claude` starts the folder's Sysbox container through the helper before the box, and stops it at the end. If the helper fails, the box doesn't start. In the box, `docker` works as usual. Kubernetes, with `kubectl` through `docker exec`:

```bash
k3d cluster create dev --no-lb --wait
docker exec k3d-dev-server-0 kubectl get pods -A
docker run -d --privileged --name k0s --hostname k0s -v /var/lib/k0s docker.io/k0sproject/k0s:v1.37.4-k0s.0 \
    k0s controller --enable-worker --no-taints --ignore-pre-flight-checks
docker exec k0s k0s kubectl get nodes
```

The settings run `docker` outside Claude Code's sandbox, still in the box, and ask you before `run`, `exec`, `build` and `compose`. `--privileged` there means privileged inside the Sysbox container only.

**Remove** one folder's Sysbox container and its images: `sudo /usr/local/libexec/sv-claude-sysbox remove <hash>`. Remove the option entirely: delete `/etc/sudoers.d/sv-claude-sysbox` and `/usr/local/libexec/sv-claude-sysbox`, remove each folder's container that way, then `sudo apt-get remove sysbox-ce`, and Docker if nothing else needs it.

## 6. Verify

In a session started with `sv-claude`, run the checks in the [README](../README.md#verify). Then ask Claude to run each command:

| Command | Expected result |
| --- | --- |
| `ls /home` | `claude` only |
| `cat /proc/1/environ` | No token, no variable of yours |
| `curl -sS -m 5 http://169.254.169.254/` | Fails |

Last, type `/status`. `Setting sources` must include `Enterprise managed settings`: the box's own.

## Update

Host packages update the box at its next start: it runs the host's `/usr`. After a `claude-code` update, restart running sessions. After `git pull` in this repository, repeat [step 2](#2-settings-for-the-box) and [step 4](#4-install-sv-claude), and on Fedora [step 1's](#1-install) `semodule` line.

## Remove

A container, `sv-claude-keep`, uses the box's volumes so that `podman system prune --volumes` and `podman volume prune` keep them. It sleeps, without a network. To remove one folder's copy, find its hash in `ls ~/.local/state/sv-claude/`, then:

```bash
podman rm --force sv-claude-keep
podman volume rm sv-claude-<hash>
rm -rf ~/.local/state/sv-claude/<folder>-<hash>
```

The next `sv-claude` start recreates the keeper. To remove everything, including Claude's home folder and its conversations:

```bash
podman rm --force sv-claude-keep
podman volume rm $(podman volume ls --quiet --filter label=sv-claude=1)
rm -rf ~/.local/state/sv-claude ~/.local/share/sv-claude ~/.config/sv-claude ~/.local/bin/sv-claude
sudo semodule -r sv_claude_box   # Fedora
```

## When something fails

| Problem | Fix |
| --- | --- |
| `sv-claude's box files aren't in …` | Run [step 4](#4-install-sv-claude). |
| `… isn't installed` | Install it: [step 1](#1-install). |
| `sv-claude needs a newer git` | Ubuntu 24.04: install git from the git-core PPA, [step 1](#1-install). |
| `Claude Code isn't installed in /usr or /opt` | Install it from Anthropic's repository, [step 1](#1-install). The installer script's copy in `~/.local` isn't visible in the box. |
| `… settings.json is missing` | Run [step 2](#2-settings-for-the-box). |
| `podman create failed … Is the box's SELinux type loaded?` | Fedora: run [step 1's](#1-install) `semodule` line. |
| `newuidmap` or `subuid` errors | Your account has no subordinate user IDs: [step 1](#1-install), last part. |
| `the box failed its self-test` | It says what failed. Report it, with your distribution and `podman version`. Don't work around it. |
| `no IPv4 address found` | The box won't start without its network table. Connect to a network. |
| A tool in the box misses a file in `/etc` | Add its name to `~/.config/sv-claude/etc`. |
| A tool in `/apps` or another folder is missing | Add the folder to `~/.config/sv-claude/roots`. |
| `The copy was gone … A new one starts from your folder.` | The copy's volume was removed. Nothing to do. |
| `warning: the container that keeps the box's volumes didn't start` | Your session works. Until the next start, `podman system prune --volumes` would delete Claude's home folder and the copies. |
| A command in the box can't find `node_modules`, a virtual environment or another ignored folder | Ignored files aren't synced. Create them in the box, for example with `sv-claude shell npm install`. |
| Claude's changes stop reaching your folder | An `sv-claude sync` waiting for your answer holds the sync. Answer it. Otherwise, `~/.local/state/sv-claude/<folder>/sync.log` says what happened. |
| `The Sysbox helper failed` | Run it yourself to see why: `sudo /usr/local/libexec/sv-claude-sysbox start <hash>`, with the hash from `ls ~/.local/state/sv-claude/`. On Ubuntu 26.04, check the AppArmor rule. |
| `docker run -v` in the box sees an empty folder | The copy isn't shared with the Sysbox container. Build an image with the files instead, or copy them in with `docker cp`. |

## Without the box: Claude Code's sandbox alone

Claude Code's sandbox on Linux uses these components:

| Component | Purpose | Source |
| --- | --- | --- |
| `bubblewrap` | Limits the files each command can see and change | Install below |
| `socat` | Passes network traffic to Claude Code's proxy, which enforces the host list | Install below |
| seccomp filter | Blocks Unix sockets, such as Docker's | Included in Claude Code |
| ripgrep | File search | Included in Claude Code |

### Install

```bash
# Debian, Ubuntu
sudo apt-get install bubblewrap socat
# Red Hat, Fedora, Rocky, Alma
sudo dnf install bubblewrap socat
```

bubblewrap 0.4.0 or later is supported.

Install Claude Code:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

#### Ubuntu 24.04 and later

AppArmor stops bubblewrap from creating user namespaces. Check:

```bash
sysctl kernel.apparmor_restrict_unprivileged_userns
```

If it prints `1`, allow bubblewrap:

```bash
sudo tee /etc/apparmor.d/bwrap > /dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
EOF
sudo systemctl reload apparmor
```

If it prints `0` or `No such file or directory`, skip this step.

### Check

Start `claude` and run `/sandbox`. A Dependencies tab lists missing components. Install them and restart Claude Code.

If the seccomp filter is listed, install it with npm:

```bash
# Debian, Ubuntu
sudo apt-get install nodejs npm
# Red Hat, Fedora, Rocky, Alma
sudo dnf install nodejs npm
# Both
sudo npm install -g @anthropic-ai/sandbox-runtime
```

Without the seccomp filter, sandboxed commands can use any Unix socket. Docker's socket, for example, gives control of the host.

Then install the settings: [README](../README.md#install), step 2.

### When something fails

| Problem | Fix |
| --- | --- |
| git ignores your configuration | A git config file that is a symlink, as dotfile managers create, can stay unreadable in the sandbox. Replace the symlink with the file. |
