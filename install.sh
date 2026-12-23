#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Copyright (C) Keowu

set -Eeuo pipefail

fail() { printf '[X] %s\n' "$*" >&2; exit 1; }
git() { command git -c core.autocrlf=false -c core.eol=lf "$@"; }
select_supported_python() {
    local version=$1 major minor
    [[ "$version" =~ ^([0-9]+)\.([0-9]+)(\.|$) ]] || fail "Cannot identify Python version: $version"
    major=${BASH_REMATCH[1]}
    minor=${BASH_REMATCH[2]}
    if (( major > 3 || (major == 3 && minor > 14) )); then
        printf '3.14\n'
    elif (( major == 3 && minor >= 10 )); then
        printf '%s.%s\n' "$major" "$minor"
    else
        fail "Python 3.10 through 3.14 is required to build the GUI (found $version)"
    fi
}
package_installed() {
    if [[ "${package_format:-dpkg}" == rpm ]]; then
        command -v rpm >/dev/null && rpm -q --quiet "$1"
        return
    fi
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
Install Kurumi from source on Ubuntu 24.04 or Fedora x86-64.
QEMU and HDC are built locally. The browser uses the bundled HAP.
--install-deps  Allow apt/dnf dependency installation (confirmation required)
--dry-run       Print the installation plan without changing the system
HELP
}

main() {
    local prefix="${XDG_DATA_HOME:-$HOME/.local/share}/kurumi"
    local ref=main jobs="" install_deps=0 dry_run=0
    local repository=https://github.com/RT-official/HarmonyOSorumi.git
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
    local ID="" VERSION_ID="" package_manager package_format distro_name venv_python=python3
    . /etc/os-release
    case "$ID:$VERSION_ID" in
        ubuntu:24.04)
            package_manager=apt
            package_format=dpkg
            distro_name="Ubuntu 24.04"
            local packages=(
                build-essential cmake git curl ca-certificates libepoxy-dev libglib2.0-dev
                libpixman-1-dev libsdl2-dev libslirp-dev libusb-1.0-0-dev meson ninja-build
                perl pkg-config python3 python3-dev python3-venv python3-pip libgl1 libegl1 libx11-6
                libxcursor1 libxi6 libxinerama1 libxrandr2 wmctrl ffmpeg
            )
            ;;
        fedora:*)
            package_manager=dnf
            package_format=rpm
            distro_name="Fedora $VERSION_ID"
            local system_python_version supported_python_version python_package python_devel_package
            system_python_version=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
            supported_python_version=$(select_supported_python "$system_python_version")
            python_package="python$supported_python_version"
            python_devel_package="${python_package}-devel"
            venv_python=$python_package
            local packages=(
                gcc gcc-c++ make cmake git curl ca-certificates libepoxy-devel glib2-devel
                pixman-devel SDL2-devel libslirp-devel libusb1-devel meson ninja-build
                perl pkgconf-pkg-config python3 python3-pip "$python_package" "$python_devel_package" mesa-libGL mesa-libEGL libX11
                libXcursor libXi libXinerama libXrandr wmctrl ffmpeg-free
            )
            ;;
        *) fail "This installer supports Ubuntu 24.04 and Fedora on x86-64; detected ${PRETTY_NAME:-$ID}" ;;
    esac
    if [[ -z "$jobs" ]]; then
        local cores memory_jobs
        cores=$(getconf _NPROCESSORS_ONLN)
        memory_jobs=$(awk '/MemAvailable:/ {print int($2 / 1572864)}' /proc/meminfo)
        (( memory_jobs > 0 )) || memory_jobs=1
        jobs=$cores
        (( jobs <= memory_jobs )) || jobs=$memory_jobs
        (( jobs <= 8 )) || jobs=8
    fi
    printf 'Distribution: %s\nRepository: %s\nReference: %s\nDestination: %s\nPython: %s\nBuild jobs: %s\n' "$distro_name" "$repository" "$ref" "$prefix" "$venv_python" "$jobs"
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
        if [[ "$package_manager" == apt ]]; then
            sudo apt-get update
            sudo apt-get install -y -- "${missing[@]}"
        else
            local dnf_command
            dnf_command=$(command -v dnf || command -v dnf5) || fail "dnf or dnf5 is required to install Fedora dependencies"
            sudo "$dnf_command" install -y "${missing[@]}"
        fi
    fi
    if [[ -e "$prefix/.install-transaction.json" ]]; then
        python3 "$prefix/installation_support.py" --recover --prefix "$prefix"
    fi
    if [[ -e "$prefix/current" ]]; then
        python3 - "$prefix" <<'PY'
import pathlib
import sys

def require_idle_installation(root, proc=pathlib.Path('/proc')):
    root = root.resolve()
    for process in proc.iterdir():
        if not process.name.isdigit():
            continue
        try:
            executable = (process / 'exe').readlink()
            if not executable.is_absolute():
                executable = process / executable
            executable = executable.resolve()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if executable.name.startswith('qemu-system') and root in executable.parents:
            raise SystemExit('Stop managed emulator instances before installing another version')

require_idle_installation(pathlib.Path(sys.argv[1]))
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
    for file in harmony_gui.py requirements-gui.txt scripts/setup_qemu_worktree.py scripts/build_qemu.py scripts/validate_installation.py scripts/publish_installation.py hdc/build.py assets/browser/KurumiBrowser.hap; do
        [[ -f "$release/$file" ]] || fail "Required release file is missing: $file"
    done
    local complete="$release/.kurumi-build-complete"
    if [[ -f "$release/.venv/bin/python" ]] && python3 "$release/scripts/validate_installation.py" --root "$release"; then
        printf 'Reusing validated version %s without rebuilding\n' "$revision"
    else
        [[ ! -e "$prefix/current" || $(readlink -f "$prefix/current") != "$release" ]] || fail "Refusing to rebuild an active version; install another revision to repair it safely"
        rm -f -- "$complete"
    (
        cd "$release"
        "$venv_python" -m venv .venv
        .venv/bin/python -m pip install -r requirements-gui.txt
        .venv/bin/python scripts/setup_qemu_worktree.py
        KURUMI_BUILD_JOBS="$jobs" .venv/bin/python scripts/build_qemu.py
        KURUMI_BUILD_JOBS="$jobs" .venv/bin/python hdc/build.py all
        workspace/qemu-7.1/build/qemu-system-x86_64 --version
        workspace/qemu-7.1/build/qemu-img --version
        hdc/bin/linux/hdc -v
        .venv/bin/python -c 'import imgui_bundle, PIL, psutil, mitmproxy'
        .venv/bin/python scripts/validate_installation.py --root "$release"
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
    python3 "$release/scripts/publish_installation.py" --mark "$complete" --revision "$revision"
    local bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
    mkdir -p "$bin"
    [[ ( ! -e "$bin/kurumi" && ! -L "$bin/kurumi" ) || ( -f "$prefix/launcher" && "$bin/kurumi" -ef "$prefix/launcher" ) ]] || fail "Existing kurumi command will not be overwritten"
    local publication
    publication=$(mktemp -d "$prefix/.publish-XXXXXXXX")
    trap "rm -rf -- $(printf '%q' "$publication")" EXIT
    # Quote paths as Bash literals so spaces and shell metacharacters remain data.
    {
        printf '#!/usr/bin/env bash\nset -euo pipefail\n'
        printf 'prefix=%q\n' "$prefix"
        printf 'exec 9>"$prefix/.install.lock"\n'
        printf 'if [[ -e "$prefix/.install-transaction.json" ]]; then\nflock -n 9 || { echo "Installation in progress" >&2; exit 1; }\npython3 "$prefix/installation_support.py" --recover --prefix "$prefix"\nfi\n'
        printf 'flock -sn 9 || { echo "Installation in progress" >&2; exit 1; }\n'
        printf '[[ ! -e "$prefix/.install-transaction.json" ]] || { echo "Installation recovery is required" >&2; exit 1; }\n'
        printf 'cd "$prefix/current"\nexec .venv/bin/python harmony_gui.py "$@"\n'
    } > "$publication/launcher"
    chmod 755 "$publication/launcher"
    ln -s "$prefix/launcher" "$publication/kurumi"
    python3 - "$bin/kurumi" "$publication/kurumi.desktop" "$prefix/current/gui/assets/harmony-emulator.png" <<'PY'
from pathlib import Path
import sys

command, desktop, icon = sys.argv[1:]
if any("\n" in path or "\r" in path for path in (command, icon)):
    raise SystemExit("Desktop entry paths must not contain line breaks")
# Exec argument quoting is decoded after Desktop Entry string escaping.
argument = ''.join('\\' + character if character in '\\"`$' else character for character in command)
escaped = ('"' + argument + '"').replace('\\', '\\\\').replace('%', '%%')
icon = icon.replace('\\', '\\\\')
destination = Path(desktop)
destination.write_text(
    '[Desktop Entry]\nType=Application\nName=HarmonyOS Emulator Manager - Kurumi\n'
    f'Exec=/bin/bash -- {escaped}\nIcon={icon}\nStartupWMClass=kurumi\n'
    'Terminal=false\nCategories=Development;\n',
    encoding="utf-8",
)
PY
    ln -s "$release" "$publication/current"
    python3 "$release/scripts/publish_installation.py" --platform linux --prefix "$prefix" --staging "$publication" \
        --bin "$bin" --desktop "${XDG_DATA_HOME:-$HOME/.local/share}/applications/kurumi.desktop"
    rm -rf -- "$publication" || printf '[!] Could not remove staging directory: %s\n' "$publication" >&2
    trap - EXIT
    printf '[OK] Installed commit %s\nRun: %s/kurumi\n' "$revision" "$bin"
    [[ -r /dev/kvm && -w /dev/kvm ]] || printf '[!] KVM is unavailable to this user; emulation may be slow. No permissions were changed.\n'
}
main "$@"
