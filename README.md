# HarmonyOS Next Kurumi

A HarmonyOS NEXT emulator for security researchers, implemented based on reverse engineering of Huawei's official emulator, kernel, private protocols, and components, with support for Linux, Windows, Android, and eventually macOS hosts.

![Main Demo](imgs/screen1.png)

![SceneBoard Home Launcher Demo](imgs/screen2.png)

![Research Tools Demo - Syscall Tracing](imgs/screen3.png)

## About the project

The idea behind this project is to build an open and independent foundation for running HarmonyOS NEXT outside DevEco Studio. The work began by reverse engineering the custom QEMU implementation included with the Chinese version of Huawei's emulator, including its main `Emulator.exe` executable, libraries, drivers, and communication with the guest.

The Teleport transport protocol and the Express devices required for boot and graphics were reconstructed on top of QEMU 7.1. HDC was not reimplemented: the project prepares and builds the official client provided by OpenHarmony, preserving compatibility with the protocol used by the guest.

The current implementation provides:

- Boot support for the researcher version of the HarmonyOS NEXT image (with or without full root access)
- A reconstructed `virtio` Teleport Express device for QEMU
- An SDL and OpenGL graphical interface
- Touch, physical keyboard, and host clipboard support
- KVM acceleration on Linux and WHPX on Windows
- HDC, shell access, and file transfers between the host and guest
- User-mode networking without requiring TAP or a bridge
- Automatic ArkWeb, SceneBoard, and Kurumi Browser preparation during the first boot
- Guest startup, state, log, and shutdown management

The goal is to make it easier to use other images in the future, but current compatibility is tied to the image and partition layout found in the researched emulator.

## Project structure

| Path | Description |
| --- | --- |
| `third_party/qemu/` | Official QEMU 7.1 submodule pinned to the commit used during the research |
| `qemu-overlay/` | Teleport device and modified QEMU files |
| `scripts/` | Scripts for validating, preparing, and building QEMU |
| `harmony/` | Launcher, device configuration, runtime, and guest integration |
| `hdc/` | Builder for the official OpenHarmony HDC client on Linux and Windows |
| `research_ida_idbs/` | IDA databases used to reverse engineer the host emulator and guest graphics libraries |

The QEMU submodule remains clean. The project creates a worktree at `workspace/qemu-7.1` and applies the files registered in `qemu-overlay/manifest.json` to it. Replaced upstream files have their original hashes recorded in the manifest to prevent the overlay from being applied to an incompatible version.

## Building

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
  python3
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
  git make perl \
  mingw-w64-x86_64-gcc mingw-w64-x86_64-glib2 \
  mingw-w64-x86_64-libepoxy mingw-w64-x86_64-libslirp \
  mingw-w64-x86_64-meson mingw-w64-x86_64-ninja \
  mingw-w64-x86_64-pixman mingw-w64-x86_64-pkgconf \
  mingw-w64-x86_64-python mingw-w64-x86_64-SDL2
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

## HarmonyOS images

The user must provide the kernel, ramdisk, and QCOW2 images extracted from a compatible emulator installation. These files can be stored anywhere on the host and are associated with the project through a local JSON file:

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

## Running HarmonyOS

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

## First boot

`harmony start` begins preparing the guest in the background. The process waits for HDC, checks ArkWeb, extracts and installs `ArkWebCore.hap` when necessary, wakes the display, and waits for SceneBoard to release the desktop.

ArkWeb artifacts are obtained from the guest image itself and stored in `runtime/shared/`. They are reused on later boots when necessary. The `harmony browser` command waits for this preparation to finish and starts Kurumi Browser only after the compositor is stable.

Runtime logs are stored at:

```text
logs/harmony-serial.log
logs/harmony-qemu-console.log
logs/harmony-bootstrap.log
```

## Teleport reverse engineering

I want to emphasize that **the Teleport Express implementation in this project is not Huawei's original source code, nor is it claimed to be an identical reproduction.** It is a compatibility implementation built from behavior observed in the official emulator and guest.

The databases used during this research are organized under `research_ida_idbs/`. Host analysis used `Emulator.exe.i64`, `Huawei-Emulator-teleport.i64`, `Huawei-Emulator-teleport-eglimage.i64`, and `Huawei-Emulator-teleport-gbuffer.i64`.

Guest behavior was correlated with `HarmonyOS-libdgles.i64`, `HarmonyOS-libdisplay-composer-vendor.i64`, `HarmonyOS-render-service-base.i64`, and `HarmonyOS-libskia-canvaskit.i64`. The directory also preserves the `libdgles.z.so.i64` and `librender_service_base.z.so.i64` databases under the original guest library names. Execution traces and traffic observed in the VirtIO queues were used together with these databases.

Comments in the Teleport device identify the procedures recovered in IDA that were used as references for registers, RPCs, interrupts, synchronization, input, and graphical composition.

## Limitations (AKA: Still in Development)

The project still has a few limitations that I am working to resolve:

- Current compatibility depends on the researched x86-64 image and its partition layout
- Express drivers for the camera, microphone, battery, sensors, motion, and GPS have not been implemented yet
- The host-to-guest clipboard supports ASCII characters only
- Running Linux without KVM uses TCG and has considerably lower performance
- Need to begin developing the Android version (it is the next step), and yes, it is entirely possible
- Need to make it compatible with macOS
- Look for bugs (we probably have a lot of them)

![Logo](research_ida_idbs/wpp/wallpaperdefault.jpeg)
