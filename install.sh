#!/usr/bin/env bash
set -Eeuo pipefail

fail() { printf '[X] %s\n' "$*" >&2; exit 1; }
package_installed() {
    local statuses status
    statuses=$(dpkg-query -W -f='${Architecture} ${Status}\n' "$1" 2>/dev/null) || return 1
    while IFS= read -r status; do
        case "$status" in
            "amd64 install ok installed"|"all install ok installed") return 0 ;;
        esac
    done <<< "$statuses"
    return 1
}

usage() {
    cat <<'HELP'
Usage: install.sh [--prefix PATH] [--ref TAG_OR_COMMIT] [--jobs N]
                  [--install-deps] [--dry-run]
Install Kurumi from source on Ubuntu 24.04 x86-64.
QEMU and HDC are built locally. The browser uses the bundled HAP.
--install-deps  Allow apt dependency installation (confirmation required)
--dry-run       Print the installation plan without changing the system
HELP
}

main() {
    local prefix="${XDG_DATA_HOME:-$HOME/.local/share}/kurumi"
    local ref=main jobs="" install_deps=0 dry_run=0
    local repository=https://github.com/keowu/HarmonyOS.git
    while (($#)); do
        case "$1" in
            --prefix|--ref|--jobs)
                (($# >= 2)) || fail "Missing value for $1"
                [[ -n "$2" && "$2" != --* ]] || fail "Missing value for $1"
                case "$1" in
                    --prefix) prefix=$2 ;;
                    --ref) ref=$2 ;;
                    --jobs) jobs=$2 ;;
                esac
                shift 2 ;;
            --install-deps) install_deps=1; shift ;;
            --dry-run) dry_run=1; shift ;;
            --help|-h) usage; return ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
    [[ "$prefix" == /* && "$prefix" != / && "$prefix" != *$'\n'* && "$prefix" != *$'\r'* ]] || fail "Prefix must be an absolute directory other than /"
    prefix=$(realpath -m -- "$prefix")
    [[ "$prefix" != / ]] || fail "Cannot install at the filesystem root"
    [[ ! "$prefix" =~ [[:space:]:] ]] || fail "QEMU requires a prefix without whitespace or colons; choose --prefix /path/without/spaces"
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && "$ref" != *..* ]] || fail "Invalid Git reference"
    [[ -z "$jobs" || "$jobs" =~ ^[1-9][0-9]*$ ]] || fail "Jobs must be a positive integer"
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail "Only Linux x86-64 is supported"
    [[ -r /etc/os-release ]] || fail "Cannot identify the Linux distribution"
    local ID="" VERSION_ID=""
    . /etc/os-release
    [[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || fail "This installer currently supports Ubuntu 24.04 only"
    if [[ -z "$jobs" ]]; then
        local cores memory_jobs
        cores=$(getconf _NPROCESSORS_ONLN)
        memory_jobs=$(awk '/MemAvailable:/ {print int($2 / 1572864)}' /proc/meminfo)
        (( memory_jobs > 0 )) || memory_jobs=1
        jobs=$cores
        (( jobs <= memory_jobs )) || jobs=$memory_jobs
        (( jobs <= 8 )) || jobs=8
    fi
    printf 'Repository: %s\nReference: %s\nDestination: %s\nBuild jobs: %s\n' "$repository" "$ref" "$prefix" "$jobs"
    printf 'Build QEMU, qemu-img and HDC; create an isolated Python environment.\nNo Huawei SDK or guest images will be downloaded.\n'
    (( dry_run == 0 )) || return 0
    [[ $(id -u) != 0 ]] || fail "Run as your regular user, not root"
    command -v flock >/dev/null || fail "flock is required (util-linux)"
    mkdir -p "$prefix"
    exec 9>"$prefix/.install.lock"
    flock -n 9 || fail "Another installation or GUI session is active"
    mkdir -p "$prefix/install-logs"
    local log="$prefix/install-logs/install-$(date +%Y%m%d-%H%M%S)-$$.log"
    exec > >(tee -a "$log") 2>&1
    trap 'printf "[X] Installation failed at line %s. Log: %s\n" "$LINENO" "$log" >&2' ERR
    printf 'Installation log: %s\n' "$log"
    local packages=(
        build-essential cmake git curl ca-certificates libepoxy-dev libglib2.0-dev
        libpixman-1-dev libsdl2-dev libslirp-dev libusb-1.0-0-dev meson ninja-build
        perl pkg-config python3 python3-venv python3-pip libgl1 libegl1 libx11-6
        libxcursor1 libxi6 libxinerama1 libxrandr2 wmctrl ffmpeg
    )
    local missing=() package
    for package in "${packages[@]}"; do
        package_installed "$package" || missing+=("$package")
    done
    if (("${#missing[@]}")); then
        printf 'Missing packages: %s\n' "${missing[*]}"
        (( install_deps == 1 )) || fail "Install these packages or rerun with --install-deps"
        local answer
        printf 'Install these system packages using sudo? [y/N] ' >/dev/tty
        read -r answer </dev/tty || fail "A terminal is required for confirmation"
        [[ "$answer" == y || "$answer" == Y ]] || fail "Dependency installation cancelled"
        sudo apt-get update
        sudo apt-get install -y -- "${missing[@]}"
    fi
    if [[ -e "$prefix/current" ]]; then
        "$prefix/current/.venv/bin/python" - "$prefix" <<'PY'
import pathlib
import sys
import psutil

root = pathlib.Path(sys.argv[1]).resolve()
for process in psutil.process_iter(["name", "exe"]):
    try:
        if "qemu-system" in (process.info["name"] or ""):
            executable = pathlib.Path(process.exe()).resolve()
            if root in executable.parents:
                raise SystemExit("Stop managed emulator instances before installing another version")
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        continue
PY
    fi
    mkdir -p "$prefix/source"
    local source="$prefix/source/repository.git"
    if [[ ! -e "$source" ]]; then
        git clone --bare --filter=blob:none "$repository" "$source"
    else
        [[ $(git -C "$source" rev-parse --is-bare-repository) == true ]] || fail "Source directory is not a bare Git repository"
        [[ $(git -C "$source" remote get-url origin) == "$repository" ]] || fail "Unexpected source repository"
    fi
    git -C "$source" fetch --depth=1 origin "$ref"
    local revision release
    revision=$(git -C "$source" rev-parse --verify 'FETCH_HEAD^{commit}')
    release="$prefix/versions/$revision"
    if [[ -e "$release" ]]; then
        [[ $(git -C "$release" rev-parse HEAD) == "$revision" ]] || fail "Unexpected checkout at $release"
        [[ $(git -C "$release" rev-parse --show-toplevel) == "$release" ]] || fail "Version path is not its own checkout"
        [[ -z $(git -C "$release" status --porcelain --untracked-files=no) ]] || fail "Version has tracked local changes; refusing to overwrite"
        printf 'Resuming version %s\n' "$revision"
    else
        git -C "$source" worktree add --detach "$release" "$revision"
    fi
    git -C "$release" submodule update --init --recursive
    local file
    for file in harmony_gui.py requirements-gui.txt scripts/setup_qemu_worktree.py scripts/build_qemu.py hdc/build.py assets/browser/KurumiBrowser.hap; do
        [[ -f "$release/$file" ]] || fail "Required release file is missing: $file"
    done
    local complete="$release/.kurumi-build-complete"
    if [[ -f "$complete" ]]; then
        [[ $(<"$complete") == "$revision" ]] || fail "Invalid build completion marker"
        printf 'Reusing validated version %s without rebuilding\n' "$revision"
    else
        [[ ! -e "$prefix/current" || $(readlink -f "$prefix/current") != "$release" ]] || fail "Refusing to rebuild an active version without a completion marker; install another revision"
    (
        cd "$release"
        python3 -m venv .venv
        .venv/bin/python -m pip install -r requirements-gui.txt
        .venv/bin/python scripts/setup_qemu_worktree.py
        KURUMI_BUILD_JOBS="$jobs" .venv/bin/python scripts/build_qemu.py
        KURUMI_BUILD_JOBS="$jobs" .venv/bin/python hdc/build.py all
        workspace/qemu-7.1/build/qemu-system-x86_64 --version
        workspace/qemu-7.1/build/qemu-img --version
        hdc/bin/linux/hdc -v
        .venv/bin/python -c 'import imgui_bundle, PIL, psutil, mitmproxy'
    )
    fi
    mkdir -p "$prefix/data/runtime" "$prefix/data/logs"
    for file in runtime logs; do
        if [[ -L "$release/$file" ]]; then
            [[ $(readlink "$release/$file") == "$prefix/data/$file" ]] || fail "Unexpected $file symlink"
            continue
        fi
        if [[ -d "$release/$file" ]]; then
            rmdir "$release/$file" || fail "Release $file directory is not empty; refusing to replace it"
        fi
        ln -s "$prefix/data/$file" "$release/$file"
    done
    printf '%s\n' "$revision" > "$complete"
    local bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
    mkdir -p "$bin"
    [[ ( ! -e "$bin/kurumi" && ! -L "$bin/kurumi" ) || ( -f "$prefix/launcher" && "$bin/kurumi" -ef "$prefix/launcher" ) ]] || fail "Existing kurumi command will not be overwritten"
    # Quote paths as Bash literals so spaces and shell metacharacters remain data.
    {
        printf '#!/usr/bin/env bash\nset -euo pipefail\n'
        printf 'prefix=%q\n' "$prefix"
        printf 'exec 9>"$prefix/.install.lock"\nflock -sn 9 || { echo "Installation in progress" >&2; exit 1; }\n'
        printf 'cd "$prefix/current"\nexec .venv/bin/python harmony_gui.py "$@"\n'
    } > "$prefix/launcher"
    chmod 755 "$prefix/launcher"
    ln -sfn "$prefix/launcher" "$bin/kurumi"
    "$release/.venv/bin/python" - "$bin/kurumi" <<'PY'
import os
from pathlib import Path
import sys

command = sys.argv[1]
if "\n" in command or "\r" in command:
    raise SystemExit("Launcher path must not contain line breaks")
escaped = command.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`").replace("%", "%%")
destination = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "applications/kurumi.desktop"
destination.parent.mkdir(parents=True, exist_ok=True)
destination.write_text(
    '[Desktop Entry]\nType=Application\nName=HarmonyOS Emulator Manager - Kurumi\n'
    f'Exec="{escaped}"\nIcon=computer\nTerminal=false\nCategories=Development;\n',
    encoding="utf-8",
)
PY
    ln -s "$release" "$prefix/.current-$$"
    mv -Tf "$prefix/.current-$$" "$prefix/current"
    printf '[OK] Installed commit %s\nRun: %s/kurumi\n' "$revision" "$bin"
    [[ -r /dev/kvm && -w /dev/kvm ]] || printf '[!] KVM is unavailable to this user; emulation may be slow. No permissions were changed.\n'
}
main "$@"
