# HarmonyOS NEXT Kurumi

Manage HarmonyOS NEXT devices from a desktop interface. Download system images, create and configure instances, then use the built-in Research tools to inspect applications, processes, memory, files, and network traffic.

[Website](https://harmony.keowu.re/) | [Documentation](https://harmony.keowu.re/docs/)


https://github.com/user-attachments/assets/21d9e1f8-65b5-4975-8d5a-9a1505b4ae4f


![Kurumi desktop manager](imgs/screen1.png)

## Contents

- [Install and open the manager](#install-and-open-the-manager)
- [Using the GUI](#using-the-gui)
- [First boot](#first-boot)
- [Manual build](#manual-build)
- [Importing local images](#importing-local-images)
- [Command-line use](#command-line-use)
- [Project structure](#project-structure)
- [Tests](#tests)
- [About the project](#about-the-project)
- [Teleport reverse engineering](#teleport-reverse-engineering)
- [Development status](#development-status)
- [License](#license)

## Install and open the manager

Kurumi runs on Linux and Windows x86-64. Android and macOS hosts are planned.

| Host | Installation | Acceleration |
| --- | --- | --- |
| Linux x86-64 | Automated installer for Ubuntu 24.04; manual build on other distributions | KVM, with TCG fallback |
| Windows x86-64 | PowerShell installer with MSYS2 MINGW64 and native CPython | WHPX, with TCG fallback |
| macOS | Coming soon | Not yet supported |
| Android | Coming soon | Not yet supported |

The installers build QEMU, `qemu-img`, and HDC on the host and create an isolated Python environment for the GUI. They use the bundled Kurumi Browser HAP; the Huawei SDK is not required for normal installation or use. System images are downloaded separately through the GUI.

Obtain the repository first:

```bash
git clone https://github.com/keowu/HarmonyOS.git
cd HarmonyOS
```

Run the appropriate installer from the repository root in a regular, non-administrator terminal.

### Linux installer

The Linux installer targets Ubuntu 24.04 x86-64:

```bash
bash install.sh --install-deps
```

`--install-deps` allows the installer to request confirmation before installing missing system packages through `sudo`. Omit it if the dependencies are already installed. Use `--dry-run` to inspect the plan without installing anything.

After installation, open **HarmonyOS Emulator Manager - Kurumi** from the application menu, or run:

```bash
~/.local/bin/kurumi
```

This is the default command location; `XDG_BIN_HOME` can override it.

### Windows installer

Run from a 64-bit PowerShell session on Windows x64:

```powershell
.\install.ps1
```

The installer uses MSYS2 MINGW64 for native builds and CPython 3.12 for the GUI. It asks before installing missing dependencies. Use `-DryRun` to inspect the plan, `-NoInstallDependencies` to refuse dependency installation, or `-MsysRoot` to select an existing MSYS2 installation.

After installation, open **HarmonyOS Emulator Kurumi** from the Start menu, or run the `bin\kurumi.cmd` command inside the installation directory. The default directory is `%LOCALAPPDATA%\Kurumi`.

Both installers accept a custom installation prefix and require a path without whitespace. They preserve local runtime data between versions and refuse to overwrite a version that requires rebuilding while it is selected as the active installation.

For a development checkout or a manually managed toolchain, see [Manual build](#manual-build).

## Using the GUI

The normal workflow is **Downloads > Images > Instances**. Download and prepare a system image once, then select it when creating an instance.

### Download a system image

1. Open **Downloads** and select **New Download**.
2. Choose a version and architecture from the catalog, then select **Download**.
3. Follow progress in Downloads. Transfers can be paused, resumed, or cancelled; cancelled records can be removed.

The catalog comes exclusively from `downloads.json`. Kurumi verifies each downloaded part and the assembled ZIP against its SHA-256 checksum before extracting the package. For the supported x86-64 API 18 image, it also builds the runtime ramdisk from the original image files. A download is marked complete only after extraction and preparation succeed.

The catalog currently provides **HarmonyOS 5.1.0(18) x86-64** for running instances and **HarmonyOS 5.0.5(17) ARM64** for download only. ARM64 guest boot is not supported yet.

### Create and start an instance

1. Open **Images > Installed** and confirm that the downloaded image is present. **Images > Available** shows the catalog entries and their download state.
2. Open **Instances > New Instance**.
3. In the **Images** tab, select the installed system image. Configure the name, resolution, CPU, memory, and other instance settings, then save.
4. Select **Start** in the instance row.

Kurumi creates private QCOW2 overlays backed by the installed raw `.img` files, together with a separate cache disk. The original system image files remain shared; each instance keeps its own disk changes. Userdata is expanded during boot.

If a previously downloaded supported image has no prepared runtime ramdisk, use **Prepare image** in **Images > Installed**. This uses the existing local files without downloading the package again.

![HarmonyOS guest running the SceneBoard launcher](imgs/screen2.png)

### Research tools

With the instance running, open **Research**, select the target instance, and choose a tool from **Runtime**, **Analysis**, or **Workflow**.

- Inspect and manage applications, processes, and files.
- Trace syscalls, inspect memory, and examine crash reports and logs.
- Capture network packets and inspect HTTP requests and responses.
- Create snapshots, record the screen, send input, and inspect ArkUI elements.

**Network Monitor** can export packet captures. **HTTP Proxy** provides request and response inspection; HTTPS decryption requires installing the generated CA in the guest. Use the proxy's certificate controls to copy it to the guest Downloads directory and open Certificate Manager.

![Syscall Tracing in the Research workspace](imgs/screen3.png)

### First boot

Starting an instance from the GUI or with `harmony start` begins preparing the guest in the background. The process waits for HDC, installs the custom wallpapers when needed, wakes and unlocks the display, checks and installs ArkWeb and Kurumi Browser, initializes the virtual keyboard, and configures guest networking.

ArkWeb artifacts are obtained from the guest image itself and stored in `runtime/shared/`. They are reused on later boots when necessary. The `harmony browser` command waits for this preparation to finish and starts Kurumi Browser only after the compositor is stable.

Runtime logs are stored at:

```text
logs/harmony-serial.log
logs/harmony-qemu-console.log
logs/harmony-bootstrap.log
```

## Manual build

Use this path when developing the emulator or managing the toolchain yourself. The installers above handle these steps for normal installation.

Initialize QEMU after obtaining the repository:

```bash
git submodule update --init --recursive
```

### Linux

The build was developed on x86-64 Ubuntu. On Ubuntu 24.04, install:

```bash
sudo apt-get update
sudo apt-get install -y \
  build-essential cmake git libepoxy-dev libglib2.0-dev libpixman-1-dev \
  libsdl2-dev libslirp-dev libusb-1.0-0-dev meson ninja-build perl pkg-config \
  python3 python3-venv python3-pip libgl1 libegl1 libx11-6 \
  libxcursor1 libxi6 libxinerama1 libxrandr2 wmctrl ffmpeg
```

Prepare and build QEMU:

```bash
python3 scripts/setup_qemu_worktree.py
python3 scripts/build_qemu.py
```

Build HDC:

```bash
python3 hdc/build.py all
```

KVM is selected automatically when the user has read and write access to `/dev/kvm`. Without it, the project uses TCG, which works but is considerably slower.

### Windows

The Windows build uses the MSYS2 `MINGW64` shell. Install the QEMU dependencies with:

```bash
pacman -S --needed \
  git make perl diffutils patch tar ca-certificates \
  mingw-w64-x86_64-gcc mingw-w64-x86_64-glib2 \
  mingw-w64-x86_64-libepoxy mingw-w64-x86_64-libslirp \
  mingw-w64-x86_64-meson mingw-w64-x86_64-ninja \
  mingw-w64-x86_64-pixman mingw-w64-x86_64-pkgconf \
  mingw-w64-x86_64-python mingw-w64-x86_64-SDL2 \
  mingw-w64-x86_64-libusb mingw-w64-x86_64-libuv \
  mingw-w64-x86_64-openssl mingw-w64-x86_64-lz4 mingw-w64-x86_64-ffmpeg
```

From the same shell, prepare and build QEMU and HDC:

```bash
python scripts/setup_qemu_worktree.py
python scripts/build_qemu.py
python hdc/build.py all
```

If MSYS2 is not installed yet, the HDC builder can prepare the environment through `winget`:

```bash
python hdc/build.py all --install-system
```

The scripts look for MSYS2 at `C:\msys64` and `C:\tools\msys64`. A different installation can be specified through the `MSYS2_ROOT` environment variable.

The resulting binaries are created at:

```text
workspace/qemu-7.1/build/qemu-system-x86_64
hdc/bin/linux/hdc
```

On Windows, the corresponding names are `qemu-system-x86_64.exe` and `hdc/bin/windows/hdc.exe`.

### Open the GUI from a checkout

After building the native tools, create the GUI environment on Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-gui.txt
.venv/bin/python harmony_gui.py
```

On Windows, use native CPython 3.12 from PowerShell for the GUI environment, not the MSYS2 build interpreter:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-gui.txt
$env:MSYS2_ROOT = 'C:\msys64'
$env:PATH = "$env:MSYS2_ROOT\mingw64\bin;$env:PATH"
.\.venv\Scripts\python.exe harmony_gui.py
```

Adjust `MSYS2_ROOT` if MSYS2 is installed elsewhere. These environment assignments apply only to the current PowerShell session. Kurumi Browser is already provided at `assets/browser/KurumiBrowser.hap`; rebuilding it is optional and documented in [the browser README](apps/kurumi-browser/README.md).

## Importing local images

Downloading through the GUI is the normal path. To use prepared files already on the host, choose **Import Image Set** in Images to open the instance form, then select **Import files manually** in its Images tab and provide the kernel, runtime ramdisk, and disk paths.

The CLI also accepts a local JSON configuration containing paths to a compatible kernel, prepared runtime ramdisk, and QCOW2 disks. These files can be stored anywhere on the host:

```json
{
  "images": {
    "kernel": "/path/to/bzImage",
    "ramdisk": "/path/to/ramdisk-generic.img",
    "system": "/path/to/system.img.qcow2",
    "vendor": "/path/to/vendor.img.qcow2",
    "sys_prod": "/path/to/sys_prod.img.qcow2",
    "userdata": "/path/to/userdata.img.qcow2",
    "cache": "/path/to/cache.img.qcow2"
  }
}
```

Relative paths are resolved from the JSON file's directory. The five QCOW2 partitions are attached in the same order observed in the official emulator. Changing this order changes the guest's disk mapping and will probably prevent it from booting.

Validate the configuration before booting:

```bash
python3 -m harmony validate device.json
```

## Command-line use

Start the emulator from the repository root:

```bash
python3 -m harmony start device.json
```

The launcher selects KVM, TCG, or WHPX for the current host, starts QEMU, and records the process in `runtime/state.json`. By default, HDC is forwarded from `127.0.0.1:8711` to port `5555` in the guest.

A different port can be used when the default port is already occupied:

```bash
python3 -m harmony start device.json --hdc-port 8712
```

The main runtime commands are:

```bash
python3 -m harmony status
python3 -m harmony wait
python3 -m harmony wake
python3 -m harmony prepare
python3 -m harmony browser
python3 -m harmony shell
python3 -m harmony stop
```

You can also run a command inside the guest or transfer files through HDC:

```bash
python3 -m harmony shell uname -a
python3 -m harmony send local.bin /data/local/tmp/local.bin
python3 -m harmony recv /data/log/example.log ./example.log
```

Use `python3 -m harmony <command> --help` to inspect arguments and timeouts. On Windows, replace `python3` with `python` according to the installed environment.

The physical keyboard is forwarded to HarmonyOS while the emulator window has focus. `Ctrl+V` sends the ASCII contents of the host clipboard as keyboard events. Unicode characters are not yet supported through this path.

## Project structure

| Path | Description |
| --- | --- |
| `harmony_gui.py` | Desktop application entry point |
| `gui/` | GUI coordinator, image library, Research tools, and manager backend |
| `gui/views/` | Screen layouts, Research tool views, dialogs, and shared widgets |
| `harmony/` | Launcher, device configuration, runtime, and guest integration |
| `third_party/qemu/` | Official QEMU 7.1 submodule pinned to the commit used during the research |
| `qemu-overlay/` | Teleport device and modified QEMU files |
| `hdc/` | Builder for the official OpenHarmony HDC client on Linux and Windows |
| `scripts/` | QEMU build tools, installation validation, publication, and recovery helpers |
| `apps/kurumi-browser/` | Kurumi Browser source and project-local build tools |
| `assets/` | Boot artwork, wallpapers, and the prebuilt browser HAP |
| `gui/assets/` | Interface artwork, fonts, and icons |
| `imgs/` | Screenshots used in this README |
| `downloads.json` | System image catalog, release URLs, sizes, and SHA-256 checksums |
| `install.sh` / `install.ps1` | Source installers for Linux and Windows |
| `tests/` | Regression tests grouped by subsystem |
| `research_ida_idbs/` | IDA databases used to reverse engineer the host emulator and guest graphics libraries |

The QEMU submodule remains clean. The project creates a worktree at `workspace/qemu-7.1` and applies the files registered in `qemu-overlay/manifest.json` to it. Replaced upstream files have their original hashes recorded in the manifest to prevent the overlay from being applied to an incompatible version.

Generated files are kept in ignored directories: `workspace/` for the QEMU worktree and build, `hdc/work/` and `hdc/bin/` for HDC, and `runtime/` and `logs/` for local state and execution output. Do not move or remove image backing files while an instance depends on them.

## Tests

Run the Python regression suite on Linux from the repository root with the GUI environment:

```bash
.venv/bin/python -m unittest discover -s tests
```

Tests are grouped under `tests/downloads/`, `tests/installers/`, `tests/mcp_tools/`, `tests/runtime/`, and `tests/ui/`. Some checks require optional dependencies or host-specific tools. PowerShell checks must also be run in a Windows environment before treating the native installer as validated. The browser keeps its own tests under `apps/kurumi-browser/tests/`.

## About the project

Kurumi is an independent project for running HarmonyOS NEXT outside DevEco Studio. The work began by reverse engineering the custom QEMU implementation included with the Chinese version of Huawei's emulator, including its main `Emulator.exe` executable, libraries, drivers, and communication with the guest.

The Teleport transport protocol and the Express devices required for boot and graphics were reconstructed on top of QEMU 7.1. HDC was not reimplemented: the project prepares and builds the official client provided by OpenHarmony, preserving compatibility with the protocol used by the guest.

The emulator provides:

- A reconstructed `virtio` Teleport Express device with SDL and OpenGL graphics
- Boot support for the researched HarmonyOS NEXT image, with or without full root access
- Touch input, physical keyboard input, and host clipboard support
- KVM acceleration on Linux and WHPX on Windows, with TCG fallback
- HDC shell access and file transfers between the host and guest
- User-mode networking without requiring TAP or a bridge
- Automatic ArkWeb, SceneBoard, and Kurumi Browser preparation during first boot
- Guest startup, state, log, and shutdown management

Current compatibility is tied to the image and partition layout found in the researched emulator.

## Teleport reverse engineering

I want to emphasize that **the Teleport Express implementation in this project is not Huawei's original source code, nor is it claimed to be an identical reproduction.** It is a compatibility implementation built from behavior observed in the official emulator and guest.

The databases used during this research are organized under `research_ida_idbs/`. Host analysis used `Emulator.exe.i64`, `Huawei-Emulator-teleport.i64`, `Huawei-Emulator-teleport-eglimage.i64`, and `Huawei-Emulator-teleport-gbuffer.i64`.

Guest behavior was correlated with `HarmonyOS-libdgles.i64`, `HarmonyOS-libdisplay-composer-vendor.i64`, `HarmonyOS-render-service-base.i64`, and `HarmonyOS-libskia-canvaskit.i64`. The directory also preserves the `libdgles.z.so.i64` and `librender_service_base.z.so.i64` databases under the original guest library names. Execution traces and traffic observed in the VirtIO queues were used together with these databases.

Comments in the Teleport device identify the procedures recovered in IDA that were used as references for registers, RPCs, interrupts, synchronization, input, and graphical composition.

## Development status

Kurumi is under active development. The following areas remain incomplete:

- Current compatibility depends on the researched x86-64 image and its partition layout
- Express drivers for the camera, microphone, battery, sensors, motion, and GPS have not been implemented yet
- The host-to-guest clipboard supports ASCII characters only
- Running without hardware acceleration uses TCG and has considerably lower performance
- Android and macOS host support is planned but not available yet

![Logo](assets/wpp/wallpaperdefault.jpeg)

## License

HarmonyOS NEXT Kurumi was created by Keowu.

The original Kurumi source code, including the desktop manager, installer scripts,
Kurumi Browser source, and new Teleport Express implementation, is licensed under
the [GNU General Public License, version 2 only](LICENSE), unless a file states
otherwise. Keep the existing copyright and license notices in distributed copies
and identify modified files and the dates of those changes as required by the GPL.

QEMU and other third-party components retain their own licenses and notices.
Modified upstream files in `qemu-overlay/replace/` retain their upstream notices.
This license does not grant rights to redistribute HarmonyOS system images,
third-party artwork or trademarks, or third-party material in the research
databases. Redistribution of those materials is subject to their own terms.
