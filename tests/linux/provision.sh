#!/bin/bash
# Prepares a Linux machine for the sv-claude box and its tests. Run it once, as root:
#   sudo tests/linux/provision.sh
# It installs Podman and what the box needs, Claude Code from Anthropic's signed
# repository (stable channel), Node.js and sandbox-runtime's srt (tests only),
# and creates the test user svtest: no sudo, a subordinate ID block, lingering,
# so that rootless Podman works for it. It prints what it found at the end.
# Fedora, RHEL/Rocky/Alma 9 and 10, Debian 13, Ubuntu 24.04 and later.
set -euo pipefail

TEST_USER="${SV_TEST_USER:-svtest}"
TEST_UID="${SV_TEST_UID:-2001}"
KEY_URL=https://downloads.claude.ai/keys/claude-code.asc
KEY_FPR=31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE
NODE_LINE=latest-v24.x

[ "$(id -u)" = 0 ] || { echo "Run as root: sudo $0" >&2; exit 1; }
# shellcheck source=/dev/null
. /etc/os-release
case " ${ID:-} ${ID_LIKE:-} " in
    *" fedora "*|*" rhel "*|*" centos "*) FAMILY=rpm ;;
    *" debian "*|*" ubuntu "*) FAMILY=deb ;;
    *) echo "Unsupported distribution: ${PRETTY_NAME:-unknown}" >&2; exit 1 ;;
esac
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# The release key, checked against the fingerprint Anthropic publishes.
fetch_key() {
    curl -fsSL "$KEY_URL" -o "$TMP/claude-code.asc"
    local fprs
    fprs="$(gpg --show-keys --with-colons "$TMP/claude-code.asc" 2> /dev/null | awk -F: '$1 == "pub" { p = 1; next } p && $1 == "fpr" { print $10; p = 0 }')"
    if [ "$fprs" != "$KEY_FPR" ]; then
        echo "Claude Code's signing key doesn't match the published fingerprint: $fprs" >&2
        exit 1
    fi
}

echo "== Packages"
if [ "$FAMILY" = rpm ]; then
    if [ "${ID:-}" != fedora ]; then
        dnf install --assumeyes epel-release   # ripgrep
    fi
    # catatonit (for --init) is a package of its own on Fedora and EL10 only.
    dnf install --assumeyes catatonit || true
    dnf install --assumeyes podman passt bubblewrap socat git jq nftables curl \
        python3 ripgrep gnupg2 xz tar which audit policycoreutils-python-utils udica systemd-container
    fetch_key
    rpm --import "$TMP/claude-code.asc"
    cat > /etc/yum.repos.d/claude-code.repo << 'EOF'
[claude-code]
name=Claude Code
baseurl=https://downloads.claude.ai/claude-code/rpm/stable
enabled=1
gpgcheck=1
gpgkey=https://downloads.claude.ai/keys/claude-code.asc
EOF
    dnf install --assumeyes claude-code
else
    export DEBIAN_FRONTEND=noninteractive
    # Without an IPv6 route, a mirror that answers with IPv6 addresses only stalls apt.
    APT=(apt-get)
    if [ -z "$(ip -6 route show default 2> /dev/null)" ]; then APT+=(-o Acquire::ForceIPv4=true); fi
    "${APT[@]}" update
    "${APT[@]}" install --yes podman passt catatonit uidmap slirp4netns bubblewrap socat git jq \
        nftables curl python3 ripgrep gnupg xz-utils ca-certificates dbus-user-session systemd-container
    fetch_key
    install -d -m 0755 /etc/apt/keyrings
    install -m 0644 "$TMP/claude-code.asc" /etc/apt/keyrings/claude-code.asc
    echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/stable stable main" \
        > /etc/apt/sources.list.d/claude-code.list
    "${APT[@]}" update
    "${APT[@]}" install --yes claude-code
fi

echo "== Node.js and srt, for the tests"
case "$(uname -m)" in
    x86_64) NARCH=x64 ;;
    aarch64) NARCH=arm64 ;;
    *) echo "Unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
if [ ! -x /opt/node/bin/node ]; then
    curl -fsSL "https://nodejs.org/dist/$NODE_LINE/SHASUMS256.txt" -o "$TMP/SHASUMS256.txt"
    TARBALL="$(awk -v a="linux-$NARCH.tar.xz" '$2 ~ a"$" { print $2; exit }' "$TMP/SHASUMS256.txt")"
    [ -n "$TARBALL" ] || { echo "No Node.js tarball for linux-$NARCH" >&2; exit 1; }
    curl -fsSL "https://nodejs.org/dist/$NODE_LINE/$TARBALL" -o "$TMP/$TARBALL"
    ( cd "$TMP" && grep " $TARBALL\$" SHASUMS256.txt | sha256sum --check --quiet )
    install -d -m 0755 /opt/node
    tar -xJf "$TMP/$TARBALL" -C /opt/node --strip-components=1 --no-same-owner
fi
ln -sfn /opt/node/bin/node /usr/local/bin/node
if [ ! -x /opt/srt/bin/srt ]; then
    PATH="/opt/node/bin:$PATH" npm install --global --prefix /opt/srt @anthropic-ai/sandbox-runtime
fi
ln -sfn /opt/srt/bin/srt /usr/local/bin/srt

echo "== Test user $TEST_USER"
if ! id "$TEST_USER" > /dev/null 2>&1; then
    useradd --create-home --uid "$TEST_UID" --user-group --shell /bin/bash "$TEST_USER"
fi
# A subordinate ID block after every existing one, unless the user has one.
for f in subuid subgid; do
    touch "/etc/$f"
    if ! grep -q "^$TEST_USER:" "/etc/$f"; then
        start="$(awk -F: '{ e = $2 + $3; if (e > m) m = e } END { print (m < 100000 ? 100000 : m) }' "/etc/$f")"
        if [ "$f" = subuid ]; then usermod --add-subuids "$start-$((start + 65535))" "$TEST_USER"
        else usermod --add-subgids "$start-$((start + 65535))" "$TEST_USER"; fi
    fi
done
loginctl enable-linger "$TEST_USER"

echo "== Found"
echo "System:     ${PRETTY_NAME:-?}, kernel $(uname -r), $(uname -m)"
echo "Podman:     $(podman version --format '{{.Client.Version}}' 2> /dev/null || echo missing)"
echo "crun:       $(crun --version 2> /dev/null | head -1 || echo missing)"
echo "passt:      $(pasta --version 2> /dev/null | head -1 || echo missing)"
echo "bubblewrap: $(bwrap --version 2> /dev/null || echo missing)"
echo "socat:      $(socat -V 2> /dev/null | sed -n 's/^socat version \([^ ]*\).*/\1/p' | head -1)"
echo "git:        $(git --version)"
echo "Claude:     $(claude --version 2> /dev/null || echo missing) at $(command -v claude || echo -)"
echo "Node, srt:  $(/usr/local/bin/node --version), $(/usr/local/bin/srt --version 2> /dev/null || echo missing)"
if command -v getenforce > /dev/null; then echo "SELinux:    $(getenforce)"; fi
if [ -r /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then
    echo "AppArmor:   apparmor_restrict_unprivileged_userns=$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)"
fi
echo "Test user:  $(id "$TEST_USER"); subuid $(grep "^$TEST_USER:" /etc/subuid | cut -d: -f2-)"
