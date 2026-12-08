# SPDX-License-Identifier: GPL-2.0-only
# Copyright (C) Keowu

[CmdletBinding()]
param(
    [string]$Prefix = "",
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._/-]*$')]
    [string]$Ref = "main",
    [ValidateRange(1, 256)]
    [int]$Jobs = 2,
    [string]$MsysRoot = $env:MSYS2_ROOT,
    [switch]$NoInstallDependencies,
    [switch]$DryRun
)

function Invoke-KurumiInstall {
    $ErrorActionPreference = "Stop"
    Set-StrictMode -Version Latest
    $nl = [Environment]::NewLine
    if ($Ref.Contains("..")) { throw "Invalid Git reference" }
    if (-not $DryRun) {
        if ($env:OS -ne "Windows_NT") { throw "This installer requires Windows x64" }
        if (-not [Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
            throw "Use a 64-bit PowerShell session on Windows x64"
        }
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw "Run from a regular PowerShell session, not as Administrator"
        }
    }
    if (-not $Prefix) {
        if (-not $env:LOCALAPPDATA) { throw "LOCALAPPDATA is unavailable; specify -Prefix" }
        $Prefix = Join-Path $env:LOCALAPPDATA "Kurumi"
    }
    if ($Prefix.Contains([string][char]10) -or $Prefix.Contains([string][char]13) -or -not [IO.Path]::IsPathRooted($Prefix)) {
        throw "Prefix must be an absolute local directory without line breaks"
    }
    $Prefix = [IO.Path]::GetFullPath($Prefix).TrimEnd('\', '/')
    if (-not $Prefix -or $Prefix -eq [IO.Path]::GetPathRoot($Prefix).TrimEnd('\', '/')) {
        throw "Cannot install at the filesystem root"
    }
    if ($Prefix.StartsWith('\\')) { throw "Network installation paths are not supported" }
    $buildPath = $Prefix -replace '^[A-Za-z]:', ''
    if ($buildPath -match '[\s:]') {
        throw "QEMU requires a prefix without whitespace. Specify -Prefix with a writable path such as C:\Kurumi"
    }
    Write-Host "Target: Windows x64"
    Write-Host "Repository: https://github.com/keowu/HarmonyOS.git"
    Write-Host "Reference: $Ref"
    Write-Host "Destination: $Prefix"
    Write-Host "Build jobs: $Jobs"
    Write-Host "Build QEMU, qemu-img and HDC using MSYS2 MINGW64."
    Write-Host "Use native CPython 3.12 for the GUI. No Huawei SDK is required."
    if ($DryRun) { return }

    function Invoke-Native([string]$File, [string[]]$Arguments) {
        & $File @Arguments | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "$File failed with exit code $LASTEXITCODE" }
    }
    function Confirm-Dependency([string]$Description) {
        if ($NoInstallDependencies) { throw "Missing dependencies: $Description" }
        $answer = Read-Host "$Description. Proceed? [y/N]"
        if ($answer -notin @("y", "Y")) { throw "Dependency installation cancelled" }
    }
    function Find-Msys {
        foreach ($candidate in @($MsysRoot, "C:\msys64", "C:\tools\msys64")) {
            if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate "usr\bin\bash.exe"))) {
                return [IO.Path]::GetFullPath($candidate)
            }
        }
        return $null
    }
    function Find-Python {
        $candidates = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
            (Join-Path $env:ProgramFiles "Python312\python.exe")
        )
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($launcher) {
            try {
                $found = & $launcher.Source -3.12 -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $found) { $candidates += [string]$found }
            } catch { }
        }
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath $candidate) {
                try {
                    & $candidate -c "import struct,sys; sys.exit(0 if sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8 else 1)" 2>$null
                    if ($LASTEXITCODE -eq 0) { return $candidate }
                } catch { }
            }
        }
        return $null
    }

    New-Item -ItemType Directory -Path $Prefix -Force | Out-Null
    $lock = $null
    $transcript = $false
    $environment = @{}
    foreach ($name in @("MSYSTEM", "CHERE_INVOKING", "KURUMI_BUILD_JOBS", "KURUMI_INSTALL_RELEASE", "KURUMI_BUILD_DEPENDENCIES_READY", "MSYS2_ROOT")) {
        $environment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    }
    try {
        try {
            $lock = [IO.File]::Open((Join-Path $Prefix ".install.lock"), "OpenOrCreate", "ReadWrite", "None")
        } catch { throw "Another installation or GUI session is active: $($_.Exception.Message)" }
        $logs = Join-Path $Prefix "install-logs"
        New-Item -ItemType Directory -Path $logs -Force | Out-Null
        $log = Join-Path $logs ("install-{0}-{1}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $PID)
        Start-Transcript -LiteralPath $log | Out-Null
        $transcript = $true
        foreach ($process in @(Get-CimInstance Win32_Process -Filter "Name LIKE 'qemu-system%'")) {
            if ($process.ExecutablePath -and $process.ExecutablePath.StartsWith($Prefix + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw "Stop managed emulator instances before installing another version"
            }
        }
        $msys = Find-Msys
        $python = Find-Python
        if (-not $msys -or -not $python) {
            if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
                throw "Install MSYS2 and CPython 3.12 x64, or install App Installer to obtain winget"
            }
            if (-not $msys) {
                Confirm-Dependency "Install MSYS2 through winget (Windows may request elevation)"
                Invoke-Native "winget.exe" @("install", "--id", "MSYS2.MSYS2", "--exact", "--source", "winget",
                    "--accept-source-agreements", "--accept-package-agreements")
                $msys = Find-Msys
            }
            if (-not $python) {
                Confirm-Dependency "Install CPython 3.12 x64 for this user through winget"
                Invoke-Native "winget.exe" @("install", "--id", "Python.Python.3.12", "--exact", "--source", "winget",
                    "--scope", "user", "--architecture", "x64", "--accept-source-agreements", "--accept-package-agreements")
                $python = Find-Python
            }
        }
        if (-not $msys -or -not $python) { throw "MSYS2 or CPython was not found. Restart PowerShell or specify -MsysRoot" }
        if (Test-Path -LiteralPath (Join-Path $Prefix ".install-transaction.json")) {
            Invoke-Native $python @((Join-Path $Prefix "installation_support.py"), "--recover", "--prefix", $Prefix)
        }
        $bash = Join-Path $msys "usr\bin\bash.exe"
        $git = Join-Path $msys "usr\bin\git.exe"
        $env:MSYSTEM = "MINGW64"
        $env:CHERE_INVOKING = "1"
        $env:MSYS2_ROOT = $msys
        $env:KURUMI_BUILD_JOBS = [string]$Jobs
        $shellDirectory = Join-Path $Prefix "install-scripts"
        New-Item -ItemType Directory -Path $shellDirectory -Force | Out-Null
        function Invoke-Msys([string]$Code) {
            $script = Join-Path $shellDirectory ("step-" + [guid]::NewGuid().ToString("N") + ".sh")
            $content = "set -euo pipefail" + [char]10 + 'export PATH=/mingw64/bin:/usr/bin:$PATH' + [char]10 + $Code.Replace($nl, [string][char]10) + [char]10
            [IO.File]::WriteAllText($script, $content, (New-Object Text.UTF8Encoding($false)))
            try { Invoke-Native $bash @("-l", ($script -replace '\\', '/')) }
            finally { Remove-Item -LiteralPath $script -Force }
        }
        $packages = @(
            "git", "make", "perl", "diffutils", "patch", "tar", "ca-certificates",
            "mingw-w64-x86_64-gcc", "mingw-w64-x86_64-glib2", "mingw-w64-x86_64-libepoxy",
            "mingw-w64-x86_64-libslirp", "mingw-w64-x86_64-meson", "mingw-w64-x86_64-ninja",
            "mingw-w64-x86_64-pixman", "mingw-w64-x86_64-pkgconf", "mingw-w64-x86_64-python",
            "mingw-w64-x86_64-SDL2", "mingw-w64-x86_64-libusb", "mingw-w64-x86_64-libuv",
            "mingw-w64-x86_64-openssl", "mingw-w64-x86_64-lz4", "mingw-w64-x86_64-ffmpeg"
        )
        $packageList = $packages -join " "
        & $bash -lc ("pacman -Q " + $packageList + " >/dev/null 2>&1")
        if ($LASTEXITCODE -ne 0) {
            Confirm-Dependency "Update MSYS2 and install the MinGW64 build dependencies"
            Invoke-Msys 'pacman -Syu --noconfirm'
            Invoke-Msys ("pacman -S --needed --noconfirm " + $packageList)
        }
        $env:KURUMI_BUILD_DEPENDENCIES_READY = "1"

        function Get-Git([string[]]$Arguments) {
            $result = & $git -c core.autocrlf=false -c core.eol=lf @Arguments
            if ($LASTEXITCODE -ne 0) { throw "Git failed with exit code $LASTEXITCODE" }
            return ($result -join $nl).Trim()
        }
        $repository = "https://github.com/keowu/HarmonyOS.git"
        $source = Join-Path $Prefix "source\repository.git"
        if (-not (Test-Path -LiteralPath $source)) {
            New-Item -ItemType Directory -Path (Split-Path $source) -Force | Out-Null
            Invoke-Native $git @("-c", "core.autocrlf=false", "-c", "core.eol=lf", "clone", "--bare", "--filter=blob:none", $repository, $source)
        } else {
            if ((Get-Git @("-C", $source, "rev-parse", "--is-bare-repository")) -ne "true" -or
                (Get-Git @("-C", $source, "remote", "get-url", "origin")) -ne $repository) {
                throw "Unexpected source repository"
            }
        }
        Invoke-Native $git @("-C", $source, "fetch", "--depth=1", "origin", $Ref)
        $revision = Get-Git @("-C", $source, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
        if ($revision -notmatch '^[0-9a-f]{40,64}$') { throw "Invalid commit returned by Git" }
        $release = Join-Path $Prefix ("versions\" + $revision)
        if (Test-Path -LiteralPath $release) {
            $checkoutRoot = [IO.Path]::GetFullPath((Get-Git @("-C", $release, "rev-parse", "--show-toplevel")))
            if ($checkoutRoot -ne $release) { throw "Version path is not its own checkout" }
            if ((Get-Git @("-C", $release, "rev-parse", "HEAD")) -ne $revision -or
                (Get-Git @("-C", $release, "status", "--porcelain", "--untracked-files=no"))) {
                throw "Version checkout has local changes or an unexpected commit"
            }
        } else {
            Invoke-Native $git @("-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", $source, "worktree", "add", "--detach", $release, $revision)
        }
        Invoke-Native $git @("-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", $release, "submodule", "update", "--init", "--recursive")
        foreach ($required in @("harmony_gui.py", "requirements-gui.txt", "scripts\setup_qemu_worktree.py",
            "scripts\build_qemu.py", "scripts\windows_install_launcher.py", "scripts\validate_installation.py",
            "scripts\publish_installation.py", "hdc\build.py", "assets\browser\KurumiBrowser.hap")) {
            if (-not (Test-Path -LiteralPath (Join-Path $release $required) -PathType Leaf)) {
                throw "Required release file is missing: $required"
            }
        }
        $env:KURUMI_INSTALL_RELEASE = $release
        $complete = Join-Path $release ".kurumi-build-complete"
        $venv = Join-Path $release ".venv"
        $guiPython = Join-Path $venv "Scripts\python.exe"
        $reuse = $false
        if (Test-Path -LiteralPath $guiPython) {
            & $python (Join-Path $release "scripts\validate_installation.py") --root $release --mingw-bin (Join-Path $msys "mingw64\bin") | Out-Host
            $reuse = $LASTEXITCODE -eq 0
        }
        if ($reuse) {
            Write-Host "Reusing validated version $revision without rebuilding"
        } else {
            $activeMetadata = Join-Path $Prefix "current.json"
            if (Test-Path -LiteralPath $activeMetadata) {
                $active = Get-Content -LiteralPath $activeMetadata -Raw | ConvertFrom-Json
                if ($active.release -eq $release) { throw "Refusing to rebuild an active version; install another revision to repair it safely" }
            }
            if (Test-Path -LiteralPath $complete) { Remove-Item -LiteralPath $complete }
            Invoke-Msys @'
cd "$(cygpath -u "$KURUMI_INSTALL_RELEASE")"
python scripts/setup_qemu_worktree.py
python scripts/build_qemu.py
python hdc/build.py all
workspace/qemu-7.1/build/qemu-system-x86_64.exe --version
workspace/qemu-7.1/build/qemu-img.exe --version
hdc/bin/windows/hdc.exe -v
'@
            Invoke-Native $python @("-m", "venv", $venv)
            Invoke-Native $guiPython @("-m", "pip", "install", "-r", (Join-Path $release "requirements-gui.txt"))
            Invoke-Native $guiPython @("-c", "import imgui_bundle, PIL, psutil, mitmproxy")
            Invoke-Native $guiPython @((Join-Path $release "scripts\validate_installation.py"), "--root", $release,
                "--mingw-bin", (Join-Path $msys "mingw64\bin"))
        }
        foreach ($name in @("runtime", "logs")) {
            $data = Join-Path $Prefix ("data\" + $name)
            New-Item -ItemType Directory -Path $data -Force | Out-Null
            $link = Join-Path $release $name
            if (Test-Path -LiteralPath $link) {
                $item = Get-Item -LiteralPath $link -Force
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    if ([string]$item.Target -ne $data) { throw "Unexpected junction at $link" }
                    continue
                }
                if (@(Get-ChildItem -LiteralPath $link -Force).Count -ne 0) {
                    throw "Refusing to replace nonempty directory: $link"
                }
                Remove-Item -LiteralPath $link
            }
            New-Item -ItemType Junction -Path $link -Target $data | Out-Null
        }
        $installedLauncher = Join-Path $Prefix "launcher.py"
        Invoke-Native $python @((Join-Path $release "scripts\publish_installation.py"), "--mark", $complete, "--revision", $revision)
        $publication = Join-Path $Prefix ("publish-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Path $publication | Out-Null
        try {
            Copy-Item -LiteralPath (Join-Path $release "scripts\windows_install_launcher.py") -Destination (Join-Path $publication "launcher.py")
            $command = Join-Path $Prefix "bin\kurumi.cmd"
            $batch = '@echo off{0}setlocal DisableDelayedExpansion{0}"%~dp0..\versions\{1}\.venv\Scripts\python.exe" "%~dp0..\launcher.py"{0}exit /b %errorlevel%{0}' -f $nl, $revision
            [IO.File]::WriteAllText((Join-Path $publication "kurumi.cmd"), $batch, (New-Object Text.UTF8Encoding($false)))
            $shell = New-Object -ComObject WScript.Shell
            $shortcutPath = Join-Path ([Environment]::GetFolderPath("Programs")) "HarmonyOS Emulator Kurumi.lnk"
            $shortcut = $shell.CreateShortcut((Join-Path $publication "Kurumi.lnk"))
            $shortcut.TargetPath = Join-Path $venv "Scripts\pythonw.exe"
            $shortcut.Arguments = '"' + $installedLauncher + '"'
            $shortcut.WorkingDirectory = $Prefix
            $shortcut.Description = "HarmonyOS Emulator Manager - Kurumi"
            $shortcut.Save()
            $metadata = @{
                version = 1; revision = $revision; release = $release
                mingw_bin = (Join-Path $msys "mingw64\bin")
            } | ConvertTo-Json
            $temporary = Join-Path $publication "current.json"
            [IO.File]::WriteAllText($temporary, $metadata, (New-Object Text.UTF8Encoding($false)))
            Invoke-Native $guiPython @((Join-Path $release "scripts\publish_installation.py"),
                "--prefix", $Prefix, "--staging", $publication, "--shortcut", $shortcutPath)
        } finally {
            try { Remove-Item -LiteralPath $publication -Recurse -Force }
            catch { Write-Warning "Could not remove installation staging directory ${publication}: $($_.Exception.Message)" }
        }
        Write-Host "[OK] Installed commit $revision"
        Write-Host "Open HarmonyOS Emulator Kurumi from the Start menu, or run $command"
        Write-Host "PATH, Windows virtualization features and execution policy were not changed."
    } finally {
        foreach ($name in $environment.Keys) {
            [Environment]::SetEnvironmentVariable($name, $environment[$name], "Process")
        }
        if ($transcript) { Stop-Transcript | Out-Null }
        if ($lock) { $lock.Dispose() }
    }
}

Invoke-KurumiInstall
