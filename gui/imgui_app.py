from __future__ import annotations

from pathlib import Path
from typing import Any

from imgui_bundle import ImVec2, ImVec4, hello_imgui, icons_fontawesome_4 as fa, imgui, immapp

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.imgui_theme import apply_theme, palette
from gui.store import GuiStore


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
        self.instances = self.store.instances()
        self.status_snapshot = RuntimeSnapshot(False)
        self.tool_status = {

            "qemu": "Ready" if self.backend.qemu_binary.is_file() else "Missing",
            "hdc": "Ready" if self.backend.hdc_binary.is_file() else "Missing",
            "accelerator": self.backend.detect_accelerator(),

        }
        self.font_regular: Any = None
        self.font_bold: Any = None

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

    def render(self,) -> None:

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
        self._render_placeholder()
        imgui.end_child()
        imgui.end_child()

        imgui.separator()
        imgui.text_colored(

            palette(self.dark)["muted"],
            (

                f"QEMU: {self.tool_status['qemu']}  |  "
                f"HDC: {self.tool_status['hdc']}  |  "
                f"{self.tool_status['accelerator']}  |  "
                f"Runtime: Stopped  |  Instances: {len(self.instances)}"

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

            self.instances = self.store.instances()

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

    def _render_placeholder(self,) -> None:

        imgui.spacing()
        imgui.text(self.page)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "This view will use the emulator manager runtime.",

        )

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
