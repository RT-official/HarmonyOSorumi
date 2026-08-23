from __future__ import annotations

import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from imgui_bundle import ImVec2, ImVec4, hello_imgui, icons_fontawesome_4 as fa, imgui, immapp

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.imgui_theme import apply_theme, palette
from gui.store import GuiStore


def format_bytes(value: int,) -> str:

    number = float(value)

    for unit in ("B", "KB", "MB", "GB", "TB"):

        if number < 1024.0 or unit == "TB":

            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"

        number /= 1024.0

    return "0 B"


def format_duration(seconds: int,) -> str:

    hours, remainder = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(remainder, 60)

    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def timestamp(value: str,) -> str:

    if not value:

        return "Never"

    try:

        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")

    except ValueError:

        return value


class HarmonyEmulatorApp:
    """Mantém a janela principal e a navegação do gerenciador."""

    NAVIGATION = (

        ("Overview", fa.ICON_FA_HOME),
        ("Instances", fa.ICON_FA_DESKTOP),
        ("Images", fa.ICON_FA_DATABASE),
        ("Downloads", fa.ICON_FA_DOWNLOAD),
        ("Activity", fa.ICON_FA_HISTORY),
        ("Research", fa.ICON_FA_WRENCH),
        ("Settings", fa.ICON_FA_COG),
        ("About", fa.ICON_FA_INFO_CIRCLE),

    )

    def __init__(self,) -> None:

        self.root = Path(__file__).resolve().parent.parent
        self.store = GuiStore(self.root)
        self.backend = EmulatorBackend(self.root, self.store)
        settings = self.store.settings()
        appearance = str(settings.get("appearance", "System"))

        self.dark = appearance in {"Dark", "System"}
        self.page = "Overview"
        self.search = ""
        self.events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.status_snapshot = RuntimeSnapshot(False)
        self.tool_status = {

            "qemu": "Ready" if self.backend.qemu_binary.is_file() else "Missing",
            "hdc": "Ready" if self.backend.hdc_binary.is_file() else "Missing",
            "accelerator": self.backend.detect_accelerator(),

        }
        self.status_busy = False
        self.last_status_request = 0.0
        self.font_regular: Any = None
        self.font_bold: Any = None

        self._reload_data()
        self._request_status(force=True)

    def _reload_data(self,) -> None:

        self.instances = self.store.instances()
        self.activities = self.store.activities()
        self.downloads = self.store.downloads()

    def run(self,) -> None:

        hello_imgui.set_assets_folder(str(self.root / "gui" / "assets"))
        parameters = hello_imgui.RunnerParams()
        parameters.app_window_params.window_title = "HarmonyOS Emulator Manager"
        parameters.app_window_params.window_geometry.size = (1280, 820)
        parameters.app_window_params.restore_previous_geometry = True
        parameters.app_window_params.resizable = True
        parameters.imgui_window_params.show_menu_bar = False
        parameters.imgui_window_params.show_status_bar = False
        parameters.imgui_window_params.enable_viewports = False
        parameters.imgui_window_params.background_color = palette(self.dark)["background"]
        parameters.callbacks.default_icon_font = hello_imgui.DefaultIconFont.font_awesome4
        parameters.callbacks.load_additional_fonts = self._load_fonts
        parameters.callbacks.setup_imgui_style = lambda: apply_theme(self.dark)
        parameters.callbacks.show_gui = self.render
        parameters.callbacks.before_exit = self._before_exit
        parameters.ini_filename = str(self.store.data_directory / "harmony-imgui.ini")
        parameters.ini_filename_use_app_window_title = False
        parameters.fps_idling.enable_idling = True
        parameters.fps_idling.fps_idle = 20.0
        parameters.fps_idling.fps_max = 120.0
        parameters.fps_idling.time_active_after_last_event = 2.0

        immapp.run(parameters)

    def mainloop(self,) -> None:

        self.run()

    def _load_fonts(self,) -> None:

        self.font_regular = hello_imgui.load_font_ttf_with_font_awesome_icons(

            "NotoSans-Regular.ttf",
            16.0,

        )
        self.font_bold = hello_imgui.load_font_ttf_with_font_awesome_icons(

            "NotoSans-Bold.ttf",
            16.0,

        )
        imgui.get_io().font_default = self.font_regular

    def _before_exit(self,) -> None:

        self.events = queue.SimpleQueue()

    def render(self,) -> None:

        self._drain_events()
        self._request_status()
        self._render_shell()

    def _render_shell(self,) -> None:

        available = imgui.get_content_region_avail()
        compact = available.x < 900.0
        sidebar_width = 68.0 if compact else 224.0
        status_height = 30.0

        imgui.push_style_color(imgui.Col_.child_bg, palette(self.dark)["surface_low"])
        imgui.begin_child(

            "##sidebar",
            (sidebar_width, -status_height),
            imgui.ChildFlags_.borders,

        )
        self._render_brand(compact)
        imgui.separator()

        for name, icon_value in self.NAVIGATION:

            label = icon_value if compact else f"{icon_value}  {name}"

            if self._nav_button(label, self.page == name, sidebar_width - 16.0, name):

                self.page = name
                self.search = ""

            if compact and imgui.is_item_hovered():

                imgui.set_tooltip(name)

        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 72.0)

        )

        if not compact:

            imgui.text_colored(palette(self.dark)["muted"], f"QEMU  {self.tool_status['qemu']}")
            imgui.text_colored(palette(self.dark)["muted"], f"HDC   {self.tool_status['hdc']}")
            imgui.text_colored(

                palette(self.dark)["muted"],
                f"ACCEL {self.tool_status['accelerator']}",

            )

        imgui.end_child()
        imgui.pop_style_color()

        imgui.same_line(0.0, 0.0)
        imgui.begin_child("##main", (0.0, -status_height), 0)
        self._render_topbar()
        imgui.separator()
        imgui.begin_child("##content", (0.0, 0.0), 0)

        if self.page == "Overview":

            self._render_overview()

        else:

            self._render_placeholder()

        imgui.end_child()
        imgui.end_child()

        imgui.separator()
        runtime = (

            f"Running PID {self.status_snapshot.pid}"
            if self.status_snapshot.running
            else "Stopped"

        )
        imgui.text_colored(

            palette(self.dark)["muted"],
            (

                f"QEMU: {self.tool_status['qemu']}  |  "
                f"HDC: {self.tool_status['hdc']}  |  "
                f"{self.tool_status['accelerator']}  |  "
                f"Runtime: {runtime}  |  Instances: {len(self.instances)}"

            ),

        )

    def _render_brand(self, compact: bool,) -> None:

        try:

            hello_imgui.image_from_asset("harmony-emulator.png", (42.0, 42.0))

        except RuntimeError:

            imgui.button("H", (42.0, 42.0))

        if compact:

            return

        imgui.same_line()
        imgui.begin_group()
        imgui.text("HarmonyOS")
        imgui.text_colored(palette(self.dark)["muted"], "Emulator Manager")
        imgui.end_group()

    def _render_topbar(self,) -> None:

        imgui.begin_child(

            "##topbar",
            (0.0, 44.0),
            0,
            imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

        )
        imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 5.0)
        marker = imgui.get_cursor_screen_pos()
        imgui.get_window_draw_list().add_rect_filled(

            marker,
            ImVec2(marker.x + 3.0, marker.y + 24.0),
            imgui.get_color_u32(ImVec4(*palette(self.dark)["primary"])),
            1.5,

        )
        imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + 12.0)
        imgui.align_text_to_frame_padding()

        if self.font_bold is not None:

            imgui.push_font(self.font_bold, 16.0)

        imgui.text(self.page)

        if self.font_bold is not None:

            imgui.pop_font()

        imgui.same_line(132.0)
        remaining_width = imgui.get_content_region_avail().x
        search_width = max(160.0, min(360.0, remaining_width - 184.0))
        imgui.set_next_item_width(search_width)
        _, self.search = imgui.input_text_with_hint(

            "##global-search",
            "Search resources...",
            self.search,

        )
        imgui.same_line(self._right_x(152.0))

        if self._icon_button("\uf021", "Refresh", "refresh"):

            self._reload_data()
            self._request_status(force=True)

        imgui.same_line()
        self._icon_button("\uf15c", "System logs", "logs", disabled=True)
        imgui.same_line()
        self._icon_button(fa.ICON_FA_TERMINAL, "HDC Shell", "shell", disabled=True)
        imgui.same_line()
        theme_icon = fa.ICON_FA_SUN if self.dark else fa.ICON_FA_MOON

        if self._icon_button(theme_icon, "Toggle appearance", "theme"):

            self.dark = not self.dark
            apply_theme(self.dark)
            settings = self.store.settings()
            settings["appearance"] = "Dark" if self.dark else "Light"
            self.store.save_settings(settings)

        imgui.end_child()

    def _render_overview(self,) -> None:

        imgui.text_colored(palette(self.dark)["muted"], "Dashboard / Main")
        right = imgui.get_content_region_avail().x - 278.0

        if right > 0:

            imgui.same_line(right)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Download Image"):

            self.page = "Downloads"

        imgui.same_line()

        if self._primary_button(f"{fa.ICON_FA_PLUS}  Create Instance"):

            self.page = "Instances"

        configured = sum(Path(instance.config).is_file() for instance in self.instances)
        active_downloads = sum(

            download.status in {"Queued", "Downloading"}
            for download in self.downloads

        )
        values = (

            ("Total instances", str(len(self.instances)), ""),
            ("Running", "1" if self.status_snapshot.running else "0", ""),
            ("Configured", str(configured), "devices"),
            ("Active downloads", str(active_downloads), ""),
            ("Activity", str(len(self.activities)), "events"),
            ("Accelerator", self.tool_status["accelerator"], ""),

        )
        available_width = imgui.get_content_region_avail().x
        columns = 3 if available_width < 900.0 else 6
        card_width = max(150.0, (available_width - (columns - 1) * 8.0) / columns)

        for index, (label, value, detail) in enumerate(values):

            self._metric(f"metric-{index}", label, value, detail, card_width)

            if index % columns != columns - 1:

                imgui.same_line()

        imgui.begin_child(

            "runtime-summary",
            (0.0, 62.0),
            imgui.ChildFlags_.borders,

        )
        runtime_values = (

            (

                "GLOBAL CPU",
                f"{self.status_snapshot.cpu_percent:.1f}%"
                if self.status_snapshot.running
                else "0%",

            ),
            ("QEMU RAM", format_bytes(self.status_snapshot.memory_bytes)),
            ("UPTIME", format_duration(self.status_snapshot.uptime_seconds)),
            (

                "HDC",
                f"127.0.0.1:{self.status_snapshot.hdc_port}"
                if self.status_snapshot.running
                else "Stopped",

            ),
            ("BOOTSTRAP", self.status_snapshot.bootstrap),

        )
        segment = max(140.0, imgui.get_content_region_avail().x / len(runtime_values))

        for index, (label, value) in enumerate(runtime_values):

            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)
            imgui.text(value)
            imgui.end_group()

            if index < len(runtime_values) - 1:

                imgui.same_line((index + 1) * segment)

        imgui.end_child()

        available = imgui.get_content_region_avail()
        stacked = available.x < 760.0
        left_width = available.x if stacked else max(360.0, available.x * 0.60)
        panel_height = max(230.0, available.y if not stacked else available.y * 0.50)
        imgui.begin_child(

            "recent-instances",
            (left_width, panel_height),
            imgui.ChildFlags_.borders,

        )
        self._section_header(

            "Recent Instances",
            "View All",
            lambda: setattr(self, "page", "Instances"),

        )

        if not self.instances:

            self._empty_state(

                "No instances",
                "Create an instance from a compatible HarmonyOS image set.",

            )

        else:

            for instance in self.instances[:6]:

                active = self._is_active(instance)
                imgui.push_id(instance.id)

                if imgui.selectable(

                    instance.name,
                    False,
                    0,
                    (max(160.0, left_width - 270.0), 28.0),

                )[0]:

                    self.page = "Instances"

                imgui.same_line()
                imgui.text_colored(palette(self.dark)["muted"], instance.version)
                imgui.same_line(left_width - 100.0)
                self._status_text("Running" if active else "Stopped")
                imgui.pop_id()

        imgui.end_child()

        if not stacked:

            imgui.same_line()

        imgui.begin_child(

            "recent-activity",
            (0.0, panel_height),
            imgui.ChildFlags_.borders,

        )
        self._section_header(

            "Recent Activity",
            "View All",
            lambda: setattr(self, "page", "Activity"),

        )

        for record in self.activities[:6]:

            color = (

                palette(self.dark)["error"]
                if record.level == "error"
                else palette(self.dark)["success"]
                if record.level == "success"
                else palette(self.dark)["info"]

            )
            imgui.text_colored(color, "*")
            imgui.same_line()
            imgui.text(record.title)
            imgui.text_colored(palette(self.dark)["muted"], timestamp(record.timestamp))

        if not self.activities:

            self._empty_state(

                "No activity",
                "Runtime and image operations will appear here.",

            )

        imgui.end_child()

    def _render_placeholder(self,) -> None:

        imgui.spacing()
        imgui.text(self.page)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "This view will use the emulator manager runtime.",

        )

    def _primary_button(self, label: str, size: tuple[float, float] = (0.0, 0.0),) -> bool:

        colors = palette(self.dark)
        imgui.push_style_color(imgui.Col_.button, colors["primary"])
        imgui.push_style_color(imgui.Col_.button_hovered, colors["primary_hover"])
        imgui.push_style_color(imgui.Col_.button_active, colors["primary_hover"])
        imgui.push_style_color(imgui.Col_.text, colors["on_primary"])
        clicked = imgui.button(label, size)
        imgui.pop_style_color(4)

        return clicked

    def _section_header(

        self,
        title: str,
        action: str = "",
        callback: Callable[[], None] | None = None,

    ) -> None:

        imgui.text(title)

        if action:

            action_width = imgui.calc_text_size(action).x + 20.0
            imgui.same_line(self._right_x(action_width))

            if imgui.small_button(action) and callback is not None:

                callback()

        imgui.separator()

    def _status_text(self, value: str,) -> None:

        colors = palette(self.dark)
        color = (

            colors["success"]
            if value in {"Running", "Ready", "Complete"}
            else colors["error"]
            if value in {"Failed", "Error", "Missing"}
            else colors["warning"]
            if value in {"Starting", "Downloading", "Preparing"}
            else colors["muted"]

        )
        imgui.text_colored(color, value)

    def _metric(

        self,
        identifier: str,
        label: str,
        value: str,
        detail: str,
        width: float,

    ) -> None:

        imgui.push_style_color(imgui.Col_.child_bg, palette(self.dark)["surface"])
        imgui.begin_child(identifier, (width, 88.0), imgui.ChildFlags_.borders)
        imgui.text_colored(palette(self.dark)["muted"], label.upper())
        imgui.text(value)

        if detail:

            imgui.text_colored(palette(self.dark)["muted"], detail)

        imgui.end_child()
        imgui.pop_style_color()

    def _is_active(self, instance: Any,) -> bool:

        try:

            return (

                self.status_snapshot.running
                and Path(self.status_snapshot.config).resolve()
                == Path(instance.config).resolve()

            )

        except OSError:

            return False

    def _empty_state(self, title: str, detail: str,) -> None:

        imgui.spacing()
        imgui.spacing()
        imgui.text(title)
        imgui.text_colored(palette(self.dark)["muted"], detail)

    def _request_status(self, force: bool = False,) -> None:

        now = time.monotonic()

        if self.status_busy or (not force and now - self.last_status_request < 2.0):

            return

        self.last_status_request = now
        self.status_busy = True

        def worker() -> None:

            try:

                snapshot = self.backend.runtime_snapshot()
                tools = self.backend.tool_status()
                self.events.put(("status", (snapshot, tools)))

            finally:

                self.status_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _drain_events(self,) -> None:

        while True:

            try:

                event, payload = self.events.get_nowait()

            except queue.Empty:

                break

            if event == "status":

                self.status_snapshot, self.tool_status = payload

    def _nav_button(

        self,
        label: str,
        active: bool,
        width: float,
        identifier: str,

    ) -> bool:

        colors = palette(self.dark)

        if active:

            imgui.push_style_color(imgui.Col_.button, colors["selection"])
            imgui.push_style_color(imgui.Col_.button_hovered, colors["selection"])

        clicked = imgui.button(f"{label}##nav-{identifier}", (width, 36.0))

        if active:

            imgui.pop_style_color(2)

        return clicked

    @staticmethod
    def _icon_button(

        icon_value: str,
        tooltip: str,
        identifier: str,
        disabled: bool = False,

    ) -> bool:

        imgui.begin_disabled(disabled)
        clicked = imgui.button(f"{icon_value}##top-{identifier}", (32.0, 30.0))
        imgui.end_disabled()

        if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):

            imgui.set_tooltip(tooltip)

        return clicked and not disabled

    @staticmethod
    def _right_x(width: float,) -> float:

        return max(

            imgui.get_cursor_pos_x(),
            imgui.get_window_width() - width - imgui.get_style().window_padding.x,

        )


def main() -> None:

    HarmonyEmulatorApp().run()
