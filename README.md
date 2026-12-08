# HarmonyOS NEXT Kurumi

An independent HarmonyOS NEXT emulator and desktop research environment. Use the GUI to manage system images and instances, inspect the guest, and collect traces and captures.

**[Read the documentation](https://harmony.keowu.re/docs/)** for system requirements, setup, first boot, and Research workflows. | [Project website](https://harmony.keowu.re/)

https://github.com/user-attachments/assets/21d9e1f8-65b5-4975-8d5a-9a1505b4ae4f

![Kurumi desktop manager](imgs/screen1.png)

## Quick install

Run the installer from a regular terminal, not as root or Administrator. Both installers build QEMU and HDC locally. No Huawei SDK is required.

### Linux (Ubuntu 24.04 x86-64)

```bash
curl -fsSL https://raw.githubusercontent.com/keowu/HarmonyOS/main/install.sh | bash -s -- --install-deps
```

### Windows (x64 PowerShell)

```powershell
irm https://raw.githubusercontent.com/keowu/HarmonyOS/main/install.ps1 | iex
```

Review the [Linux](install.sh) or [Windows](install.ps1) installer before running it. After installing, follow the [first-instance guide](https://harmony.keowu.re/docs/getting-started/first-instance/).

<details>
<summary>More screenshots</summary>

![HarmonyOS guest running the SceneBoard launcher](imgs/screen2.png)

![Syscall Tracing in the Research workspace](imgs/screen3.png)

</details>

## About the project

Kurumi runs HarmonyOS NEXT outside DevEco Studio. It combines a custom QEMU 7.1 build, the official OpenHarmony HDC client, a desktop manager, and the bundled Kurumi Browser. The Teleport Express device was reconstructed from behavior observed in Huawei's emulator and guest.

<details>
<summary>Teleport reverse engineering</summary>

I want to emphasize that **the Teleport Express implementation in this project is not Huawei's original source code, nor is it claimed to be an identical reproduction.** It is a compatibility implementation built from behavior observed in the official emulator and guest.

The databases used during this research are organized under `research_ida_idbs/`. Host analysis used `Emulator.exe.i64`, `Huawei-Emulator-teleport.i64`, `Huawei-Emulator-teleport-eglimage.i64`, and `Huawei-Emulator-teleport-gbuffer.i64`.

Guest behavior was correlated with `HarmonyOS-libdgles.i64`, `HarmonyOS-libdisplay-composer-vendor.i64`, `HarmonyOS-render-service-base.i64`, and `HarmonyOS-libskia-canvaskit.i64`. The directory also preserves the `libdgles.z.so.i64` and `librender_service_base.z.so.i64` databases under the original guest library names. Execution traces and traffic observed in the VirtIO queues were used together with these databases.

Comments in the Teleport device identify the procedures recovered in IDA that were used as references for registers, RPCs, interrupts, synchronization, input, and graphical composition.

</details>

## Development status

- **Hosts:** Linux and Windows x86-64. macOS and Android support is planned.
- **Guest images:** Boot support targets HarmonyOS 5.1.0 (API 18) x86-64 and its partition layout. The ARM64 image is not bootable in Kurumi.
- **Guest integration:** Camera, microphone, battery, motion sensors, and GPS are not implemented. Host-to-guest clipboard input is ASCII-only.
- **Performance:** Hardware acceleration is recommended. The TCG fallback is slower.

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
