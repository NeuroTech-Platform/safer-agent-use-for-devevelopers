# Windows

Claude Code's sandbox doesn't run on native Windows. With these settings, Claude Code won't start there, in a terminal or in the Claude Desktop app. Use WSL2, the Linux environment built into Windows.

## Install WSL2

In PowerShell, run as administrator:

```powershell
wsl --install
```

Restart Windows. Then check the version:

```powershell
wsl -l -v
```

The `VERSION` column must show `2`. WSL1 has no sandbox.

## Set up inside WSL

Open the WSL terminal (Ubuntu by default) and do everything there:

1. Follow [linux.md](linux.md): components, Claude Code, check.
2. Install the settings ([README](../README.md#install), step 2). They go in your WSL home folder, not in `C:\Users\...`.

Start `claude` from the WSL terminal, not from PowerShell or CMD. In the Claude Desktop app, pick a WSL distribution in the Code tab's environment dropdown: the session then runs inside it, with the settings installed there.

The seccomp filter matters most here: without it, sandboxed commands can start Windows programs, such as `cmd.exe`, outside the sandbox.

## The box in WSL2 (untested)

[linux.md](linux.md)'s box, `sv-claude`, should work in WSL2 with Ubuntu 24.04 or 26.04, but nobody has run it there yet. In WSL, the box keeps more out than on Linux:

- Your Windows drives (`/mnt/c` and the others) and WSL's own files in `/run/WSL` aren't in the box, so Claude can't start Windows programs or read your Windows files.
- The box's seccomp profile refuses `AF_VSOCK` sockets, which lead to services on the Windows side.

It needs systemd in WSL, for rootless Podman. In `/etc/wsl.conf`:

```ini
[boot]
systemd=true
```

Then, in PowerShell, `wsl --shutdown`, and open the WSL terminal again. Follow [linux.md](linux.md) from step 1.

Managed settings on the Windows side don't reach the box, as they don't reach WSL. If you try it, run these checks in a session and report the results:

| Command | Expected result |
| --- | --- |
| `ls /mnt` | Empty, or `No such file or directory` |
| `python3 -c 'import socket; socket.socket(40, socket.SOCK_STREAM)'` | `PermissionError` |
| `cmd.exe /c ver` | `command not found` |

## When something fails

| Problem | Fix |
| --- | --- |
| Every command fails with a `bwrap` error about `/mnt/c` | `~/.ssh` or `~/.aws` is probably a symlink to your Windows folder. Replace the symlink with a copy. |
