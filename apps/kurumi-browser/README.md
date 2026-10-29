# Kurumi Browser

Kurumi Browser is the browser shipped with HarmonyOS Emulator Manager. It is a
Stage-model HarmonyOS application built with ArkUI and ArkWeb for HarmonyOS
5.1.0 (API 18).

## Current scope

- URL input with automatic HTTPS normalization
- DuckDuckGo search for text entered in the address field
- Project repository as the home page
- Back, forward, home, refresh, and stop commands
- Multiple persistent WebView tabs with private-tab isolation
- Inactive tabs suspend their WebView while preserving page state
- Persistent browsing history and favorites
- Downloads with live progress and failure reporting
- Persistent settings for home page, JavaScript, images, and web debugging
- Clear browsing history, cookies, and site storage from Settings
- Download history with destination paths and cancellation of active transfers
- Duck.ai shortcut and dedicated reusable tab (regular or private session)
- Loading progress and page title
- ArkWeb JavaScript and DOM storage support
- Network and page-load error feedback
- Phone, tablet, and 2-in-1 targets

The bundle identity is `io.github.keowu.kurumibrowser`. The entry point is
`entry/MainAbility` so the emulator manager can launch it through HDC.

Duck.ai runs as the official website in ArkWeb. JavaScript and site storage must
remain enabled for its chat interface; the browser warns before opening it when
JavaScript has been disabled. Availability of models and site features is
controlled by DuckDuckGo, not by this application.

On ArkWeb 5.1, Duck.ai's Lottie trim-path animation can stall the renderer after
sending a message. The browser omits that decorative modifier from animation
data on Duck.ai only. Chat requests and the service's security checks are not
modified. This compatibility adapter depends on the site's frontend layout and
may need maintenance when DuckDuckGo updates its animation library.

## Project-local toolchain

The emulator ships with `assets/browser/KurumiBrowser.hap`. Starting an instance
never downloads a toolchain or builds the browser. The guest preparation installs
the bundled HAP only when it is missing or its SHA-256 has changed.

`toolchain-downloads.json` reserves the Windows and Linux download URLs and
checksums for future automatic setup. They are deliberately unset and automatic
download is disabled. For now, rebuilding is optional and uses locally supplied
official archives as described below. No placeholder request is sent to Huawei.

The toolchain is installed under `.toolchain/`, which is ignored by Git. It
does not modify the system `PATH`, Java, Node.js, Hvigor, or the user profile.
Download the official HarmonyOS command-line tools ZIP for the current host.
If that package does not include Java, also download a JDK 17 archive for the same
host and architecture. Bootstrap both from PowerShell or a POSIX shell:

```text
python tools/bootstrap_toolchain.py /path/to/command-line-tools.zip /path/to/jdk-17.tar.gz
```

On Windows, use `py` instead of `python` when that is the registered Python
launcher. An expected digest can be enforced with `--sha256 DIGEST`.

The archives are extracted to a content-addressed directory and their executables
are recorded in `.toolchain/toolchain.json` using paths relative to this
project. The build script supports native wrappers on Linux and `.bat`/`.cmd`
wrappers on Windows. Bootstrap fails if Hvigor, Node.js, or Java would have to
come from a global installation. Tool caches and npm configuration are also
kept below `.toolchain/home`. On Linux, projects whose path contains spaces use
a temporary symlink while retaining their physical cache inside the project.

The reference toolchain is HarmonyOS Command Line Tools 5.1.1.850. It provides
the API 19 SDK and Hvigor 5.19.8 used to compile the application while keeping
API 18 as its compatible and target runtime.

## Build

The build uses the OpenHarmony development signing material bundled with the
SDK. It generates a project-specific release profile below
`.toolchain/signing`, signs the HAP, and verifies the resulting artifact.
Signing state is local developer data and must not be committed.

Build from this directory:

```bash
python3 tools/build.py
```

`tools/build.py` requires `.toolchain/toolchain.json`; it never resolves
Hvigor, Node.js, or Java from the host installation.

The expected output directory is:

```text
entry/build/default/outputs/default/
```

After a successful build, the signed artifact is also copied to the stable
runtime location:

```text
../../assets/browser/KurumiBrowser.hap
```

Pass `--no-publish` to retain the artifact only in the module output directory.

## Install in the emulator

After generating a signed HAP:

```bash
python3 tools/install.py --target 127.0.0.1:8711
```

The installer prefers a signed artifact and accepts an explicit path through
`--hap`. It first checks `assets/browser/KurumiBrowser.hap`, then the module
output directory. The repository HDC binary is selected from `linux` or
`windows` according to the host. `HARMONY_HDC` can point to another compatible
client.
