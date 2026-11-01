from __future__ import annotations

import argparse
import ctypes
import queue
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import psutil
import imgui_bundle
from imgui_bundle import hello_imgui, icons_fontawesome_4 as fa, imgui, immapp

from harmony.hdc import command_output, command_succeeded, hdc_target, run_hdc
from harmony.paths import ProjectPaths


class DeviceToolbar:
    def __init__(self, pid: int, port: int) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.process = psutil.Process(pid)
        self.port = port
        self.binary = ProjectPaths(root=self.root).hdc_binary
        self.geometry: queue.Queue = queue.Queue(maxsize=1)
        self.results: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="device-controls")
        self.busy = False
        self.connected = False
        self.expanded = False
        self.pinned = False
        self.status = "Waiting for device"
        self.last_position = None
        self.applied_position = None
        self.params = hello_imgui.RunnerParams()
        library = Path(imgui_bundle.__file__).parent / "libglfw.so.3"
        self.glfw = ctypes.CDLL(str(library))
        self.glfw.glfwSetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.glfw.glfwSetWindowAttrib.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.glfw.glfwGetWindowContentScale.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float)]

    def monitor(self) -> None:
        while not self.stop.is_set():
            try:
                result = run_hdc(self.binary, ["-t", hdc_target(self.port), "shell", "echo KURUMI_CONTROL_READY"], timeout=2)
                self.results.put(("connected", "KURUMI_CONTROL_READY" in command_output(result)))
            except (OSError, subprocess.TimeoutExpired, RuntimeError):
                self.results.put(("connected", False))
            self.stop.wait(2)

    def track_window(self) -> None:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XInitThreads()
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        x11.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        error_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        error_handler = error_type(lambda display, event: 0)
        x11.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        x11.XSetErrorHandler.restype = ctypes.c_void_p
        previous_handler = x11.XSetErrorHandler(error_handler)
        display = x11.XOpenDisplay(None)
        if not display:
            self.results.put(("done", "X11 display unavailable"))
            x11.XSetErrorHandler(previous_handler)
            return
        root = x11.XDefaultRootWindow(display)
        window = None
        last_alive = 0.0
        try:
            while not self.stop.wait(1 / 120):
                if time.monotonic() - last_alive > 0.5:
                    if not self.process.is_running() or self.process.status() == psutil.STATUS_ZOMBIE:
                        self.results.put(("exit", ""))
                        return
                    last_alive = time.monotonic()
                if window is None:
                    listing = subprocess.run(["wmctrl", "-lp"], capture_output=True, text=True, timeout=2)
                    for line in listing.stdout.splitlines():
                        fields = line.split(None, 4)
                        if len(fields) >= 5 and int(fields[2]) == self.process.pid:
                            window = int(fields[0], 16)
                            break
                    self.stop.wait(0.1)
                    continue
                parent, child = ctypes.c_ulong(), ctypes.c_ulong()
                x, y = ctypes.c_int(), ctypes.c_int()
                width, height = ctypes.c_uint(), ctypes.c_uint()
                border, depth = ctypes.c_uint(), ctypes.c_uint()
                if not x11.XGetGeometry(display, window, ctypes.byref(parent), ctypes.byref(x),
                        ctypes.byref(y), ctypes.byref(width), ctypes.byref(height),
                        ctypes.byref(border), ctypes.byref(depth)):
                    window = None
                    continue
                if not x11.XTranslateCoordinates(display, window, root, 0, 0,
                        ctypes.byref(x), ctypes.byref(y), ctypes.byref(child)):
                    continue
                position = (hex(window), x.value, y.value, width.value, height.value)
                try:
                    self.geometry.get_nowait()
                except queue.Empty:
                    pass
                self.geometry.put_nowait(position)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            self.results.put(("exit", ""))
        except (OSError, ValueError, subprocess.TimeoutExpired, psutil.Error) as error:
            self.results.put(("done", str(error)))
        finally:
            x11.XCloseDisplay(display)
            x11.XSetErrorHandler(previous_handler)

    def shell(self, command: str) -> str:
        result = run_hdc(self.binary, ["-t", hdc_target(self.port), "shell", command], timeout=15)
        output = command_output(result)
        if not command_succeeded(result) or any(
            message in output.casefold()
            for message in ("not found", "inaccessible", "permission denied", "no such file")
        ):
            raise RuntimeError(output or "Device command failed")
        return output

    def toggle_power(self) -> str:
        def screen_state() -> int:
            output = self.shell("hidumper -s DisplayManagerService -a -a")
            match = re.search(r"ScreenPowerState:\s*(\d+)", output)
            if not match:
                raise RuntimeError("Cannot read the device screen power state")
            return int(match[1])

        state = screen_state()
        if state not in (0, 3):
            raise RuntimeError(f"Unsupported screen power state: {state}")
        waking = state == 3
        self.shell("power-shell " + ("wakeup" if waking else "suspend"))
        for _ in range(10):
            if screen_state() == (0 if waking else 3):
                return "Screen on" if waking else "Screen off"
            if self.stop.wait(0.1):
                break
        raise RuntimeError("HarmonyOS did not change the screen power state")

    def recent_apps(self) -> str:
        output = self.shell("hidumper -s DisplayManagerService -a -a")
        match = re.search(r"\[DISPLAY INFO\]\s+Width:\s*(\d+)\s+Height:\s*(\d+)", output)
        if not match:
            raise RuntimeError("Cannot read the device display dimensions")
        width, height = map(int, match.groups())
        if min(width, height) < 100:
            raise RuntimeError("Invalid device display dimensions")
        # SceneBoard uses a bottom-edge swipe with a hold, not the desktop task key.
        self.shell(f"uinput -T -m {width // 2} {height - 12} "
                   f"{width // 2} {height // 2} -k 700 500")
        return "Recent apps gesture sent"

    def command(self, label: str, shell: str | None = None, operation: Callable[[], str] | None = None) -> None:
        if self.busy or not self.connected:
            return
        self.busy = True
        self.status = label

        def worker() -> None:
            try:
                if operation is not None:
                    self.results.put(("done", operation()))
                elif shell is None:
                    folder = self.root / "runtime/screenshots"
                    folder.mkdir(parents=True, exist_ok=True)
                    name = "device-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jpeg"
                    remote = "/data/local/tmp/" + name
                    result = run_hdc(self.binary, ["-t", hdc_target(self.port), "shell", f"snapshot_display -f {remote}"], timeout=15)
                    if not command_succeeded(result):
                        raise RuntimeError(command_output(result))
                    result = run_hdc(self.binary, ["-t", hdc_target(self.port), "file", "recv", remote, str(folder / name)], timeout=15)
                    if not command_succeeded(result) or not (folder / name).is_file():
                        raise RuntimeError(command_output(result))
                    self.results.put(("done", str(folder / name)))
                else:
                    self.shell(shell)
                    self.results.put(("done", label))
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                self.results.put(("done", str(error)))
        self.executor.submit(worker)

    def pin(self) -> None:
        self.pinned = not self.pinned
        self.glfw.glfwSetWindowAttrib(hello_imgui.get_glfw_window_address(), 0x00020007, int(self.pinned))
        if self.last_position:
            subprocess.Popen(["wmctrl", "-ir", self.last_position[0], "-b", ("add" if self.pinned else "remove") + ",above"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def button(self, icon: str, label: str, action: Callable[[], None] | None = None, enabled: bool = True, tooltip: str | None = None) -> None:
        imgui.begin_disabled(not enabled)
        width = max(36.0, imgui.get_content_region_avail().x)
        text = icon
        if self.expanded:
            caption = label
            available = width - imgui.calc_text_size(icon + "  ").x - 16
            while caption and imgui.calc_text_size(caption).x > available:
                caption = caption[:-1]
            if caption != label:
                caption = caption[:-3].rstrip() + "..." if len(caption) > 3 else "..."
            text += "  " + caption
        if imgui.button(text + "##" + label, (width, 34)) and action:
            action()
        if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
            imgui.set_tooltip(tooltip or label)
        imgui.end_disabled()

    def render(self) -> None:
        while not self.results.empty():
            kind, value = self.results.get_nowait()
            if kind == "exit":
                self.params.app_shall_exit = True
            elif kind == "connected":
                self.connected = bool(value)
            else:
                self.busy = False
                self.status = value
        try:
            self.last_position = self.geometry.get_nowait()
        except queue.Empty:
            pass
        if self.last_position:
            _, x, y, width, height = self.last_position
            sx, sy = ctypes.c_float(1), ctypes.c_float(1)
            self.glfw.glfwGetWindowContentScale(hello_imgui.get_glfw_window_address(), ctypes.byref(sx), ctypes.byref(sy))
            position = (int(max(0, x + width + 10) / max(1, sx.value)),
                        int(max(0, y) / max(1, sy.value)))
            if position != self.applied_position:
                self.glfw.glfwSetWindowPos(hello_imgui.get_glfw_window_address(), *position)
                self.applied_position = position
        self.button(fa.ICON_FA_BARS, "Device controls", self.toggle_menu)
        self.button(fa.ICON_FA_TIMES, "Close toolbar", lambda: setattr(self.params, "app_shall_exit", True))
        imgui.separator()
        self.button(fa.ICON_FA_THUMBTACK, "Always on top" + (" (on)" if self.pinned else ""), self.pin)
        ready = self.connected and not self.busy
        self.button(fa.ICON_FA_CAMERA, "Screenshot", lambda: self.command("Screenshot"), ready)
        self.button(fa.ICON_FA_VOLUME_UP, "Volume up", lambda: self.command("Volume up", "uitest uiInput keyEvent 16"), ready)
        self.button(fa.ICON_FA_VOLUME_DOWN, "Volume down", lambda: self.command("Volume down", "uitest uiInput keyEvent 17"), ready)
        self.button(fa.ICON_FA_POWER_OFF, "Power button", lambda: self.command("Power button", operation=self.toggle_power), ready,
                    "Turn the device screen on or off")
        imgui.separator()
        for icon, label, reason in (
            (fa.ICON_FA_REDO, "Rotation", "Rotation requires a guest display-control backend"),
            (fa.ICON_FA_BATTERY_HALF, "Battery", "Battery simulation requires the Express battery backend"),
            (fa.ICON_FA_MAP_MARKER, "GPS", "GPS simulation requires the Express location backend"),
            (fa.ICON_FA_MOBILE, "Shake", "Shake requires an accelerometer; this guest exposes no sensors"),
        ):
            self.button(icon, label, enabled=False, tooltip=reason)
        imgui.separator()
        for icon, label, key in ((fa.ICON_FA_ARROW_LEFT, "Back", "Back"), (fa.ICON_FA_HOME, "Home", "Home")):
            self.button(icon, label, lambda label=label, key=key: self.command(label, "uitest uiInput keyEvent " + key), ready)
        self.button(fa.ICON_FA_TH_LARGE, "Recent apps", lambda: self.command("Recent apps", operation=self.recent_apps), ready)
        self.button(fa.ICON_FA_CHECK_CIRCLE if self.connected else fa.ICON_FA_PLUG,
                    "Busy" if self.busy else "Ready" if self.connected else "Waiting for HDC", enabled=False, tooltip=self.status)

    def toggle_menu(self) -> None:
        self.expanded = not self.expanded
        hello_imgui.change_window_size((216 if self.expanded else 60, 640))

    def close(self) -> None:
        self.stop.set()
        for worker in self.workers:
            worker.join(timeout=3)
        self.executor.shutdown(wait=False, cancel_futures=True)

    def run(self) -> None:
        p = self.params
        p.app_window_params.window_title = "Kurumi Device Controls"
        p.app_window_params.window_geometry.size = (60, 640)
        p.app_window_params.restore_previous_geometry = False
        p.app_window_params.borderless = True
        p.app_window_params.borderless_movable = False
        p.app_window_params.resizable = False
        p.imgui_window_params.show_menu_bar = False
        p.imgui_window_params.show_status_bar = False
        p.imgui_window_params.enable_viewports = True
        p.callbacks.default_icon_font = hello_imgui.DefaultIconFont.font_awesome4
        p.callbacks.setup_imgui_style = imgui.style_colors_light
        p.callbacks.show_gui = self.render
        p.callbacks.before_exit = self.close
        p.fps_idling.enable_idling = False
        p.fps_idling.fps_max = 120
        p.ini_filename = ""
        self.workers = (
            threading.Thread(target=self.track_window, daemon=True, name="device-window-tracker"),
            threading.Thread(target=self.monitor, daemon=True, name="device-controls-monitor"),
        )
        for worker in self.workers:
            worker.start()
        immapp.run(p)


def main() -> None:
    parser = argparse.ArgumentParser(description="Floating controls for the HarmonyOS emulator")
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    DeviceToolbar(args.pid, args.port).run()


if __name__ == "__main__":
    main()
