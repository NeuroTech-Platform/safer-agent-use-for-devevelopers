#!/bin/bash
# Linux test VMs on this Mac, with Lima. The rest of tests/linux/ runs inside a
# VM, or on any Linux machine, and doesn't need this script.
#   tests/linux/vm.sh create NAME TEMPLATE      a VM from a Lima template: create fedora-45 fedora-45
#   tests/linux/vm.sh provision NAME            push, then run provision.sh as root
#   tests/linux/vm.sh push NAME                 copy this repository to /srv/sv-claude-src in the VM
#   tests/linux/vm.sh run NAME SCRIPT [ARG...]  push, then run tests/linux/SCRIPT as the test user
#   tests/linux/vm.sh root NAME SCRIPT [ARG...] push, then run tests/linux/SCRIPT as root
#   tests/linux/vm.sh user NAME CMD [ARG...]    run one command as the test user
#   tests/linux/vm.sh sudo NAME CMD [ARG...]    run one command as root
#   tests/linux/vm.sh golden NAME               stop it and keep a copy, NAME-golden
#   tests/linux/vm.sh reset NAME                replace it with a started copy of NAME-golden
#   tests/linux/vm.sh reset-nested NAME         the same, with nested virtualization (/dev/kvm in the VM)
#   tests/linux/vm.sh start NAME                start it
#   tests/linux/vm.sh stop NAME                 stop it
#   tests/linux/vm.sh delete NAME               delete it
#   tests/linux/vm.sh shell NAME                an interactive shell in it, as the test user
#   tests/linux/vm.sh list                      the VMs and their state
# Each VM runs with vz in Lima's plain mode: no mounts, no port forwarding, none
# of Lima's own changes to the guest. It can't reach the Mac's localhost
# services, but it reaches services on the Mac's other addresses. VMs belong to
# the account that runs this script; run it as SandVault's account, for
# example with `sv-claude shell tests/linux/vm.sh shell fedora-45`, so a guest
# escape stays out of yours.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd -P)"
ROOT="$(cd "$HERE/../.." && pwd -P)"
TEST_USER="${SV_TEST_USER:-svtest}"
TEST_UID="${SV_TEST_UID:-2001}"
SRC=/srv/sv-claude-src

usage() { sed -n '2,18p' "$0" | sed 's/^# //' >&2; exit 2; }
if [ "${1:-}" = list ] && [ $# -eq 1 ]; then exec limactl list; fi
[ $# -ge 2 ] || usage
CMD="$1" NAME="$2"
shift 2
case "$NAME" in *[!a-z0-9-]*|-*) echo "Bad VM name: $NAME" >&2; exit 2 ;; esac

# Files git sees, tracked or not, without .git and the ignored ones: a tar archive
# through limactl's stdin. The VM gets a root-owned, read-only copy.
push() {
    ( cd "$ROOT"
      git ls-files -z --cached --others --exclude-standard \
          | while IFS= read -r -d '' f; do if [ -e "$f" ] || [ -L "$f" ]; then printf '%s\0' "$f"; fi; done \
          | COPYFILE_DISABLE=1 tar --no-mac-metadata --no-xattrs --null -T - -cf - ) \
        | limactl shell --workdir / "$NAME" -- sudo sh -c \
            "rm -rf $SRC && mkdir -p $SRC && tar --warning=no-unknown-keyword --warning=no-timestamp -xf - -C $SRC --no-same-owner && chmod -R u=rwX,go=rX $SRC"
}

# The test user's environment: a login session's runtime folder and bus, which
# rootless Podman needs. provision.sh turned on lingering for this user.
as_user() {
    limactl shell --workdir / "$NAME" -- sudo -n -u "$TEST_USER" -- env -i \
        HOME="/home/$TEST_USER" USER="$TEST_USER" LOGNAME="$TEST_USER" SHELL=/bin/bash \
        PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 TERM="${TERM:-xterm-256color}" \
        XDG_RUNTIME_DIR="/run/user/$TEST_UID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$TEST_UID/bus" \
        "$@"
}

script_path() {
    case "$1" in *[!A-Za-z0-9._-]*|.*) echo "Bad script name: $1" >&2; exit 2 ;; esac
    [ -f "$HERE/$1" ] || { echo "No such script: tests/linux/$1" >&2; exit 2; }
    echo "$SRC/tests/linux/$1"
}

case "$CMD" in
    create)
        [ $# -eq 1 ] || usage
        limactl create \
            --name="$NAME" \
            --vm-type=vz \
            --plain \
            --mount-none \
            --cpus="${SV_VM_CPUS:-4}" \
            --memory="${SV_VM_MEMORY:-4}" \
            --disk="${SV_VM_DISK:-30}" \
            --set='.networkOpts.hostLoopback = false' \
            --tty=false \
            "template:$1"
        limactl start --tty=false --timeout=20m "$NAME" ;;
    push)
        push ;;
    provision)
        push
        limactl shell --workdir / "$NAME" -- sudo bash "$SRC/tests/linux/provision.sh" ;;
    run)
        [ $# -ge 1 ] || usage
        p="$(script_path "$1")"; shift
        push
        as_user /bin/bash "$p" "$@" ;;
    root)
        [ $# -ge 1 ] || usage
        p="$(script_path "$1")"; shift
        push
        limactl shell --workdir / "$NAME" -- sudo bash "$p" "$@" ;;
    user)
        [ $# -ge 1 ] || usage
        as_user "$@" ;;
    sudo)
        [ $# -ge 1 ] || usage
        limactl shell --workdir / "$NAME" -- sudo "$@" ;;
    golden)
        limactl stop "$NAME"
        limactl clone --tty=false "$NAME" "$NAME-golden" ;;
    reset-nested)
        limactl delete --force "$NAME"
        limactl clone --tty=false --start --nested-virt "$NAME-golden" "$NAME" ;;
    reset)
        limactl delete --force "$NAME"
        limactl clone --tty=false --start "$NAME-golden" "$NAME" ;;
    start)
        limactl start --tty=false "$NAME" ;;
    stop)
        limactl stop "$NAME" ;;
    delete)
        limactl delete --force "$NAME" ;;
    shell)
        as_user /bin/bash --login ;;
    *)
        usage ;;
esac
