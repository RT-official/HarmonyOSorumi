from __future__ import annotations

import json
import queue
import re
import shlex
import shutil
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from imgui_bundle import ImVec2, ImVec4, hello_imgui, icons_fontawesome_4 as fa, imgui, immapp
from imgui_bundle import portable_file_dialogs as pfd

from gui.application_manager import ApplicationDetails, ApplicationEntry, ApplicationSnapshot
from gui.arkui_inspector import ArkUiNode, ArkUiSnapshot
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.crash_analyzer import CrashArtifact, CrashReport, CrashSnapshot
from gui.filesystem_explorer import FileSystemEntry, FileSystemProvider, FileSystemSnapshot
from gui.harmony_logs import HarmonyLogEvent, HarmonyLogSnapshot
from gui.http_proxy import HttpFlow, HttpProxyProvider, HttpProxySnapshot
from gui.image_catalog import load_catalog
from gui.image_library import create_instance_disks, validate_image_files
from gui.image_downloads import ACTIVE_DOWNLOAD_STATES
from gui.input_recording import InputEvent, RecordingSnapshot
from gui.imgui_theme import apply_theme, palette
from gui.kernel_events import KernelEventSnapshot
from gui.memory_inspector import MAX_DUMP_SIZE, GuestProcess, MemoryMapSnapshot, MemoryRegion
from gui.mcp_control import ManagerControl
from gui.mcp_server import McpService
from gui.mcp_research import ResearchUpdate
from gui.network_monitor import NetworkPacket, NetworkSnapshot, NetworkSocket, PacketSnapshot
from gui.process_explorer import ProcessDetails, ProcessEntry, ProcessSnapshot
from gui.provisioning import ProvisioningProfile, ProvisioningResult, TELEPORT_RESOLUTION
from gui.qemu_devices import QemuDevice, QemuDeviceSnapshot
from gui.research_workspace import ResearchArtifact, ResearchSession, ResearchWorkspaceSnapshot
from gui.research_tools import RESEARCH_TOOL_BY_KEY, RESEARCH_TOOLS, ResearchToolSpec
from gui.screen_recording import ScreenRecordingSnapshot
from gui.snapshots import SnapshotEntry
from gui.store import GuiStore, InstanceRecord, instance_identifier
from gui.system_properties import SystemProperty, SystemPropertySnapshot
from harmony.config import load_device_images, write_device_config
from harmony.device import DeviceImages


TABLE_FLAGS = (

    imgui.TableFlags_.borders_inner_h
    | imgui.TableFlags_.borders_outer
    | imgui.TableFlags_.row_bg
    | imgui.TableFlags_.resizable
    | imgui.TableFlags_.scroll_x
    | imgui.TableFlags_.scroll_y
    | imgui.TableFlags_.sizing_stretch_prop

)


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


def one_line(value: str, limit: int = 160,) -> str:

    normalized = " ".join(str(value).split())

    return normalized if len(normalized) <= limit else f"{normalized[:limit - 3]}..."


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
    IMAGE_FIELDS = (

        ("kernel", "Kernel / bzImage"),
        ("ramdisk", "Ramdisk"),
        ("system", "System QCOW2"),
        ("vendor", "Vendor QCOW2"),
        ("sys_prod", "SysProd QCOW2"),
        ("userdata", "Userdata QCOW2"),
        ("cache", "Cache QCOW2"),

    )
    CWD_MARKER = "__HARMONY_GUI_CWD__="
    MAX_SHELL_OUTPUT = 300_000
    ANSI_ESCAPE = re.compile(

        r"(?:\x1b\][^\x07]*(?:\x07|\x1b\\)|"
        r"\x1b(?:[@-_]|\[[0-?]*[ -/]*[@-~]))"

    )
    CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

    def __init__(self,) -> None:

        self.root = Path(__file__).resolve().parent.parent
        self.store = GuiStore(self.root)
        self.backend = EmulatorBackend(self.root, self.store)
        self.settings = self.store.settings()
        appearance = str(self.settings.get("appearance", "System"))

        self.dark = appearance in {"Dark", "System"}
        self.page = "Overview"
        self.detail_instance_id = ""
        self.search = ""
        self.instance_filter = ""
        self.images_tab = "Installed"
        self.activity_filter = "All"
        self.research_category = "Analysis"
        self.research_target = 0
        self.events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.status_snapshot = RuntimeSnapshot(False)
        self.tool_status = {

            "qemu": "Ready" if self.backend.qemu_binary.is_file() else "Missing",
            "hdc": "Ready" if self.backend.hdc_binary.is_file() else "Missing",
            "accelerator": self.backend.detect_accelerator(),

        }
        self.status_busy = False
        self.last_status_request = 0.0
        self.diagnostics: dict[str, str] | None = None
        self.diagnostics_loading = False
        self.toasts: list[tuple[float, str, str]] = []
        self.modal_name: str | None = None
        self.modal_payload: Any = None
        self.modal_pending = False
        self.modal_error = ""
        self.instance_form: dict[str, Any] = {}
        self.instance_tab = "Identity"
        self.file_dialog: Any = None
        self.file_dialog_target: str | tuple[str, str] | None = None
        self.log_source = 0
        self.log_text = ""
        self.shell_command = ""
        self.shell_output = "HarmonyOS HDC interactive shell\n"
        self.shell_cwd = "/"
        self.shell_busy = False
        self.shell_scroll_pending = False
        self.research_filter = ""
        self.research_option = 0
        self.filesystem_snapshot: FileSystemSnapshot | None = None
        self.filesystem_entries: tuple[FileSystemEntry, ...] = ()
        self.filesystem_selected: FileSystemEntry | None = None
        self.filesystem_path = "/"
        self.filesystem_busy = False
        self.filesystem_error = ""
        self.process_snapshot: ProcessSnapshot | None = None
        self.processes_filtered: tuple[ProcessEntry, ...] = ()
        self.process_selected: ProcessEntry | None = None
        self.process_details: ProcessDetails | None = None
        self.process_busy = False
        self.process_details_busy = False
        self.process_error = ""
        self.application_snapshot: ApplicationSnapshot | None = None
        self.applications_filtered: tuple[ApplicationEntry, ...] = ()
        self.application_selected: ApplicationEntry | None = None
        self.application_details: ApplicationDetails | None = None
        self.application_busy = False
        self.application_details_busy = False
        self.application_error = ""
        self.application_operation = ""
        self.application_confirmation = ""
        self.application_keep_data = False
        self.harmony_logs = self.backend.harmony_log_snapshot()
        self.harmony_logs_filtered: tuple[HarmonyLogEvent, ...] = ()
        self.harmony_logs_dirty = False
        self.harmony_logs_refreshed_at = 0.0
        self.harmony_logs_auto_scroll = True
        self.harmony_logs_rendered_count = 0
        self.harmony_log_level = 0
        self.harmony_log_error = ""
        self.network_snapshot: NetworkSnapshot | None = None
        self.network_sockets_filtered: tuple[NetworkSocket, ...] = ()
        self.network_selected: NetworkSocket | None = None
        self.network_busy = False
        self.network_error = ""
        self.network_view = 0
        self.network_packets = PacketSnapshot((), 0, 0, "")
        self.network_packets_filtered: tuple[NetworkPacket, ...] = ()
        self.network_packet_selected: NetworkPacket | None = None
        self.network_packet_busy = False
        self.network_packet_error = ""
        self.network_capturing = False
        self.network_last_packet_refresh = 0.0
        self.network_packet_protocol = 0
        self.network_packet_auto_scroll = True
        self.network_packet_rendered_count = 0
        self.http_proxy = self.backend.http_proxy_snapshot()
        self.http_proxy_filtered: tuple[HttpFlow, ...] = ()
        self.http_proxy_selected: HttpFlow | None = None
        self.http_proxy_busy = False
        self.http_proxy_refreshing = False
        self.http_proxy_error = ""
        self.http_proxy_port = "8080"
        self.http_proxy_protocol = 0
        self.http_proxy_detail_tab = 0
        self.http_proxy_last_refresh = 0.0
        self.http_proxy_ca_status = ""
        self.memory_processes: tuple[GuestProcess, ...] = ()
        self.memory_process_index = 0
        self.memory_snapshot: MemoryMapSnapshot | None = None
        self.memory_filtered_regions: tuple[MemoryRegion, ...] = ()
        self.memory_selected_region: MemoryRegion | None = None
        self.memory_busy = False
        self.memory_error = ""
        self.memory_operation = ""
        self.crash_snapshot: CrashSnapshot | None = None
        self.crash_filtered: tuple[CrashArtifact, ...] = ()
        self.crash_selected: CrashArtifact | None = None
        self.crash_report: CrashReport | None = None
        self.crash_busy = False
        self.crash_error = ""
        self.crash_operation = ""
        self.kernel_events = self.backend.kernel_event_snapshot()
        self.kernel_events_dirty = False
        self.kernel_events_refreshed_at = 0.0
        self.kernel_events_auto_scroll = True
        self.kernel_events_rendered_count = 0
        self.qemu_device_snapshot: QemuDeviceSnapshot | None = None
        self.qemu_devices_filtered: tuple[QemuDevice, ...] = ()
        self.qemu_device_selected: QemuDevice | None = None
        self.qemu_devices_busy = False
        self.qemu_devices_error = ""
        self.property_snapshot: SystemPropertySnapshot | None = None
        self.properties_filtered: tuple[SystemProperty, ...] = ()
        self.properties_busy = False
        self.properties_error = ""
        self.arkui_snapshot: ArkUiSnapshot | None = None
        self.arkui_filtered: tuple[ArkUiNode, ...] = ()
        self.arkui_selected: ArkUiNode | None = None
        self.arkui_busy = False
        self.arkui_error = ""
        self.arkui_bundle = ""
        self.arkui_input_text = ""
        self.arkui_include_fonts = False
        self.arkui_separate_windows = False
        self.arkui_live_refresh = False
        self.arkui_next_refresh = 0.0
        self.arkui_edit_key = ""
        self.input_recording = self.backend.input_recording_snapshot()
        self.input_recording_dirty = False
        self.input_recording_refreshed_at = 0.0
        self.input_events_filtered: tuple[InputEvent, ...] = ()
        self.input_event_selected: InputEvent | None = None
        self.input_operation_busy = False
        self.input_error = ""
        self.screen_recording: ScreenRecordingSnapshot = self.backend.screen_recording_snapshot()
        self.screen_recording_dirty = False
        self.screen_recording_refreshed_at = 0.0
        self.screen_recording_busy = False
        self.screen_recording_error = ""
        self.snapshots: tuple[SnapshotEntry, ...] = ()
        self.snapshots_filtered: tuple[SnapshotEntry, ...] = ()
        self.snapshot_selected: SnapshotEntry | None = None
        self.snapshot_name = ""
        self.snapshot_description = ""
        self.snapshot_busy = False
        self.snapshot_operation = ""
        self.snapshot_error = ""
        self.snapshot_confirmation = ""
        self.provisioning_profiles: list[ProvisioningProfile] = []
        self.provisioning_selected = -1
        self.provisioning_form: dict[str, Any] = {}
        self.provisioning_busy = False
        self.provisioning_progress = ""
        self.provisioning_error = ""
        self.workspace_snapshot = ResearchWorkspaceSnapshot((), ())
        self.workspace_session_index = -1
        self.workspace_artifacts: tuple[ResearchArtifact, ...] = ()
        self.workspace_selected: ResearchArtifact | None = None
        self.workspace_mode = ""
        self.workspace_form: dict[str, str] = {}
        self.workspace_import_tags = ""
        self.workspace_busy = False
        self.workspace_error = ""
        self.syscall_trace = self.backend.syscall_trace_snapshot()
        self.syscall_trace_dirty = False
        self.syscall_trace_refreshed_at = 0.0
        self.syscall_auto_scroll = True
        self.syscall_rendered_count = 0
        self.font_regular: Any = None
        self.font_bold: Any = None
        self.mcp_controller = ManagerControl(self)
        self.mcp = McpService(self.mcp_controller.handle)
        self.mcp_port = 18765
        self.mcp_allow_control = False
        self.mcp_allow_guest = False
        self.mcp_allow_workspace = False
        self.mcp_last_operation = None
        self.mcp_error = ''
        self.mcp_close_pending = False

        self._reload_data()
        self._request_status(force=True)

    def _reload_data(self,) -> None:

        try:
            self.image_catalog = load_catalog(self.root)
            self.catalog_error = ""
        except ValueError as error:
            self.image_catalog = ()
            self.catalog_error = str(error)

        self.instances = self.store.instances()
        self.activities = self.store.activities()
        self.downloads = self.store.downloads()
        catalog_ids = {image.identifier for image in self.image_catalog}
        self.downloads = [record for record in self.downloads if record.catalog_id in catalog_ids]
        self.installed_images = [
            image for image in self.store.images()
            if all(Path(getattr(image, key)).is_file() for key in
                   ("kernel", "source_ramdisk", "system", "vendor", "sys_prod", "userdata"))
        ]
        self.present_image_ids = {image.id for image in self.installed_images}
        self.bootable_images = [
            image for image in self.installed_images
            if image.id in self.present_image_ids and image.boot_supported
            and image.runtime_ramdisk and Path(image.runtime_ramdisk).is_file()
        ]
        self.installed_image_sizes: dict[str, int] = {}
        self.image_sets: list[tuple[InstanceRecord, DeviceImages, int]] = []
        self.image_storage_rows: dict[str, tuple[tuple[str, str], ...]] = {}
        self.image_errors: dict[str, str] = {}
        image_paths: list[Path] = []

        for image in self.installed_images:

            paths = [

                Path(image.kernel),
                Path(image.source_ramdisk),
                Path(image.system),
                Path(image.vendor),
                Path(image.sys_prod),
                Path(image.userdata),

            ]
            if image.runtime_ramdisk:
                paths.append(Path(image.runtime_ramdisk))
            self.installed_image_sizes[image.id] = self.backend.disk_usage(paths)
            image_paths.extend(paths)

        for instance in self.instances:

            try:

                images = load_device_images(Path(instance.config))
                image_values = asdict(images)
                paths = [Path(value) for value in image_values.values()]
                size = self.backend.disk_usage(paths)
                self.image_sets.append((instance, images, size))
                image_paths.extend(paths)
                rows: list[tuple[str, str]] = []

                for name, path in zip(image_values, paths):

                    try:

                        file_size = format_bytes(path.stat().st_size)

                    except OSError:

                        file_size = "Missing"

                    rows.append((name.upper(), f"{path}  |  {file_size}"))

                self.image_storage_rows[instance.id] = tuple(rows)

            except (OSError, ValueError) as error:

                self.image_errors[instance.id] = str(error)

        self.used_space = self.backend.disk_usage(image_paths)

    def run(self,) -> None:

        hello_imgui.set_assets_folder(str(self.root / "gui" / "assets"))
        parameters = hello_imgui.RunnerParams()
        parameters.app_window_params.window_title = "HarmonyOS Emulator Manager - Kurumi"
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

        self.mcp_controller.guest.close()
        try:
            self.mcp.stop()
        except RuntimeError:
            pass
        self.backend.shutdown()
        self.events = queue.SimpleQueue()

    def render(self,) -> None:

        self._drain_events()
        self.mcp.bridge.drain()
        self._refresh_harmony_logs()
        self._poll_network_capture()
        self._poll_http_proxy()
        self._refresh_kernel_events()
        self._refresh_input_recording()
        self._refresh_screen_recording()
        self._poll_arkui_live()
        self._refresh_syscall_trace()
        self._poll_file_dialog()
        self._request_status()
        self._render_shell()
        self._render_modals()
        self._render_toasts()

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

            selected = self.page == name and not self.detail_instance_id

            if self._nav_button(label, selected, sidebar_width - 16.0, name):

                self.page = name
                self.detail_instance_id = ""
                self.search = ""

            if compact and imgui.is_item_hovered():

                imgui.set_tooltip(name)

        if not compact:

            imgui.set_cursor_pos_y(

                max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 72.0)

            )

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

        if self.search.strip():

            self._render_search_results()

        elif self.detail_instance_id:

            self._render_instance_detail()

        elif self.page == "Overview":

            self._render_overview()

        elif self.page == "Instances":

            self._render_instances()

        elif self.page == "Images":

            self._render_images()

        elif self.page == "Downloads":

            self._render_downloads()

        elif self.page == "Activity":

            self._render_activity()

        elif self.page == "Research":

            self._render_research()

        elif self.page == "Settings":

            self._render_settings()

        elif self.page == "About":

            self._render_about()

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

        title = (

            "Search"
            if self.search.strip()
            else "Instance Details"
            if self.detail_instance_id
            else self.page

        )
        imgui.text(title)

        if self.font_bold is not None:

            imgui.pop_font()

        if imgui.get_window_width() >= 520.0 or self.search:

            imgui.same_line(132.0)
            remaining_width = imgui.get_content_region_avail().x
            search_width = max(80.0, min(360.0, remaining_width - 184.0))
            imgui.set_next_item_width(search_width)
            _, self.search = imgui.input_text_with_hint(

                "##global-search",
                "Search resources...",
                self.search,

            )

        imgui.same_line(self._right_x(152.0))

        if self._icon_button(fa.ICON_FA_SYNC, "Refresh", "refresh"):

            self._reload_data()
            self._request_status(force=True)
            self._toast("Interface data refreshed", "success")

        imgui.same_line()

        if self._icon_button("\uf15c", "System logs", "logs"):

            self._open_modal("Logs")

        imgui.same_line()

        if self._icon_button(fa.ICON_FA_TERMINAL, "HDC Shell", "shell"):

            if self.status_snapshot.running:

                self._open_modal("HDC Shell")

            else:

                self._toast(

                    "Start an instance before opening the HDC shell",
                    "error",

                )

        imgui.same_line()
        theme_icon = fa.ICON_FA_SUN if self.dark else fa.ICON_FA_MOON

        if self._icon_button(theme_icon, "Toggle appearance", "theme"):

            self.dark = not self.dark
            apply_theme(self.dark)
            self.settings["appearance"] = "Dark" if self.dark else "Light"
            self.store.save_settings(self.settings)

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

        active_downloads = sum(

            download.status in ACTIVE_DOWNLOAD_STATES
            for download in self.downloads

        )
        values = (

            ("Total instances", str(len(self.instances)), ""),
            ("Running", "1" if self.status_snapshot.running else "0", ""),
            ("Configured", str(len(self.installed_images)), "image sets"),
            ("Active downloads", str(active_downloads), ""),
            ("Used space", format_bytes(self.used_space), ""),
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

    def _render_instances(self,) -> None:

        if self._primary_button(f"{fa.ICON_FA_PLUS}  New Instance"):

            self._open_instance_modal(None)

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_STOP}  Stop Running"):

            self._stop_runtime()

        imgui.same_line()
        imgui.set_next_item_width(max(220.0, imgui.get_content_region_avail().x))
        _, self.instance_filter = imgui.input_text_with_hint(

            "##instance-filter",
            "Filter instances...",
            self.instance_filter,

        )
        needle = self.instance_filter.casefold().strip()
        records = [

            instance
            for instance in self.instances
            if not needle
            or needle
            in f"{instance.name} {instance.version} {instance.architecture}".casefold()

        ]

        if not records:

            self._empty_state(

                "No matching instances",
                "Create a device or change the current filter.",

            )

            return

        if imgui.begin_table("instances-table", 9, TABLE_FLAGS, (0.0, -1.0)):

            columns = (

                ("NAME", 2.2),
                ("STATE", 0.8),
                ("VERSION", 1.3),
                ("ARCH", 0.8),
                ("RESOLUTION", 0.9),
                ("CPUS", 0.5),
                ("RAM", 0.8),
                ("ACCEL", 0.7),

            )

            for label, width in columns:

                imgui.table_setup_column(

                    label,
                    imgui.TableColumnFlags_.width_stretch,
                    width,

                )

            imgui.table_setup_column(

                "ACTIONS",
                imgui.TableColumnFlags_.width_fixed,
                240.0,

            )
            imgui.table_headers_row()

            for instance in records:

                active = self._is_active(instance)
                imgui.push_id(instance.id)
                imgui.table_next_row(0, 42.0)
                imgui.table_next_column()

                if imgui.selectable(

                    instance.name,
                    False,
                    imgui.SelectableFlags_.none,
                    ImVec2(0.0, 30.0),

                )[0]:

                    self.detail_instance_id = instance.id

                values = (

                    "Running" if active else "Stopped",
                    instance.version,
                    instance.architecture,
                    instance.resolution,
                    str(instance.cpus),
                    format_bytes(instance.memory_mib * 1024 * 1024),
                    instance.accelerator,

                )

                for index, value in enumerate(values):

                    imgui.table_next_column()
                    imgui.align_text_to_frame_padding()

                    if index == 0:

                        self._status_text(value)

                    else:

                        imgui.text(value)

                imgui.table_next_column()

                if self._icon_button(

                    fa.ICON_FA_STOP if active else fa.ICON_FA_PLAY,
                    "Stop" if active else "Start",
                    "run",

                ):

                    self._stop_runtime() if active else self._start_instance(instance)

                imgui.same_line()

                if self._icon_button("\uf040", "Edit", "edit"):

                    self._open_instance_modal(instance)

                imgui.same_line()

                if self._icon_button(fa.ICON_FA_COPY, "Clone", "clone"):

                    self._clone_instance(instance)

                imgui.same_line()

                if self._icon_button(fa.ICON_FA_BUG, "Trace syscalls", "trace"):

                    self._open_research_tool("syscalls", instance)

                imgui.same_line()

                if self._icon_button("\uf08e", "Open details", "open"):

                    self.detail_instance_id = instance.id

                imgui.same_line()

                if self._icon_button(fa.ICON_FA_TRASH, "Delete", "delete"):

                    self._open_modal("Delete Instance", instance)

                imgui.pop_id()

            imgui.end_table()

    def _render_images(self,) -> None:

        if imgui.begin_tab_bar("image-tabs"):

            for name in ("Installed", "Available"):

                visible, _ = imgui.begin_tab_item(name)

                if visible:

                    self.images_tab = name
                    imgui.end_tab_item()

            imgui.end_tab_bar()

        imgui.same_line(self._right_x(150.0))

        if self._primary_button(f"{fa.ICON_FA_PLUS}  Import Image Set"):

            self._open_instance_modal(None)

        if self.images_tab == "Available":

            installed = self.present_image_ids

            if self.catalog_error:
                imgui.text_wrapped(self.catalog_error)
                return

            if imgui.begin_table("available-images", 4, TABLE_FLAGS, (0.0, -1.0)):

                imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 1.2)
                imgui.table_setup_column("VERSION (API)", imgui.TableColumnFlags_.width_stretch, 2.0)
                imgui.table_setup_column("ARCHITECTURE", imgui.TableColumnFlags_.width_stretch, 1.0)
                imgui.table_setup_column("STATUS", imgui.TableColumnFlags_.width_fixed, 150.0)
                imgui.table_headers_row()

                for item in self.image_catalog:

                    imgui.table_next_row(0, 38.0)
                    imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.name)
                    imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.version)
                    imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.architecture)
                    imgui.table_next_column(); imgui.align_text_to_frame_padding()

                    if item.identifier in installed:

                        self._status_text("Installed")

                    elif item.available:

                        if imgui.button(f"Open Downloads##{item.identifier}"):

                            self.page = "Downloads"
                            self._open_download_modal()

                    else:

                        imgui.text_colored(palette(self.dark)["muted"], "Unavailable")

                imgui.end_table()

            return

        if not self.installed_images:

            self._empty_state(

                "No installed image sets",
                "Download a HarmonyOS system image or import files already available on this host.",

            )

            return

        for image in self.installed_images:

            imgui.push_id(f"image-{image.id}")
            imgui.begin_child(

                "card",
                (0.0, 200.0),
                imgui.ChildFlags_.borders,
                imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

            )
            imgui.text(image.version)
            imgui.same_line()
            imgui.text_colored(

                palette(self.dark)["muted"],
                f"API {image.api}  |  {image.architecture}  |  {format_bytes(self.installed_image_sizes.get(image.id, 0))}",

            )
            imgui.same_line(self._right_x(76.0))

            if imgui.button("Verify"):

                try:

                    validate_image_files(image)
                    self._toast(f"Verified {image.version}", "success")

                except ValueError as error:

                    self._toast(str(error), "error")

            imgui.separator()

            if imgui.begin_table(

                "components",
                4,
                imgui.TableFlags_.sizing_stretch_same,

            ):

                for name, path_value in (

                    ("kernel", image.kernel),
                    ("ramdisk", image.source_ramdisk),
                    ("system", image.system),
                    ("vendor", image.vendor),
                    ("sys_prod", image.sys_prod),
                    ("userdata", image.userdata),

                ):

                    imgui.table_next_column()
                    imgui.text(name.replace("_", " ").upper())
                    imgui.text_colored(

                        palette(self.dark)["muted"],
                        Path(path_value).name,

                    )

                imgui.end_table()

            if not image.boot_supported:
                reason = "ARM64 boot is not supported" if image.architecture == "arm64" else "Runtime ramdisk unavailable"
                imgui.text_colored(palette(self.dark)["muted"], f"Download only | {reason}")
            if not image.runtime_ramdisk or not Path(image.runtime_ramdisk).is_file() or not image.boot_supported:
                supported = any(item.identifier == image.id and item.boot_supported and item.architecture == 'x86_64'
                                and item.api == 18 for item in self.image_catalog)
                if supported and imgui.button(f'{fa.ICON_FA_COG}  Prepare image'):
                    try:
                        self.backend.image_downloader.prepare_installed(
                            image.id, lambda success, message: self.events.put(('image-prepared', (success, message))))
                    except (OSError, RuntimeError, ValueError) as error:
                        self._toast(str(error), 'error')

            imgui.end_child()
            imgui.pop_id()

    def _render_downloads(self,) -> None:

        imgui.begin_child(

            "downloads-toolbar",
            (0.0, 52.0),
            imgui.ChildFlags_.borders,
            imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

        )
        imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 5.0)
        imgui.align_text_to_frame_padding()
        imgui.text("Image transfers")
        imgui.same_line(self._right_x(132.0))

        if self._primary_button(f"{fa.ICON_FA_DOWNLOAD}  New Download"):

            self._open_download_modal()

        imgui.end_child()
        imgui.spacing()

        if not self.downloads:

            imgui.begin_child(

                "downloads-empty",
                (0.0, 0.0),
                imgui.ChildFlags_.borders,
                imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

            )
            title = "No downloads"
            detail = self.catalog_error or "No image transfers"
            available = imgui.get_content_region_avail()
            top = imgui.get_cursor_pos_y()
            imgui.set_cursor_pos_y(top + max(24.0, available.y * 0.34))
            imgui.set_cursor_pos_x(

                max(

                    imgui.get_cursor_pos_x(),
                    (imgui.get_window_width() - imgui.calc_text_size(title).x) * 0.5,

                )

            )
            imgui.text(title)
            imgui.set_cursor_pos_x(

                max(

                    imgui.get_cursor_pos_x(),
                    (imgui.get_window_width() - imgui.calc_text_size(detail).x) * 0.5,

                )

            )
            imgui.text_colored(palette(self.dark)["muted"], detail)
            imgui.end_child()

            return

        clipper = imgui.ListClipper()
        clipper.begin(len(self.downloads), 159.0)

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                record = self.downloads[index]
                imgui.push_id(record.id)
                imgui.begin_child("download-card", (0.0, 152.0), imgui.ChildFlags_.borders)
                imgui.text(record.name)
                imgui.same_line(self._right_x(100.0))
                self._status_text(record.status)
                self._download_text(record.destination, palette(self.dark)["muted"])
                imgui.progress_bar(

                    record.progress,
                    (-1.0, 16.0),
                    f"{record.progress * 100:.0f}%",

                )
                detail = record.error or (

                    f"{format_bytes(record.downloaded)} / "
                    f"{format_bytes(record.total) if record.total else 'Unknown'}"
                    f"  |  {format_bytes(int(record.speed))}/s"

                )
                self._download_text(

                    detail,

                    (

                        palette(self.dark)["error"]
                        if record.error
                        else palette(self.dark)["muted"]

                    ),
                )
                if record.catalog_id:
                    if record.status in ACTIVE_DOWNLOAD_STATES and record.status != "Cancelling":
                        if self._icon_button(fa.ICON_FA_PAUSE, "Pause", "pause-download"):
                            self.backend.image_downloader.control(record.id)
                    elif record.status not in {"Complete", "Cancelling"}:
                        if self._icon_button(fa.ICON_FA_SYNC, "Resume or retry", "retry-download"):
                            self._start_image_download(record.catalog_id)
                    if record.status not in {"Complete", "Cancelled"}:
                        if record.status != "Cancelling":
                            imgui.same_line()
                        if self._icon_button(fa.ICON_FA_TIMES, "Cancel download", "cancel-download",
                                             disabled=record.status == "Cancelling"):
                            self._cancel_image_download(record.id)
                    if record.status in {"Cancelled", "Complete"}:
                        if record.status == "Cancelled":
                            imgui.same_line()
                        if self._icon_button(fa.ICON_FA_TRASH, "Remove from downloads", "remove-download"):
                            self._remove_image_download(record.id)
                imgui.end_child()
                imgui.pop_id()

        clipper.end()

    @staticmethod
    def _download_text(text: str, color: Any,) -> None:

        width = imgui.get_content_region_avail().x
        display = text
        if imgui.calc_text_size(text).x > width:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if imgui.calc_text_size(text[:middle] + "...").x <= width:
                    low = middle
                else:
                    high = middle - 1
            display = text[:low] + "..."
        imgui.text_colored(color, display)
        if display != text and imgui.is_item_hovered():
            imgui.set_tooltip(text)

    def _render_activity(self,) -> None:

        filters = ("All", "Success", "Info", "Error")
        current = filters.index(self.activity_filter)
        imgui.set_next_item_width(180.0)
        changed, current = imgui.combo("##activity-filter", current, filters)

        if changed:

            self.activity_filter = filters[current]

        imgui.same_line(self._right_x(60.0))

        if imgui.button("Clear"):

            self._open_modal("Clear Activity")

        selected = self.activity_filter.casefold()
        records = [

            record
            for record in self.activities
            if selected == "all" or record.level.casefold() == selected

        ]

        if imgui.begin_table("activity-table", 4, TABLE_FLAGS, (0.0, -1.0)):

            imgui.table_setup_column("LEVEL", imgui.TableColumnFlags_.width_fixed, 90.0)
            imgui.table_setup_column("EVENT", imgui.TableColumnFlags_.width_fixed, 220.0)
            imgui.table_setup_column("DETAIL", imgui.TableColumnFlags_.width_stretch, 1.0)
            imgui.table_setup_column("TIMESTAMP", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(records))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    record = records[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    self._status_text(record.level.title())
                    imgui.table_next_column()
                    imgui.text(one_line(record.title, 80))
                    imgui.table_next_column()
                    imgui.text(one_line(record.detail, 220))
                    imgui.table_next_column()
                    imgui.text(timestamp(record.timestamp))

            clipper.end()
            imgui.end_table()

    def _render_research(self,) -> None:

        if not self.instances:

            self._empty_state(

                "No instances",
                "Create an instance before opening the research tools.",

            )

            return

        self.research_target = min(self.research_target, len(self.instances) - 1)
        labels = [f"{instance.name}  [{instance.id}]" for instance in self.instances]
        imgui.text_colored(palette(self.dark)["muted"], "TARGET INSTANCE")
        imgui.same_line()
        imgui.set_next_item_width(max(240.0, imgui.get_content_region_avail().x * 0.45))
        _, self.research_target = imgui.combo(

            "##research-target",
            self.research_target,
            labels,

        )
        imgui.same_line()

        for index, category in enumerate(("Runtime", "Analysis", "Workflow")):

            if index:

                imgui.same_line()

            if self._nav_button(

                category,
                self.research_category == category,
                104.0,
                f"research-{category}",

            ):

                self.research_category = category

        imgui.separator()
        tools = [

            tool
            for tool in RESEARCH_TOOLS
            if tool.category == self.research_category

        ]
        available = imgui.get_content_region_avail().x
        columns = 1 if available < 720.0 else 2
        card_width = max(300.0, (available - 8.0) / columns)

        for index, tool in enumerate(tools):

            imgui.push_id(tool.key)
            imgui.begin_child("tool-card", (card_width, 116.0), imgui.ChildFlags_.borders)
            imgui.text(tool.title)
            imgui.same_line(self._right_x(75.0))
            imgui.text_colored(palette(self.dark)["muted"], tool.category.upper())
            imgui.text_wrapped(tool.description)
            imgui.set_cursor_pos_y(max(imgui.get_cursor_pos_y(), 76.0))

            if imgui.button("Open", (70.0, 27.0)):

                self._open_research_tool(

                    tool.key,
                    self.instances[self.research_target],

                )

            imgui.end_child()
            imgui.pop_id()

            if index % columns != columns - 1:

                imgui.same_line()

    def _render_settings(self,) -> None:

        settings = self.settings
        imgui.begin_child("appearance-settings", (0.0, 86.0), imgui.ChildFlags_.borders)
        self._section_header("Appearance")
        choices = ("Light", "Dark")
        current = 1 if self.dark else 0
        imgui.set_next_item_width(180.0)
        changed, current = imgui.combo("Application theme", current, choices)

        if changed:

            self.dark = current == 1
            apply_theme(self.dark)
            settings["appearance"] = choices[current]
            self.store.save_settings(settings)

        imgui.end_child()

        if not hasattr(self, "settings_form"):

            self.settings_form = {

                "default_cpus": int(settings["default_cpus"]),
                "default_memory_mib": int(settings["default_memory_mib"]),
                "default_hdc_port": int(settings["default_hdc_port"]),
                "downloads_directory": str(settings["downloads_directory"]),

            }

        imgui.begin_child("emulator-defaults", (0.0, 230.0), imgui.ChildFlags_.borders)
        self._section_header("Emulator defaults")
        _, self.settings_form["default_cpus"] = imgui.input_int(

            "Virtual CPUs",
            self.settings_form["default_cpus"],

        )
        _, self.settings_form["default_memory_mib"] = imgui.input_int(

            "Memory (MiB)",
            self.settings_form["default_memory_mib"],
            256,
            1024,

        )
        _, self.settings_form["default_hdc_port"] = imgui.input_int(

            "HDC host port",
            self.settings_form["default_hdc_port"],

        )
        _, self.settings_form["downloads_directory"] = imgui.input_text(

            "Downloads directory",
            self.settings_form["downloads_directory"],

        )

        if self._primary_button("Save Settings"):

            self._save_settings()

        imgui.end_child()
        imgui.spacing()
        self._render_mcp_settings()
        imgui.spacing()
        self._ensure_diagnostics()
        imgui.begin_child("runtime-diagnostics", (0.0, 0.0), imgui.ChildFlags_.borders)
        self._section_header("Runtime diagnostics")

        if self.diagnostics is None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Collecting runtime information...",

            )

        elif imgui.begin_table(

            "diagnostics-table",
            2,
            imgui.TableFlags_.row_bg | imgui.TableFlags_.borders_inner_h,

        ):

            imgui.table_setup_column("KEY", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch)

            for label, value in self.diagnostics.items():

                imgui.table_next_row()
                imgui.table_next_column()
                imgui.text_colored(palette(self.dark)["muted"], label.upper())
                imgui.table_next_column()
                imgui.text_wrapped(value)

            imgui.end_table()

        imgui.end_child()

    def _render_mcp_settings(self) -> None:

        service = self.mcp
        imgui.begin_child('local-mcp-settings', (0.0, 210.0), imgui.ChildFlags_.borders)
        self._section_header('Model Context Protocol')
        changed, enabled = imgui.checkbox('Enable local MCP', service.active)
        if changed:
            self.mcp_error = ''
            try:
                if enabled:
                    service.start(self.mcp_port, self.mcp_allow_control, self.mcp_allow_guest, self.mcp_allow_workspace)
                else:
                    service.stop()
                self.store.add_activity('info', 'Local MCP', 'Enabled' if enabled else 'Disabled')
            except (OSError, RuntimeError, ValueError) as error:
                self.mcp_error = str(error)
        imgui.same_line()
        _, self.mcp_allow_control = imgui.checkbox('Allow GUI control', self.mcp_allow_control)
        service.bridge.control_enabled = self.mcp_allow_control
        imgui.same_line()
        imgui.text_colored(palette(self.dark)['muted'], service.state)
        _, self.mcp_allow_guest = imgui.checkbox('Allow guest access', self.mcp_allow_guest)
        if imgui.is_item_hovered():
            imgui.set_tooltip('Read guest Research data, control log/trace collection and instances, capture the display and interact with ArkUI')
        service.bridge.guest_enabled = self.mcp_allow_guest
        _, self.mcp_allow_workspace = imgui.checkbox('Allow workspace access', self.mcp_allow_workspace)
        if imgui.is_item_hovered():
            imgui.set_tooltip('Read local Research Workspace sessions, artifact metadata and verified notes without a running instance')
        service.bridge.workspace_enabled = self.mcp_allow_workspace
        imgui.begin_disabled(service.active)
        imgui.set_next_item_width(130.0)
        _, self.mcp_port = imgui.input_int('Local port', self.mcp_port, 0, 0)
        imgui.end_disabled()
        imgui.same_line()
        imgui.text(service.endpoint)
        imgui.begin_disabled(not service.active)
        if imgui.button(f'{fa.ICON_FA_COPY}  Copy endpoint'):
            imgui.set_clipboard_text(service.endpoint)
        imgui.same_line()
        if imgui.button(f'{fa.ICON_FA_KEY}  Copy token'):
            imgui.set_clipboard_text(service.token)
        imgui.end_disabled()
        operation = self.mcp_controller.guest.current or self.mcp_last_operation
        if operation is not None:
            imgui.text(f"{operation['action']} | {operation['state']} | {operation['operation_id'][:8]}")
        error = self.mcp_error or service.error
        if error:
            imgui.push_style_color(imgui.Col_.text, palette(self.dark)['error'])
            imgui.text_wrapped(error)
            imgui.pop_style_color()
        imgui.end_child()

    def _save_settings(self,) -> None:

        cpus = int(self.settings_form["default_cpus"])
        memory = int(self.settings_form["default_memory_mib"])
        port = int(self.settings_form["default_hdc_port"])
        downloads_directory = str(self.settings_form["downloads_directory"]).strip()

        if not 1 <= cpus <= 64:

            self._toast("Virtual CPUs must be between 1 and 64", "error")

            return

        if memory < 512:

            self._toast("Memory must be at least 512 MiB", "error")

            return

        if not 1 <= port <= 65535:

            self._toast("HDC port must be between 1 and 65535", "error")

            return

        if not downloads_directory:

            self._toast("Downloads directory is required", "error")

            return

        self.settings.update(

            {

                "appearance": "Dark" if self.dark else "Light",
                "default_cpus": cpus,
                "default_memory_mib": memory,
                "default_hdc_port": port,
                "downloads_directory": downloads_directory,

            }

        )
        self.store.save_settings(self.settings)
        self._toast("Settings saved", "success")

    def _render_about(self,) -> None:

        self._ensure_diagnostics()
        available = imgui.get_content_region_avail()
        image_width = max(280.0, available.x - 24.0)
        image_height = min(300.0, max(210.0, available.y * 0.42))
        source_aspect = 1264.0 / 848.0
        target_aspect = image_width / image_height
        visible_height = min(1.0, source_aspect / target_aspect)
        crop_top = (1.0 - visible_height) * 0.34
        crop_bottom = crop_top + visible_height
        brand_height = image_height + 76.0
        imgui.begin_child("about-brand", (0.0, brand_height), imgui.ChildFlags_.borders)
        title = "HarmonyOS Emulator Kurumi"
        imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 8.0)
        imgui.push_font(self.font_bold, 18.0)
        title_width = imgui.calc_text_size(title).x
        imgui.set_cursor_pos_x(max(12.0, (imgui.get_content_region_avail().x - title_width) * 0.5))
        imgui.text(title)
        imgui.pop_font()
        imgui.spacing()
        imgui.separator()
        imgui.spacing()
        imgui.set_cursor_pos_x(max(12.0, (imgui.get_content_region_avail().x - image_width) * 0.5))

        try:

            hello_imgui.image_from_asset(

                "kurumi-about.jpeg",
                (image_width, image_height),
                ImVec2(0.0, crop_top),
                ImVec2(1.0, crop_bottom),

            )

        except RuntimeError:

            imgui.button("HarmonyOS Emulator Kurumi", (image_width, image_height))

        imgui.end_child()
        imgui.spacing()
        imgui.begin_child("about-diagnostics", (0.0, 0.0), imgui.ChildFlags_.borders)
        self._section_header("Environment")

        if self.diagnostics is None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Collecting runtime information...",

            )

        else:

            self._key_value_table("about-environment", tuple(self.diagnostics.items()))

        imgui.end_child()

    def _render_search_results(self,) -> None:

        needle = self.search.casefold().strip()
        instances = [

            instance
            for instance in self.instances
            if needle
            in (

                f"{instance.name} {instance.version} "
                f"{instance.architecture} {instance.config}"

            ).casefold()

        ]
        image_sets = [

            (instance, images)
            for instance, images, _size in self.image_sets
            if needle
            in (

                f"{instance.name} {instance.version} "
                + " ".join(str(path) for path in asdict(images).values())

            ).casefold()

        ]
        downloads = [

            download
            for download in self.downloads
            if needle
            in (

                f"{download.name} {download.url} "
                f"{download.destination} {download.status}"

            ).casefold()

        ]
        activities = [

            activity
            for activity in self.activities
            if needle
            in f"{activity.level} {activity.title} {activity.detail}".casefold()

        ][:100]
        tools = [

            tool
            for tool in RESEARCH_TOOLS
            if needle in f"{tool.title} {tool.category} {tool.description}".casefold()

        ]
        sections = [

            name
            for name, _icon in self.NAVIGATION
            if needle in name.casefold()

        ]
        total = (

            len(instances)
            + len(image_sets)
            + len(downloads)
            + len(activities)
            + len(tools)
            + len(sections)

        )
        imgui.text(f'Results for "{self.search}"')
        imgui.same_line()
        imgui.text_colored(palette(self.dark)["muted"], f"{total} results")
        imgui.separator()

        if not total:

            self._empty_state(

                "No matching resources",
                "Try an instance name, version, path, activity or section.",

            )

            return

        if instances and imgui.collapsing_header(

            "Instances",
            imgui.TreeNodeFlags_.default_open,

        ):

            for instance in instances:

                if imgui.selectable(

                    f"{instance.name}##search-instance-{instance.id}",
                    False,

                )[0]:

                    self.search = ""
                    self.detail_instance_id = instance.id

                self._render_search_metadata(

                    f"{instance.version}  |  {instance.architecture}"

                )

        if image_sets and imgui.collapsing_header(

            "Image Sets",
            imgui.TreeNodeFlags_.default_open,

        ):

            for instance, images in image_sets:

                if imgui.selectable(

                    f"{instance.name}##search-images-{instance.id}",
                    False,

                )[0]:

                    self.search = ""
                    self.page = "Images"

                self._render_search_metadata(Path(images.system).name)

        if downloads and imgui.collapsing_header(

            "Downloads",
            imgui.TreeNodeFlags_.default_open,

        ):

            for download in downloads:

                if imgui.selectable(

                    f"{download.name}##search-download-{download.id}",
                    False,

                )[0]:

                    self.search = ""
                    self.page = "Downloads"

                self._render_search_metadata(download.status, status=True)

        if activities and imgui.collapsing_header(

            "Activity",
            imgui.TreeNodeFlags_.default_open,

        ):

            for index, activity in enumerate(activities):

                if imgui.selectable(

                    f"{activity.title}##search-activity-{index}",
                    False,

                )[0]:

                    self.search = ""
                    self.page = "Activity"

                self._render_search_metadata(timestamp(activity.timestamp))

        if tools and imgui.collapsing_header(

            "Research",
            imgui.TreeNodeFlags_.default_open,

        ):

            for tool in tools:

                if imgui.selectable(

                    f"{tool.title}##search-tool-{tool.key}",
                    False,

                )[0]:

                    self.search = ""
                    self.page = "Research"
                    self.research_category = tool.category

                self._render_search_metadata(tool.category)

        if sections and imgui.collapsing_header(

            "Sections",
            imgui.TreeNodeFlags_.default_open,

        ):

            for name in sections:

                if imgui.selectable(f"{name}##search-section", False)[0]:

                    self.search = ""
                    self.page = name

    def _render_search_metadata(self, value: str, status: bool = False,) -> None:

        wide = imgui.get_window_width() >= 620.0

        if wide:

            imgui.same_line(340.0)

        else:

            imgui.indent(16.0)

        if status:

            self._status_text(value)

        else:

            imgui.text_colored(palette(self.dark)["muted"], value)

        if not wide:

            imgui.unindent(16.0)

    def _render_instance_detail(self,) -> None:

        instance = next(

            (

                current
                for current in self.instances
                if current.id == self.detail_instance_id

            ),
            None,

        )

        if instance is None:

            self.detail_instance_id = ""

            return

        active = self._is_active(instance)

        if imgui.button(f"{fa.ICON_FA_ARROW_LEFT}  Back"):

            self.detail_instance_id = ""
            self.page = "Instances"

        imgui.same_line()
        imgui.text(instance.name)
        imgui.same_line()
        self._status_text("Running" if active else "Stopped")
        imgui.same_line(self._right_x(330.0))

        if imgui.button(f"{fa.ICON_FA_TERMINAL}  Shell"):

            if active:

                self._open_modal("HDC Shell")

            else:

                self._toast("Start this instance before opening the shell", "error")

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_PENCIL_ALT}  Edit"):

            self._open_instance_modal(instance)

        imgui.same_line()

        action = fa.ICON_FA_STOP if active else fa.ICON_FA_PLAY
        label = "Stop" if active else "Start"

        if self._primary_button(f"{action}  {label}"):

            self._stop_runtime() if active else self._start_instance(instance)

        if imgui.begin_tab_bar("instance-detail-tabs"):

            visible, _ = imgui.begin_tab_item("Summary")

            if visible:

                details = (

                    ("Version", instance.version),
                    ("Architecture", instance.architecture),
                    ("Resolution", instance.resolution),
                    ("Virtual CPUs", str(instance.cpus)),
                    ("Memory", format_bytes(instance.memory_mib * 1024 * 1024)),
                    ("Accelerator", instance.accelerator),
                    ("Configuration", instance.config),
                    ("Last run", timestamp(instance.last_run)),

                )
                self._key_value_table("summary-table", details)
                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Storage")

            if visible:

                rows = self.image_storage_rows.get(instance.id)

                if rows is not None:

                    self._key_value_table("storage-table", rows)

                else:

                    imgui.text_colored(

                        palette(self.dark)["error"],
                        self.image_errors.get(instance.id, "Storage metadata is unavailable"),

                    )

                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Network")

            if visible:

                self._key_value_table(

                    "network-table",
                    (

                        ("Backend", "QEMU user networking (SLIRP)"),
                        ("Adapter", "Intel e1000"),
                        ("Guest address", "10.0.2.15 after DHCP"),
                        ("HDC endpoint", f"127.0.0.1:{instance.hdc_port}"),
                        ("Connectivity", "Active" if active else "Stopped"),

                    ),

                )
                imgui.end_tab_item()

            imgui.end_tab_bar()

    @staticmethod
    def _key_value_table(identifier: str, rows: Any,) -> None:

        flags = imgui.TableFlags_.row_bg | imgui.TableFlags_.borders_inner_h

        if imgui.begin_table(identifier, 2, flags):

            imgui.table_setup_column(

                "KEY",
                imgui.TableColumnFlags_.width_fixed,
                160.0,

            )
            imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch)

            for label, value in rows:

                imgui.table_next_row()
                imgui.table_next_column()
                imgui.text(str(label))
                imgui.table_next_column()
                imgui.text_wrapped(str(value))

            imgui.end_table()

    def _render_placeholder(self,) -> None:

        imgui.spacing()
        imgui.text(self.page)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "This view will use the emulator manager runtime.",

        )

    def _primary_button(

        self,
        label: str,
        size: tuple[float, float] = (0.0, 0.0),
        *,
        disabled: bool = False,

    ) -> bool:

        colors = palette(self.dark)
        imgui.push_style_color(imgui.Col_.button, colors["primary"])
        imgui.push_style_color(imgui.Col_.button_hovered, colors["primary_hover"])
        imgui.push_style_color(imgui.Col_.button_active, colors["primary_hover"])
        imgui.push_style_color(imgui.Col_.text, colors["on_primary"])
        imgui.begin_disabled(disabled)

        try:

            clicked = imgui.button(label, size)

        finally:

            imgui.end_disabled()
            imgui.pop_style_color(4)

        return clicked and not disabled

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
        normalized = value.casefold()
        color = (

            colors["success"]
            if normalized in {"complete", "connected", "ready", "running", "success"}
            else colors["error"]
            if normalized in {"error", "failed", "missing"}
            else colors["warning"]
            if normalized in {"downloading", "preparing", "queued", "starting", "waiting"}
            else colors["info"]
            if normalized == "info"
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

    def _ensure_diagnostics(self,) -> None:

        if self.diagnostics is not None or self.diagnostics_loading:

            return

        self.diagnostics_loading = True

        def worker() -> None:

            values = self.backend.diagnostics()
            self.events.put(("diagnostics", values))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_events(self,) -> None:

        while True:

            try:

                event, payload = self.events.get_nowait()

            except queue.Empty:

                break

            if event == "status":

                self.status_snapshot, self.tool_status = payload

            elif event == "command":

                label, success, output = payload
                self._reload_data()
                self._request_status(force=True)
                message = output or f"{label} completed"
                self._toast(message, "success" if success else "error", 7.0)

            elif event == "download":

                self._reload_data()

            elif event == 'image-prepared':
                success, message = payload
                self._reload_data()
                self._toast(message, 'success' if success else 'error')

            elif event == "diagnostics":

                self.diagnostics = payload
                self.diagnostics_loading = False

            elif event == "shell":

                success, output = payload
                self._complete_shell(success, output)

            elif event == "memory-processes":

                self._complete_memory_processes(*payload)

            elif event == "filesystem":

                self._complete_filesystem(*payload)

            elif event == "filesystem-download":

                self._complete_filesystem_download(*payload)

            elif event == "processes":

                self._complete_processes(*payload)

            elif event == "process-details":

                self._complete_process_details(*payload)

            elif event == "applications":

                self._complete_applications(*payload)

            elif event == "application-details":

                self._complete_application_details(*payload)

            elif event == "application-operation":

                self._complete_application_operation(*payload)

            elif event == "network-sockets":

                self._complete_network_sockets(*payload)

            elif event == "network-packets":

                self._complete_network_packets(*payload)

            elif event == "network-capture":

                self._complete_network_capture(*payload)

            elif event == "http-proxy":

                self._complete_http_proxy(*payload)

            elif event == "http-proxy-refresh":

                self._complete_http_proxy_refresh(*payload)

            elif event == "http-proxy-ca":

                self._complete_http_proxy_ca(*payload)

            elif event == "memory-maps":

                self._complete_memory_maps(*payload)

            elif event == "memory-dump":

                self._complete_memory_dump(*payload)

            elif event == "crashes":

                self._complete_crash_scan(*payload)

            elif event == "crash-report":

                self._complete_crash_report(*payload)

            elif event == "crash-download":

                self._complete_crash_download(*payload)

            elif event == "qemu-devices":

                self._complete_qemu_devices(*payload)

            elif event == "system-properties":

                self._complete_system_properties(*payload)

            elif event == "arkui":

                self._complete_arkui(*payload)

            elif event == "arkui-action":

                self._complete_arkui_action(*payload)

            elif event == "input-operation":

                self._complete_input_operation(*payload)

            elif event == "screen-recording":

                self._complete_screen_recording(*payload)

            elif event == "snapshots":

                self._complete_snapshot_operation(*payload)

            elif event == "provision-progress":

                self.provisioning_progress = str(payload)

            elif event == "provision-complete":

                self._complete_provisioning(*payload)

            elif event == "workspace-import":

                self._complete_workspace_import(*payload)

            elif event == 'mcp-operation':

                self._complete_mcp_operation(*payload)

    def _complete_mcp_operation(self, result: dict, snapshot: ArkUiSnapshot | ResearchUpdate | None) -> None:

        self.mcp_last_operation = result
        self._reload_data()
        self._request_status(force=True)
        self._toast(f"MCP {result['action']}: {result['state']}", 'error' if result['state'] == 'Failed' else 'success')
        if result['state'] == 'Succeeded' and result['action'] in {'start-network', 'control-network'}:
            self.network_capturing = result['result']['state'] == 'Running'
            self.network_last_packet_refresh = 0.0
            self.network_packet_error = ''
            if self.modal_name == 'Research Tool' and self.modal_payload[0].key == 'network' and not self.network_packet_busy:
                self._load_network_packets()
        if isinstance(snapshot, ResearchUpdate):
            self._apply_mcp_research(result, snapshot)
            return
        if snapshot is None or self.arkui_busy or self.modal_name != 'Research Tool':
            return
        spec, instance = self.modal_payload
        if spec.key != 'arkui' or instance.id != result['instance_id']:
            return
        try:
            self.mcp_controller.guest.layout(result['result']['snapshot_id'], instance.id)
        except (RuntimeError, ValueError):
            return
        self._complete_arkui(True, snapshot)

    def _apply_mcp_research(self, result: dict, update: ResearchUpdate) -> None:

        if self.modal_name != 'Research Tool':
            return
        spec, instance = self.modal_payload
        if instance.id != result['instance_id']:
            return
        targets = {'processes': ('processes', 'process_busy'), 'process-details': ('processes', 'process_details_busy'),
                   'applications': ('applications', 'application_busy'),
                   'application-details': ('applications', 'application_details_busy'),
                   'files': ('filesystem', 'filesystem_busy'), 'memory-maps': ('memory', 'memory_busy'),
                   'sockets': ('network', 'network_busy'), 'properties': ('properties', 'properties_busy'),
                   'crashes': ('crashes', 'crash_busy'), 'crash-report': ('crashes', 'crash_busy'),
                   'qemu-devices': ('qemu-devices', 'qemu_devices_busy'), 'snapshots': ('snapshots', 'snapshot_busy')}
        target, busy = targets[update.kind]
        if spec.key != target or getattr(self, busy):
            return
        try:
            self.mcp_controller.guest.research.record(result['result']['snapshot_id'], instance.id)
        except (RuntimeError, ValueError):
            return
        snapshot = update.snapshot
        if update.kind == 'processes':
            self.process_snapshot = snapshot
            self.process_selected = None
            self.process_details = None
            self.process_error = ''
            self._filter_processes(spec)
        elif update.kind == 'applications':
            self.application_snapshot = snapshot
            self.application_selected = None
            self.application_details = None
            self.application_error = ''
            self._filter_applications(spec)
        elif update.kind == 'files':
            self._complete_filesystem(True, snapshot)
        elif update.kind == 'memory-maps':
            if self.memory_processes and self.memory_processes[self.memory_process_index] == snapshot.process:
                self._complete_memory_maps(True, snapshot)
        elif update.kind == 'sockets':
            if self.network_view == 0:
                self._complete_network_sockets(True, snapshot)
        elif update.kind == 'properties':
            self._complete_system_properties(True, snapshot)
        elif update.kind == 'qemu-devices':
            self._complete_qemu_devices(True, snapshot)
        elif update.kind == 'snapshots':
            self.snapshot_error = ''
            self._complete_snapshot_operation(True, 'refresh', snapshot)
        elif update.kind == 'crashes':
            self.crash_snapshot = snapshot
            self.crash_selected = None
            self.crash_report = None
            self.crash_error = ''
            self._filter_crashes(spec)
        elif update.kind == 'crash-report':
            if self.crash_selected is not None and (
                self.crash_selected.remote_path, self.crash_selected.modified, self.crash_selected.size
            ) == (snapshot.artifact.remote_path, snapshot.artifact.modified, snapshot.artifact.size):
                self._complete_crash_report(True, snapshot)
        elif update.kind == 'process-details':
            if self.process_selected is not None and self.process_selected.pid == snapshot.pid:
                self.process_details = snapshot
                self.process_error = ''
        elif self.application_selected is not None and self.application_selected.bundle == snapshot.application.bundle:
            self._complete_application_details(True, snapshot.application.bundle, snapshot)

    def _run_backend(

        self,
        label: str,
        operation: Callable[[Callable[[bool, str], None]], None],

    ) -> None:

        self._toast(f"{label}...", "info")
        try:
            operation(lambda success, output: self.events.put(('command', (label, success, output))))
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(str(error), 'error')

    def _start_instance(self, instance: InstanceRecord,) -> None:

        self._run_backend(

            f"Starting {instance.name}",
            lambda callback: self.backend.start(instance, callback),

        )

    def _stop_runtime(self,) -> None:

        self._run_backend("Stopping instance", self.backend.stop)

    def _validate_instance(self, instance: InstanceRecord,) -> None:

        self._run_backend(

            f"Validating {instance.name}",
            lambda callback: self.backend.validate(instance, callback),

        )

    def _clone_instance(self, instance: InstanceRecord,) -> None:

        try:

            source = Path(instance.config)
            directory = self.store.data_directory / "instances" / f"{instance.id}-copy"
            suffix = 2

            while directory.exists():

                directory = (

                    self.store.data_directory
                    / "instances"
                    / f"{instance.id}-copy-{suffix}"

                )
                suffix += 1

            directory.mkdir(parents=True)
            config = directory / "device.json"
            shutil.copyfile(source, config)
            hdc_port = instance.hdc_port + 1 if instance.hdc_port < 65535 else instance.hdc_port
            clone = self.store.create_instance(

                f"{instance.name} Copy",
                config,
                version=instance.version,
                architecture=instance.architecture,
                resolution=instance.resolution,
                cpus=instance.cpus,
                memory_mib=instance.memory_mib,
                accelerator=instance.accelerator,
                disk_size=instance.disk_size,
                hdc_port=hdc_port,

            )
            self.store.add_activity("success", "Instance cloned", clone.name, clone.id)
            self._reload_data()
            self._toast(f"Created {clone.name}", "success")

        except OSError as error:

            self._toast(f"Unable to clone instance: {error}", "error")

    def _toast(self, message: str, level: str = "info", duration: float = 4.0,) -> None:

        self.toasts.append(

            (time.monotonic() + duration, level, one_line(message, 420))

        )
        self.toasts = self.toasts[-5:]

    def _render_toasts(self,) -> None:

        now = time.monotonic()
        self.toasts = [toast for toast in self.toasts if toast[0] > now]

        if not self.toasts:

            return

        viewport = imgui.get_main_viewport()
        maximum_width = max(180.0, min(440.0, viewport.work_size.x - 36.0))
        content_width = max(

            imgui.calc_text_size(message).x for _expiration, _level, message in self.toasts

        )
        toast_width = min(maximum_width, max(280.0, content_width + 54.0))
        imgui.set_next_window_pos(

            (

                viewport.work_pos.x + viewport.work_size.x - 18.0,
                viewport.work_pos.y + 58.0,

            ),
            imgui.Cond_.always,
            (1.0, 0.0),

        )
        imgui.set_next_window_size((toast_width, 0.0), imgui.Cond_.always)
        imgui.set_next_window_bg_alpha(0.96)
        flags = (

            imgui.WindowFlags_.no_decoration
            | imgui.WindowFlags_.always_auto_resize
            | imgui.WindowFlags_.no_saved_settings
            | imgui.WindowFlags_.no_focus_on_appearing
            | imgui.WindowFlags_.no_nav

        )
        visible, _ = imgui.begin("##notifications", None, flags)

        if visible:

            for _expiration, level, message in self.toasts:

                color = (

                    palette(self.dark)["success"]
                    if level == "success"
                    else palette(self.dark)["error"]
                    if level == "error"
                    else palette(self.dark)["info"]

                )
                imgui.text_colored(color, "*")
                imgui.same_line()
                imgui.text_wrapped(message)

        imgui.end()

    def _open_modal(self, name: str, payload: Any = None,) -> None:

        self.mcp_close_pending = False
        self.modal_name = name
        self.modal_payload = payload
        self.modal_pending = True
        self.modal_error = ""

        if name == "Logs":

            self._load_log()

        elif name == "HDC Shell":

            if (

                not self.shell_output.strip()
                or self.shell_output == "HarmonyOS HDC interactive shell\n"

            ):

                self.shell_output = (

                    "HarmonyOS HDC interactive shell\n"
                    f"Connected to 127.0.0.1:{self.status_snapshot.hdc_port}\n\n"

                )

    def _close_modal(self,) -> None:

        imgui.close_current_popup()
        self.modal_name = None
        self.modal_payload = None
        self.modal_error = ""

    def _render_modals(self,) -> None:

        if self.modal_name is None:

            return

        if self.modal_pending:

            imgui.open_popup(self.modal_name)
            self.modal_pending = False

        renderers: dict[str, Callable[[], None]] = {

            "Instance": self._render_instance_modal,
            "Download Image": self._render_download_modal,
            "Delete Instance": self._render_delete_modal,
            "Clear Activity": self._render_clear_activity_modal,
            "Logs": self._render_logs_modal,
            "HDC Shell": self._render_shell_modal,
            "Research Tool": self._render_research_modal,

        }
        renderer = renderers.get(self.modal_name)

        if renderer is not None:

            renderer()

    def _begin_modal(self, name: str, size: tuple[float, float],) -> bool:

        viewport = imgui.get_main_viewport()
        available_width = max(1.0, viewport.work_size.x - 32.0)
        available_height = max(1.0, viewport.work_size.y - 32.0)
        modal_size = (

            min(size[0], available_width),
            min(size[1], available_height),

        )
        imgui.set_next_window_size(modal_size, imgui.Cond_.appearing)
        visible, opened = imgui.begin_popup_modal(

            name,
            True,
            imgui.WindowFlags_.no_collapse,

        )

        if visible and self.mcp_close_pending and name == 'Research Tool':
            self.mcp_close_pending = False
            self._close_modal()
            imgui.end_popup()
            return False

        if opened is False:

            payload = self.modal_payload

            if (

                name == "Research Tool"
                and isinstance(payload, tuple)
                and bool(payload)
                and isinstance(payload[0], ResearchToolSpec)
                and payload[0].key == "recording"

            ):

                if self.input_recording.state in {"Starting", "Running", "Stopping"}:

                    self._stop_input_recording()

                if self.screen_recording.state in {"Starting", "Recording", "Stopping"}:

                    self._stop_screen_recording()

            self.modal_name = None
            self.modal_payload = None

        return visible

    def _open_instance_modal(self, instance: InstanceRecord | None,) -> None:

        settings = self.settings
        existing: DeviceImages | None = None

        if instance is not None:

            try:

                existing = load_device_images(Path(instance.config))

            except ValueError:

                existing = None

        self.instance_form = {

            "record": instance,
            "name": instance.name if instance else "",
            "version": instance.version if instance else "HarmonyOS NEXT",
            "architecture": instance.architecture if instance else "x86_64",
            "resolution": instance.resolution if instance else "456x976",
            "cpus": instance.cpus if instance else int(settings["default_cpus"]),
            "memory_mib": (

                instance.memory_mib
                if instance
                else int(settings["default_memory_mib"])

            ),
            "hdc_port": instance.hdc_port if instance else int(settings["default_hdc_port"]),
            "accelerator": (

                instance.accelerator
                if instance
                else str(settings["default_accelerator"])

            ),
            "image_id": (

                self.bootable_images[0].id
                if instance is None and self.bootable_images
                else "manual"

            ),

        }

        for name, _label in self.IMAGE_FIELDS:

            self.instance_form[name] = str(getattr(existing, name)) if existing else ""

        self.instance_tab = "Identity"
        self._open_modal("Instance")

    @staticmethod
    def _form_text(

        label: str,
        key: str,
        form: dict[str, Any],
        hint: str = "",

    ) -> None:

        imgui.text_colored(imgui.get_style_color_vec4(imgui.Col_.text_disabled), label.upper())
        imgui.set_next_item_width(-1.0)
        _, form[key] = imgui.input_text_with_hint(f"##{key}", hint, str(form[key]))

    def _render_instance_modal(self,) -> None:

        if not self._begin_modal("Instance", (780.0, 680.0)):

            return

        instance = self.instance_form.get("record")
        imgui.text("Edit Instance" if instance else "Create Instance")
        imgui.separator()

        if imgui.begin_tab_bar("instance-tabs"):

            visible, _ = imgui.begin_tab_item("Identity")

            if visible:

                self.instance_tab = "Identity"
                self._form_text(

                    "Instance name",
                    "name",
                    self.instance_form,
                    "HarmonyOS NEXT Device",

                )
                self._form_text(

                    "HarmonyOS version",
                    "version",
                    self.instance_form,
                    "HarmonyOS NEXT",

                )
                architectures = ("x86_64", "arm64")
                architecture = (

                    architectures.index(self.instance_form["architecture"])
                    if self.instance_form["architecture"] in architectures
                    else 0

                )
                _, architecture = imgui.combo("Architecture", architecture, architectures)
                self.instance_form["architecture"] = architectures[architecture]
                self._form_text(

                    "Resolution",
                    "resolution",
                    self.instance_form,
                    "456x976",

                )
                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Images")

            if visible:

                self.instance_tab = "Images"

                choices = [

                    f"{image.version} ({image.architecture})"
                    for image in self.bootable_images

                ]
                identifiers = [image.id for image in self.bootable_images]
                choices.append("Import files manually")
                identifiers.append("manual")
                selected_identifier = str(self.instance_form.get("image_id", "manual"))
                selected = (

                    identifiers.index(selected_identifier)
                    if selected_identifier in identifiers
                    else len(identifiers) - 1

                )
                imgui.set_next_item_width(-1.0)
                changed, selected = imgui.combo("System image", selected, choices)

                if changed:

                    self.instance_form["image_id"] = identifiers[selected]

                    if identifiers[selected] != "manual":

                        selected_image = next(

                            image
                            for image in self.installed_images
                            if image.id == identifiers[selected]

                        )
                        self.instance_form["version"] = selected_image.version
                        self.instance_form["architecture"] = selected_image.architecture

                selected_identifier = str(self.instance_form.get("image_id", "manual"))

                if selected_identifier != "manual":

                    image = next(

                        item
                        for item in self.installed_images
                        if item.id == selected_identifier

                    )
                    imgui.spacing()
                    self._key_value_table(

                        "selected-image",
                        (

                            ("Version", image.version),
                            ("API", str(image.api)),
                            ("Architecture", image.architecture),
                            ("Location", image.directory),

                        ),

                    )
                    imgui.text_colored(

                        palette(self.dark)["muted"],
                        "Private QCOW2 overlays will be created for this instance.",

                    )

                else:

                    for key, label in self.IMAGE_FIELDS:

                        imgui.push_id(key)
                        imgui.text_colored(palette(self.dark)["muted"], label.upper())
                        imgui.set_next_item_width(-88.0)
                        _, self.instance_form[key] = imgui.input_text_with_hint(

                            "##path",
                            "Select an image file",
                            str(self.instance_form[key]),

                        )
                        imgui.same_line()

                        if imgui.button("Browse", (78.0, 0.0)):

                            self.file_dialog = pfd.open_file(f"Select {label}")
                            self.file_dialog_target = key

                        imgui.pop_id()

                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Performance")

            if visible:

                self.instance_tab = "Performance"
                _, self.instance_form["cpus"] = imgui.input_int(

                    "Virtual CPUs",
                    int(self.instance_form["cpus"]),
                    1,
                    4,

                )
                _, self.instance_form["memory_mib"] = imgui.input_int(

                    "Memory (MiB)",
                    int(self.instance_form["memory_mib"]),
                    256,
                    1024,

                )
                _, self.instance_form["hdc_port"] = imgui.input_int(

                    "HDC host port",
                    int(self.instance_form["hdc_port"]),
                    1,
                    10,

                )
                accelerators = ("Auto", "KVM", "WHPX", "TCG")
                accelerator = (

                    accelerators.index(self.instance_form["accelerator"])
                    if self.instance_form["accelerator"] in accelerators
                    else 0

                )
                _, accelerator = imgui.combo("Accelerator", accelerator, accelerators)
                self.instance_form["accelerator"] = accelerators[accelerator]
                imgui.end_tab_item()

            imgui.end_tab_bar()

        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 78.0)

        )
        imgui.separator()

        if self.modal_error:

            imgui.text_colored(palette(self.dark)["error"], self.modal_error)

        if imgui.button("Cancel", (90.0, 32.0)):

            self._close_modal()

        imgui.same_line()

        if self._primary_button("Save Instance", (126.0, 32.0)):

            self._save_instance_form()

        imgui.end_popup()

    def _save_instance_form(self,) -> None:

        created_directory: Path | None = None

        try:

            name = str(self.instance_form["name"]).strip()

            if not name:

                raise ValueError("Instance name is required")

            cpus = int(self.instance_form["cpus"])
            memory = int(self.instance_form["memory_mib"])
            port = int(self.instance_form["hdc_port"])

            if not 1 <= cpus <= 64:

                raise ValueError("Virtual CPUs must be between 1 and 64")

            if memory < 512:

                raise ValueError("Memory must be at least 512 MiB")

            if not 1 <= port <= 65535:

                raise ValueError("HDC port must be between 1 and 65535")

            selected_image_id = str(self.instance_form.get("image_id", "manual"))
            selected_image = next(

                (

                    image
                    for image in self.installed_images
                    if image.id == selected_image_id

                ),
                None,

            )
            record: InstanceRecord | None = self.instance_form.get("record")

            if selected_image is not None and not selected_image.boot_supported:
                raise ValueError("This image is downloaded but has no supported runtime ramdisk")

            if selected_image is not None and record is None:

                self.instance_form["version"] = selected_image.version
                self.instance_form["architecture"] = selected_image.architecture

            manual = record is not None or selected_image is None
            missing = [

                label
                for key, label in self.IMAGE_FIELDS
                if manual and not str(self.instance_form[key]).strip()

            ]

            if missing:

                raise ValueError(f"Missing image paths: {', '.join(missing)}")

            image_values = {

                key: Path(str(self.instance_form[key])).expanduser()
                for key, _label in self.IMAGE_FIELDS

            }
            images = DeviceImages(**image_values) if manual else None

            if record is not None:

                write_device_config(Path(record.config), images, overwrite=True)
                record.name = name
                record.version = str(self.instance_form["version"]).strip() or "HarmonyOS NEXT"
                record.architecture = str(self.instance_form["architecture"])
                record.resolution = str(self.instance_form["resolution"]).strip() or "456x976"
                record.cpus = cpus
                record.memory_mib = memory
                record.hdc_port = port
                record.accelerator = str(self.instance_form["accelerator"])
                self.store.upsert_instance(record)

            else:

                slug = instance_identifier(name)
                directory = self.store.data_directory / "instances" / slug
                suffix = 2

                while directory.exists():

                    directory = (

                        self.store.data_directory
                        / "instances"
                        / f"{slug}-{suffix}"

                    )
                    suffix += 1

                created_directory = directory

                if selected_image is not None:

                    images = create_instance_disks(

                        selected_image,
                        directory,
                        self.backend.qemu_binary,

                    )

                if images is None:

                    raise ValueError("Select an installed image or import image files manually")

                config = directory / "device.json"
                write_device_config(config, images)
                record = self.store.create_instance(

                    name,
                    config,
                    version=str(self.instance_form["version"]).strip()
                    or "HarmonyOS NEXT",
                    architecture=str(self.instance_form["architecture"]),
                    resolution=str(self.instance_form["resolution"]).strip()
                    or "456x976",
                    cpus=cpus,
                    memory_mib=memory,
                    hdc_port=port,
                    accelerator=str(self.instance_form["accelerator"]),

                )

            self.store.add_activity("success", "Instance configured", record.name, record.id)
            self._reload_data()
            self._toast(f"Configured {record.name}", "success")
            self._close_modal()

        except (OSError, RuntimeError, ValueError) as error:

            if created_directory is not None and created_directory.exists():

                shutil.rmtree(created_directory, ignore_errors=True)

            self.modal_error = str(error)

    def _open_download_modal(self,) -> None:

        self._reload_data()
        self._open_modal("Download Image")

    def _render_download_modal(self,) -> None:

        if not self._begin_modal("Download Image", (700.0, 430.0)):

            return

        imgui.text("HarmonyOS NEXT system images")
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Choose a version to add to the local image library.",

        )
        imgui.separator()

        installed = self.present_image_ids

        if imgui.begin_table("download-catalog", 3, TABLE_FLAGS, (0.0, 280.0)):

            imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 1.2)
            imgui.table_setup_column("VERSION (API)", imgui.TableColumnFlags_.width_stretch, 2.2)
            imgui.table_setup_column("ACTIONS", imgui.TableColumnFlags_.width_fixed, 130.0)
            imgui.table_headers_row()

            for item in self.image_catalog:

                imgui.table_next_row(0, 40.0)
                imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.name)
                imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(f"{item.version} ({item.architecture})")
                imgui.table_next_column()

                if item.identifier in installed:

                    imgui.align_text_to_frame_padding()
                    self._status_text("Downloaded")

                elif item.available:

                    active = next((record for record in self.downloads if record.catalog_id == item.identifier
                                   and record.status in ACTIVE_DOWNLOAD_STATES), None)
                    if active is not None:
                        self._status_text(active.status)
                    elif self._primary_button(f"{fa.ICON_FA_DOWNLOAD}  Download##{item.identifier}"):

                        self._start_image_download(item.identifier)

                else:

                    imgui.begin_disabled()
                    imgui.button(f"Unavailable##{item.identifier}")
                    imgui.end_disabled()

            imgui.end_table()

        if self.modal_error or self.catalog_error:

            imgui.text_colored(palette(self.dark)["error"], self.modal_error or self.catalog_error)

        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 66.0)

        )
        imgui.separator()

        if imgui.button("Close", (90.0, 32.0)):

            self._close_modal()

        imgui.end_popup()

    def _start_image_download(self, identifier: str,) -> None:

        try:
            item = next((entry for entry in self.image_catalog if entry.identifier == identifier), None)
            if item is None:
                raise ValueError("Image is not present in downloads.json")
            self.backend.image_downloader.start(item, lambda _record: self.events.put(("download", None)))
            self._reload_data()
            self._toast(f"Downloading {item.version} ({item.architecture})", "info")
            if self.modal_name == "Download Image":
                self._close_modal()
        except (OSError, RuntimeError, ValueError) as error:
            self.modal_error = str(error)
            self._toast(str(error), "error")

    def _cancel_image_download(self, identifier: str,) -> None:

        try:
            self.backend.image_downloader.cancel(identifier, lambda _record: self.events.put(("download", None)))
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(str(error), "error")

    def _remove_image_download(self, identifier: str,) -> None:

        try:
            self.backend.image_downloader.remove(identifier)
            self.events.put(("download", None))
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(str(error), "error")

    def _poll_file_dialog(self,) -> None:

        if self.file_dialog is None or not self.file_dialog.ready():

            return

        result = self.file_dialog.result()
        target = self.file_dialog_target
        self.file_dialog = None
        self.file_dialog_target = None

        if target is None or not result:

            return

        value = result[0] if isinstance(result, list) else result

        if isinstance(target, tuple) and target[0] == "syscalls":

            self._export_syscall_trace(Path(value))

        elif isinstance(target, tuple) and target[0] == "harmony-logs":

            self._export_harmony_logs(Path(value))

        elif isinstance(target, tuple) and target[0] == "memory-maps":

            self._export_memory_maps(Path(value))

        elif isinstance(target, tuple) and target[0] == "memory-dump":

            self._dump_memory_region(Path(value))

        elif isinstance(target, tuple) and target[0] == "crash-index":

            self._export_crash_index(Path(value))

        elif isinstance(target, tuple) and target[0] == "crash-artifact":

            self._receive_crash_artifact(Path(value))

        elif isinstance(target, tuple) and target[0] == "kernel-events":

            self._export_kernel_events(Path(value))

        elif isinstance(target, tuple) and target[0] == "qemu-devices":

            self._export_qemu_devices(Path(value))

        elif isinstance(target, tuple) and target[0] == "system-properties":

            self._export_system_properties(Path(value))

        elif isinstance(target, tuple) and target[0] == "arkui-export":

            self._export_arkui(Path(value))

        elif isinstance(target, tuple) and target[0] == "arkui-capture":

            self._capture_arkui(Path(value))

        elif isinstance(target, tuple) and target[0] == "input-recording":

            self._export_input_recording(Path(value))

        elif isinstance(target, tuple) and target[0] == "screen-capture":

            self._capture_screen(Path(value))

        elif isinstance(target, tuple) and target[0] == "screen-recording":

            self._export_screen_recording(Path(value))

        elif isinstance(target, tuple) and target[0] == "provision-wallpaper":

            self.provisioning_form[target[1]] = str(value)

        elif isinstance(target, tuple) and target[0] == "filesystem-file":

            self._download_filesystem_entry(Path(value))

        elif isinstance(target, tuple) and target[0] == "filesystem-index":

            self._export_filesystem(Path(value))

        elif isinstance(target, tuple) and target[0] == "process-index":

            self._export_processes(Path(value))

        elif isinstance(target, tuple) and target[0] == "application-install":

            self._install_application(Path(value))

        elif isinstance(target, tuple) and target[0] == "application-index":

            self._export_applications(Path(value))

        elif isinstance(target, tuple) and target[0] == "network-sockets":

            self._export_network_sockets(Path(value))

        elif isinstance(target, tuple) and target[0] == "network-packets":

            self._export_network_packets(Path(value))

        elif isinstance(target, tuple) and target[0] == "network-pcap":

            self._save_network_capture(Path(value))

        elif isinstance(target, tuple) and target[0] == "http-proxy-csv":

            self._export_http_proxy_csv(Path(value))

        elif isinstance(target, tuple) and target[0] == "http-proxy-har":

            self._export_http_proxy_har(Path(value))

        elif isinstance(target, tuple) and target[0] == "http-proxy-ca":

            self._save_http_proxy_certificate(Path(value))

        elif isinstance(target, tuple) and target[0] == "workspace-import":

            self._import_workspace_artifact(Path(value))

        elif isinstance(target, tuple) and target[0] == "workspace-manifest":

            self._export_workspace_manifest(Path(value))

        else:

            self.instance_form[target] = str(value)

    def _render_delete_modal(self,) -> None:

        if not self._begin_modal("Delete Instance", (470.0, 220.0)):

            return

        instance: InstanceRecord = self.modal_payload
        imgui.text("Delete instance")
        imgui.separator()
        imgui.text_wrapped(

            f"Delete '{instance.name}' and its private QCOW2 disks? The installed HarmonyOS image will be preserved."

        )
        runtime = self.backend.runtime_snapshot()
        self.status_snapshot = runtime
        active = (

            runtime.running
            and Path(runtime.config).resolve() == Path(instance.config).resolve()

        )

        if active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Stop this instance before deleting it.",

            )

        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 64.0)

        )

        if imgui.button("Cancel", (90.0, 32.0)):

            self._close_modal()

        imgui.same_line()
        imgui.begin_disabled(active)

        if self._primary_button("Delete", (90.0, 32.0)):

            try:

                config = Path(instance.config).expanduser().resolve()
                instance_directory = config.parent
                managed_directory = (self.store.data_directory / "instances").resolve()

                if instance_directory.is_relative_to(managed_directory):

                    shutil.rmtree(instance_directory)

                self.store.delete_instance(instance.id)
                self.store.add_activity("info", "Instance deleted", instance.name, instance.id)
                self._reload_data()
                self.detail_instance_id = ""
                self._toast("Instance and private disks deleted", "success")
                self._close_modal()

            except OSError as error:

                self.modal_error = f"Unable to delete instance: {error}"

        imgui.end_disabled()

        if self.modal_error:

            imgui.text_colored(palette(self.dark)["error"], self.modal_error)

        imgui.end_popup()

    def _load_log(self,) -> None:

        paths = (

            self.backend.paths.qemu_console_log,
            self.backend.paths.serial_log,
            self.backend.paths.bootstrap_log,

        )
        path = paths[self.log_source]

        try:

            self.log_text = path.read_text(

                encoding="utf-8",
                errors="replace",

            )[-200_000:]

        except OSError as error:

            self.log_text = f"Log is not available: {error}"

    def _render_logs_modal(self,) -> None:

        if not self._begin_modal("Logs", (980.0, 680.0)):

            return

        sources = ("QEMU", "Serial", "Bootstrap")
        changed, self.log_source = imgui.combo("Source", self.log_source, sources)

        if changed:

            self._load_log()

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh"):

            self._load_log()

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_COPY}  Copy"):

            imgui.set_clipboard_text(self.log_text)
            self._toast("Log copied", "success")

        imgui.input_text_multiline(

            "##log-output",
            self.log_text,
            (-1.0, -48.0),
            imgui.InputTextFlags_.read_only,

        )

        if imgui.button("Close", (90.0, 32.0)):

            self._close_modal()

        imgui.end_popup()

    def _render_shell_modal(self,) -> None:

        if not self._begin_modal("HDC Shell", (960.0, 700.0)):

            return

        connected = self.tool_status["hdc"]
        color = (

            palette(self.dark)["success"]
            if connected in {"Connected", "Ready"}
            else palette(self.dark)["warning"]
            if connected in {"Starting", "Waiting"}
            else palette(self.dark)["error"]

        )
        imgui.text_colored(color, f"*  {connected.upper()}")
        imgui.same_line()
        imgui.text_colored(

            palette(self.dark)["muted"],
            f"TARGET  127.0.0.1:{self.status_snapshot.hdc_port}",

        )
        imgui.same_line(self._right_x(220.0))
        imgui.text(f"CWD  {self.shell_cwd}")
        output_height = max(260.0, imgui.get_content_region_avail().y - 112.0)
        imgui.push_style_color(imgui.Col_.child_bg, (0.025, 0.03, 0.035, 1.0))
        imgui.push_style_color(imgui.Col_.text, (0.92, 0.94, 0.96, 1.0))
        imgui.begin_child(

            "##shell-output",
            (-1.0, output_height),
            imgui.ChildFlags_.borders,
            imgui.WindowFlags_.horizontal_scrollbar,

        )
        imgui.text_unformatted(self.shell_output[-self.MAX_SHELL_OUTPUT:])

        if self.shell_scroll_pending:

            imgui.set_scroll_here_y(1.0)
            self.shell_scroll_pending = False

        imgui.end_child()
        imgui.pop_style_color(2)
        imgui.text_colored(

            palette(self.dark)["success"],
            f"root@harmony:{self.shell_cwd} #",

        )
        imgui.same_line()
        imgui.set_next_item_width(-78.0)
        imgui.begin_disabled(self.shell_busy)
        submitted, self.shell_command = imgui.input_text_with_hint(

            "##shell-command",
            "Enter an HDC shell command",
            self.shell_command,
            imgui.InputTextFlags_.enter_returns_true,

        )
        imgui.same_line()
        run = self._primary_button("Run", (68.0, 0.0))
        imgui.end_disabled()

        if run or submitted:

            self._run_shell()

        if imgui.button("Clear"):

            self.shell_output = ""

        imgui.same_line()

        if imgui.button("Copy Output"):

            imgui.set_clipboard_text(self.shell_output)
            self._toast("Shell output copied", "success")

        imgui.same_line()

        if imgui.button("Close"):

            self._close_modal()

        if self.shell_busy:

            imgui.same_line()
            imgui.text_colored(palette(self.dark)["muted"], "Running command...")

        imgui.end_popup()

    def _run_shell(self,) -> None:

        command = self.shell_command.strip()

        if not command or self.shell_busy:

            return

        self.shell_command = ""

        if command in {"clear", "reset"}:

            self.shell_output = ""

            return

        if command in {"exit", "logout"}:

            self._close_modal()

            return

        self.shell_output += f"root@harmony:{self.shell_cwd}# {command}\n"
        self.shell_output = self.shell_output[-self.MAX_SHELL_OUTPUT:]
        self.shell_scroll_pending = True
        self.shell_busy = True
        wrapped = (

            f"cd {shlex.quote(self.shell_cwd)} || exit $?\n"
            f"{command}\n"
            "__harmony_gui_status=$?\n"
            f"printf '\\n{self.CWD_MARKER}%s\\n' \"$PWD\"\n"
            "exit $__harmony_gui_status"

        )
        self.backend.shell(

            wrapped,
            lambda success, output: self.events.put(("shell", (success, output))),

        )

    def _complete_shell(self, success: bool, output: str,) -> None:

        self.shell_busy = False
        cleaned = self.ANSI_ESCAPE.sub("", output)
        cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
        cleaned = self.CONTROL_CHARACTERS.sub("", cleaned)
        visible: list[str] = []

        for line in cleaned.splitlines():

            if line.startswith(self.CWD_MARKER):

                path = line[len(self.CWD_MARKER):].strip()

                if path:

                    self.shell_cwd = path

            else:

                visible.append(line)

        rendered = "\n".join(visible).strip("\n")

        if rendered:

            self.shell_output += f"{rendered}\n\n"

        elif not success:

            self.shell_output += "Command failed\n\n"

        self.shell_output = self.shell_output[-self.MAX_SHELL_OUTPUT:]
        self.shell_scroll_pending = True

    def _open_research_tool(self, key: str, instance: InstanceRecord,) -> None:

        self.research_filter = ""
        self.research_option = 0

        if key == "syscalls":

            self.syscall_trace = self.backend.syscall_trace_snapshot()
            self.syscall_rendered_count = self.syscall_trace.received

        elif key == "processes":

            self.process_snapshot = None
            self.processes_filtered = ()
            self.process_selected = None
            self.process_details = None
            self.process_error = ""

            if self._is_active(instance):

                self._load_processes()

        elif key == "applications":

            self.application_snapshot = None
            self.applications_filtered = ()
            self.application_selected = None
            self.application_details = None
            self.application_error = ""
            self.application_operation = ""
            self.application_confirmation = ""

            if self._is_active(instance):

                self._load_applications()

        elif key == "logs":

            self.harmony_logs = self.backend.harmony_log_snapshot()
            self.harmony_logs_filtered = self.harmony_logs.events
            self.harmony_logs_rendered_count = len(self.harmony_logs.events)
            self.harmony_log_level = 0
            self.harmony_log_error = ""

        elif key == "network":

            self.network_snapshot = None
            self.network_sockets_filtered = ()
            self.network_selected = None
            self.network_busy = False
            self.network_error = ""
            self.network_view = 0
            self.network_packets = self.backend.network_packets()
            self.network_packets_filtered = self.network_packets.packets
            self.network_packet_selected = None
            self.network_packet_busy = False
            self.network_packet_error = ""
            self.network_capturing = False
            self.network_packet_protocol = 0
            self.network_packet_rendered_count = len(self.network_packets.packets)

            if self._is_active(instance):

                self._load_network_sockets()

        elif key == "http-proxy":

            self.http_proxy = self.backend.http_proxy_snapshot()
            self.http_proxy_filtered = self.http_proxy.flows
            self.http_proxy_selected = None
            self.http_proxy_error = self.http_proxy.error
            self.http_proxy_protocol = 0
            self.http_proxy_detail_tab = 0
            self.http_proxy_port = str(self.http_proxy.listen_port)

        elif key == "filesystem":

            self.filesystem_snapshot = None
            self.filesystem_entries = ()
            self.filesystem_selected = None
            self.filesystem_path = "/"
            self.filesystem_error = ""

            if self._is_active(instance):

                self._load_filesystem("/")

        elif key == "memory":

            self.memory_processes = ()
            self.memory_process_index = 0
            self.memory_snapshot = None
            self.memory_filtered_regions = ()
            self.memory_selected_region = None
            self.memory_error = ""
            self._load_memory_processes()

        elif key == "crashes":

            self.crash_snapshot = None
            self.crash_filtered = ()
            self.crash_selected = None
            self.crash_report = None
            self.crash_error = ""
            self._scan_crashes()

        elif key == "kernel-events":

            self.kernel_events = self.backend.kernel_event_snapshot()
            self.kernel_events_rendered_count = len(self.kernel_events.events)

        elif key == "qemu-devices":

            self.qemu_device_snapshot = None
            self.qemu_devices_filtered = ()
            self.qemu_device_selected = None
            self.qemu_devices_error = ""

            if self._is_active(instance):

                self._refresh_qemu_devices()

        elif key == "properties":

            self.property_snapshot = None
            self.properties_filtered = ()
            self.properties_error = ""

            if self._is_active(instance):

                self._load_system_properties()

        elif key == "arkui":

            self.arkui_snapshot = None
            self.arkui_filtered = ()
            self.arkui_selected = None
            self.arkui_error = ""
            self.arkui_bundle = ""
            self.arkui_input_text = ""
            self.arkui_edit_key = ""
            self.arkui_next_refresh = 0.0

            if self._is_active(instance):

                self._load_arkui()

        elif key == "recording":

            self.input_recording = self.backend.input_recording_snapshot()
            self.input_events_filtered = self.input_recording.events
            self.input_event_selected = None
            self.input_error = ""
            self.screen_recording = self.backend.screen_recording_snapshot()
            self.screen_recording_error = ""

        elif key == "snapshots":

            self.snapshots = ()
            self.snapshots_filtered = ()
            self.snapshot_selected = None
            self.snapshot_error = ""
            self.snapshot_confirmation = ""

            if self._is_active(instance):

                self._run_snapshot_operation("refresh", instance)

        elif key == "provisioning":

            self._load_provisioning_profiles()

        elif key == "workspace":

            self._load_research_workspace(instance.id)

        self._open_modal(

            "Research Tool",
            (RESEARCH_TOOL_BY_KEY[key], instance),

        )

    def _render_research_modal(self,) -> None:

        spec, instance = self.modal_payload
        assert isinstance(spec, ResearchToolSpec)
        assert isinstance(instance, InstanceRecord)

        if spec.key == "syscalls":

            self._render_syscall_trace_modal(spec, instance)

            return

        if spec.key == "processes":

            self._render_process_explorer_modal(spec, instance)

            return

        if spec.key == "applications":

            self._render_application_manager_modal(spec, instance)

            return

        if spec.key == "logs":

            self._render_harmony_logs_modal(spec, instance)

            return

        if spec.key == "network":

            self._render_network_monitor_modal(spec, instance)

            return

        if spec.key == "http-proxy":

            self._render_http_proxy_modal(spec, instance)

            return

        if spec.key == "filesystem":

            self._render_filesystem_modal(spec, instance)

            return

        if spec.key == "memory":

            self._render_memory_inspector_modal(spec, instance)

            return

        if spec.key == "crashes":

            self._render_crash_analyzer_modal(spec, instance)

            return

        if spec.key == "kernel-events":

            self._render_kernel_event_modal(spec, instance)

            return

        if spec.key == "qemu-devices":

            self._render_qemu_device_modal(spec, instance)

            return

        if spec.key == "properties":

            self._render_system_property_modal(spec, instance)

            return

        if spec.key == "arkui":

            self._render_arkui_inspector_modal(spec, instance)

            return

        if spec.key == "recording":

            self._render_input_recording_modal(spec, instance)

            return

        if spec.key == "snapshots":

            self._render_snapshots_modal(spec, instance)

            return

        if spec.key == "provisioning":

            self._render_provisioning_modal(spec, instance)

            return

        if spec.key == "workspace":

            self._render_research_workspace_modal(spec, instance)

            return

        if not self._begin_modal("Research Tool", (1060.0, 700.0)):

            return

        active = self._is_active(instance)
        imgui.text(spec.title)
        imgui.text_colored(palette(self.dark)["muted"], spec.description)
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
        summary_height = 120.0 if summary_columns == 2 else 70.0
        imgui.begin_child(

            "research-summary",
            (0.0, summary_height),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("ARCHITECTURE", instance.architecture),
            ("RUNTIME", "Running" if active else "Stopped"),
            ("DATA SOURCE", "Mock provider"),

        )
        if imgui.begin_table("research-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        control_width = imgui.get_content_region_avail().x
        compact_controls = control_width < 820.0
        filter_width = (

            max(180.0, control_width * 0.56)
            if compact_controls
            else max(260.0, control_width * 0.52)

        )
        option_width = (

            max(150.0, control_width - filter_width - 12.0)
            if compact_controls
            else 220.0

        )
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.filter_label.upper())
        imgui.set_next_item_width(filter_width)
        _, self.research_filter = imgui.input_text_with_hint(

            "##research-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.option_label.upper())
        imgui.set_next_item_width(option_width)
        _, self.research_option = imgui.combo(

            "##research-option",
            self.research_option,
            spec.options,

        )
        imgui.end_group()

        if compact_controls:

            imgui.set_cursor_pos_x(self._right_x(126.0))

        else:

            imgui.same_line()

        imgui.begin_disabled()
        self._primary_button(spec.action, (126.0, 0.0))
        imgui.end_disabled()
        table_height = max(140.0, imgui.get_content_region_avail().y - 88.0)

        if imgui.begin_table(

            "research-results",
            len(spec.columns),
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            for column in spec.columns:

                imgui.table_setup_column(

                    column,
                    imgui.TableColumnFlags_.width_stretch,

                )

            imgui.table_headers_row()
            imgui.end_table()

        imgui.text(spec.empty_title)
        imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "MOCK BACKEND  |  NOT CONNECTED",

        )
        imgui.same_line(self._right_x(170.0))
        imgui.begin_disabled()
        imgui.button("Export", (78.0, 30.0))
        imgui.end_disabled()
        imgui.same_line()

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _render_process_explorer_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1160.0, 760.0)):

            return

        active = self._is_active(instance)
        snapshot = self.process_snapshot

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect guest processes and load thread or descriptor details through the active HDC endpoint.",

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
        summary_height = 120.0 if summary_columns == 2 else 72.0
        imgui.begin_child(

            "process-summary",
            (0.0, summary_height),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROCESSES", f"{len(snapshot.processes):,}" if snapshot is not None else "-"),
            ("THREADS", f"{snapshot.total_threads:,}" if snapshot is not None else "-"),
            ("RESIDENT MEMORY", format_bytes(snapshot.total_rss) if snapshot is not None else "-"),

        )

        if imgui.begin_table("process-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(one_line(value, 48))

            imgui.end_table()

        imgui.end_child()

        filter_width = max(180.0, imgui.get_content_region_avail().x - 306.0)
        imgui.set_next_item_width(filter_width)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##process-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.same_line()
        imgui.set_next_item_width(180.0)
        option_changed, self.research_option = imgui.combo(

            "##process-state",
            self.research_option,
            spec.options,

        )
        imgui.same_line()
        imgui.begin_disabled(self.process_busy or not active)

        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (108.0, 0.0)):

            self._load_processes()

        imgui.end_disabled()

        if changed or option_changed:

            self._filter_processes(spec)

        table_height = max(200.0, imgui.get_content_region_avail().y - 246.0)

        if imgui.begin_table(

            "process-results",
            len(spec.columns),
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            widths = (0.55, 0.9, 1.8, 0.7, 0.9, 0.7, 1.0)

            for column, column_width in zip(spec.columns, widths):

                imgui.table_setup_column(

                    column,
                    imgui.TableColumnFlags_.width_stretch,
                    column_width,

                )

            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.processes_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    process = self.processes_filtered[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    selected = (

                        self.process_selected is not None
                        and self.process_selected.pid == process.pid

                    )
                    clicked, _ = imgui.selectable(

                        f"{process.pid}##process-{process.pid}",
                        selected,
                        imgui.SelectableFlags_.span_all_columns,
                        ImVec2(0.0, 24.0),

                    )

                    if clicked:

                        self.process_selected = process
                        self.process_details = None
                        self._load_process_details(process)

                    imgui.table_next_column()
                    imgui.text(process.user)
                    imgui.table_next_column()
                    imgui.text(process.name)

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(process.command)

                    imgui.table_next_column()
                    imgui.text(f"{process.cpu_percent:.1f}%")
                    imgui.table_next_column()
                    imgui.text(format_bytes(process.rss_bytes))
                    imgui.table_next_column()
                    imgui.text(str(process.threads))
                    imgui.table_next_column()
                    imgui.text(process.state_name)

            imgui.end_table()

        if self.process_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(self.process_error, 160),

            )

        elif self.process_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Reading processes from the guest...",

            )

        elif snapshot is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.processes_filtered):,} of {len(snapshot.processes):,} processes from {snapshot.users:,} users",

            )

        elif not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before inspecting processes.",

            )

        else:

            imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)

        self._render_process_details()

        selected = self.process_selected
        imgui.begin_disabled(

            selected is None
            or self.process_details_busy
            or not active

        )

        if imgui.button(f"{fa.ICON_FA_SEARCH}  Inspect", (94.0, 30.0)) and selected is not None:

            self._load_process_details(selected)

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(snapshot is None or self.process_busy)

        if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:

            destination = Path.home() / "Downloads" / "harmony-processes.csv"
            self.file_dialog = pfd.save_file(

                "Export process listing",
                str(destination),

            )
            self.file_dialog_target = ("process-index", "export")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _render_process_details(self,) -> None:

        imgui.begin_child(

            "process-details",
            (0.0, 154.0),
            imgui.ChildFlags_.borders,

        )
        details = self.process_details
        selected = self.process_selected

        if self.process_details_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Loading process details...",

            )

        elif details is None:

            message = "Select a process to inspect its threads and file descriptors."

            if selected is not None:

                message = f"No details loaded for {selected.name} ({selected.pid})."

            imgui.text_colored(palette(self.dark)["muted"], message)

        elif imgui.begin_tab_bar("process-detail-tabs"):

            visible, _ = imgui.begin_tab_item("Summary")

            if visible:

                imgui.text(

                    f"{details.name}  |  PID {details.pid}  |  "
                    f"{len(details.threads):,} threads  |  "
                    f"{len(details.descriptors):,} descriptors  |  "
                    f"{details.map_count:,} mappings"

                )
                imgui.separator()
                imgui.text_colored(palette(self.dark)["muted"], "COMMAND")
                imgui.text_wrapped(details.command or "Unavailable")
                imgui.text_colored(

                    palette(self.dark)["muted"],
                    f"Executable: {details.executable or 'Unavailable'}",

                )
                imgui.text_colored(

                    palette(self.dark)["muted"],
                    f"Working directory: {details.cwd or 'Unavailable'}",

                )
                imgui.text_colored(

                    palette(self.dark)["muted"],
                    f"Security context: {details.context or 'Unavailable'}",

                )
                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item(f"Threads ({len(details.threads):,})")

            if visible:

                if imgui.begin_table(

                    "process-threads",
                    4,
                    TABLE_FLAGS,
                    (0.0, 106.0),

                ):

                    for column in ("TID", "NAME", "STATE", "CPU TIME"):

                        imgui.table_setup_column(

                            column,
                            imgui.TableColumnFlags_.width_stretch,

                        )

                    imgui.table_headers_row()

                    for thread in details.threads:

                        imgui.table_next_row()
                        imgui.table_next_column()
                        imgui.text(str(thread.tid))
                        imgui.table_next_column()
                        imgui.text(thread.name)
                        imgui.table_next_column()
                        imgui.text(thread.state_name)
                        imgui.table_next_column()
                        imgui.text(f"{thread.cpu_seconds:.3f} s")

                    imgui.end_table()

                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item(

                f"Descriptors ({len(details.descriptors):,})"

            )

            if visible:

                if imgui.begin_table(

                    "process-descriptors",
                    2,
                    TABLE_FLAGS,
                    (0.0, 106.0),

                ):

                    imgui.table_setup_column(

                        "FD",
                        imgui.TableColumnFlags_.width_fixed,
                        70.0,

                    )
                    imgui.table_setup_column(

                        "TARGET",
                        imgui.TableColumnFlags_.width_stretch,

                    )
                    imgui.table_headers_row()

                    for descriptor in details.descriptors:

                        imgui.table_next_row()
                        imgui.table_next_column()
                        imgui.text(str(descriptor.number))
                        imgui.table_next_column()
                        imgui.text(one_line(descriptor.target, 160))

                        if imgui.is_item_hovered():

                            imgui.set_tooltip(descriptor.target)

                    imgui.end_table()

                imgui.end_tab_item()

            imgui.end_tab_bar()

        imgui.end_child()

    def _load_processes(self,) -> None:

        if self.process_busy:

            return

        self.process_busy = True
        self.process_error = ""

        def worker() -> None:

            try:

                self.events.put(("processes", (True, self.backend.load_processes())))

            except Exception as error:

                self.events.put(("processes", (False, str(error))))

        threading.Thread(

            target=worker,
            name="process-list",
            daemon=True,

        ).start()

    def _complete_processes(self, success: bool, payload: Any,) -> None:

        self.process_busy = False

        if not success:

            self.process_error = str(payload)

            return

        snapshot: ProcessSnapshot = payload
        selected_pid = self.process_selected.pid if self.process_selected is not None else None
        self.process_snapshot = snapshot
        self.process_selected = next(

            (process for process in snapshot.processes if process.pid == selected_pid),
            None,

        )

        if self.process_selected is None:

            self.process_details = None

        self._filter_processes(RESEARCH_TOOL_BY_KEY["processes"])

    def _filter_processes(self, spec: ResearchToolSpec,) -> None:

        if self.process_snapshot is None:

            self.processes_filtered = ()
            self.process_selected = None
            self.process_details = None

            return

        state_filter = spec.options[self.research_option]
        self.processes_filtered = tuple(

            process
            for process in self.process_snapshot.processes
            if process.matches(self.research_filter, state_filter)

        )

        if self.process_selected not in self.processes_filtered:

            self.process_selected = None
            self.process_details = None

    def _load_process_details(self, process: ProcessEntry,) -> None:

        if self.process_details_busy:

            return

        self.process_details_busy = True
        self.process_error = ""

        def worker() -> None:

            try:

                details = self.backend.load_process_details(process)
                self.events.put(("process-details", (True, process.pid, details)))

            except Exception as error:

                self.events.put(("process-details", (False, process.pid, str(error))))

        threading.Thread(

            target=worker,
            name="process-details",
            daemon=True,

        ).start()

    def _complete_process_details(self, success: bool, pid: int, payload: Any,) -> None:

        self.process_details_busy = False
        selected = self.process_selected

        if selected is None:

            return

        if selected.pid != pid:

            self._load_process_details(selected)

            return

        if not success:

            self.process_details = None
            self.process_error = str(payload)

            return

        details: ProcessDetails = payload
        self.process_details = details

    def _export_processes(self, destination: Path,) -> None:

        if self.process_snapshot is None:

            return

        try:

            result = self.backend.export_processes(

                destination,
                self.process_snapshot,

            )
            self._toast(f"Process listing exported to {result}", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(

                f"Unable to export process listing: {error}",
                "error",

            )

    def _render_application_manager_modal(self, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
        display = imgui.get_io().display_size
        modal_size = (min(1180.0, max(760.0, display.x - 32.0)), min(760.0, max(620.0, display.y - 48.0)))
        if not self._begin_modal("Research Tool", modal_size):
            return
        active = self._is_active(instance)
        snapshot = self.application_snapshot
        selected = self.application_selected
        details = self.application_details

        imgui.text(spec.title)
        imgui.text_colored(palette(self.dark)["muted"], "Inspect installed bundles, abilities and permissions through the HarmonyOS Bundle Manager.")
        imgui.begin_child("application-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
        values = (
            ("INSTANCE", instance.name),
            ("APPLICATIONS", f"{len(snapshot.applications):,}" if snapshot is not None else "-"),
            ("RUNNING", f"{snapshot.running:,}" if snapshot is not None else "-"),
            ("USED SPACE", format_bytes(sum(item.size for item in snapshot.applications)) if snapshot is not None else "-"),
        )
        width = max(170.0, imgui.get_content_region_avail().x / 4.0)
        for index, (label, value) in enumerate(values):
            imgui.begin_group(); imgui.text_colored(palette(self.dark)["muted"], label); imgui.text(value); imgui.end_group()
            if index < 3:
                imgui.same_line((index + 1) * width)
        imgui.end_child()

        imgui.set_next_item_width(max(280.0, imgui.get_content_region_avail().x - 474.0))
        changed, self.research_filter = imgui.input_text_with_hint("##application-filter", spec.filter_hint, self.research_filter)
        imgui.same_line()
        imgui.set_next_item_width(170.0)
        option_changed, self.research_option = imgui.combo("##application-view", self.research_option, spec.options)
        imgui.same_line()
        imgui.begin_disabled(self.application_busy or not active)
        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (102.0, 0.0)):
            self._load_applications()
        imgui.same_line()
        if self._primary_button(f"{fa.ICON_FA_PLUS}  Install", (94.0, 0.0)):
            self.file_dialog = pfd.open_file("Install HarmonyOS package")
            self.file_dialog_target = ("application-install", "package")
        imgui.end_disabled()
        if changed or option_changed:
            self._filter_applications(spec)

        table_height = max(210.0, imgui.get_content_region_avail().y - 308.0)
        if imgui.begin_table("application-results", len(spec.columns), TABLE_FLAGS, (0.0, table_height)):
            widths = (2.4, 1.0, 0.8, 0.8, 0.8, 0.8)
            for column, column_width in zip(spec.columns, widths):
                imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.applications_filtered))
            while clipper.step():
                for index in range(clipper.display_start, clipper.display_end):
                    application = self.applications_filtered[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    is_selected = selected is not None and selected.bundle == application.bundle
                    clicked, _ = imgui.selectable(
                        f"{application.bundle}##application-{application.bundle}",
                        is_selected,
                        imgui.SelectableFlags_.span_all_columns,
                        ImVec2(0.0, 24.0),
                    )
                    if clicked:
                        self.application_selected = application
                        self.application_details = None
                        self.application_confirmation = ""
                        self._load_application_details(application)
                    imgui.table_next_column(); imgui.text(application.version)
                    imgui.table_next_column(); imgui.text(str(application.uid) if application.uid else "-")
                    imgui.table_next_column(); imgui.text(application.kind)
                    imgui.table_next_column(); imgui.text(application.state)
                    imgui.table_next_column(); imgui.text(format_bytes(application.size))
            imgui.end_table()

        if self.application_error:
            imgui.text_colored(palette(self.dark)["error"], one_line(self.application_error, 170))
        elif self.application_busy:
            imgui.text_colored(palette(self.dark)["muted"], self.application_operation or "Reading installed applications...")
        elif snapshot is not None:
            imgui.text_colored(palette(self.dark)["muted"], f"Showing {len(self.applications_filtered):,} of {len(snapshot.applications):,} installed bundles")
        elif not active:
            imgui.text_colored(palette(self.dark)["error"], "Start this instance before managing applications.")
        else:
            imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)

        self._render_application_details()

        selected = self.application_selected
        details = self.application_details
        operation_disabled = selected is None or self.application_busy or self.application_details_busy or not active
        current = details.application if details is not None else selected
        running = current is not None and current.state == "Running"
        keep_alive = details.keep_alive if details is not None else False
        imgui.begin_disabled(operation_disabled or details is None or details.launch_ability is None or running)
        if self._primary_button(f"{fa.ICON_FA_PLAY}  Start", (84.0, 30.0)) and details is not None:
            self._run_application_operation("Starting application", lambda: self.backend.start_application(details))
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(operation_disabled or not running or keep_alive)
        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 30.0)) and selected is not None:
            self._run_application_operation("Stopping application", lambda: self.backend.stop_application(selected))
        imgui.end_disabled()
        if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) and keep_alive:
            imgui.set_tooltip("HarmonyOS marks this application as keep alive")
        imgui.same_line()
        enabled = details.application.enabled if details is not None else selected.enabled if selected is not None else True
        imgui.begin_disabled(operation_disabled or details is None or (enabled and keep_alive))
        toggle_label = "Disable" if enabled else "Enable"
        if imgui.button(toggle_label, (78.0, 30.0)) and selected is not None:
            if enabled:
                self.application_confirmation = "disable"
            else:
                self._run_application_operation("Enabling application", lambda: self.backend.set_application_enabled(selected, True))
        imgui.end_disabled()
        imgui.same_line()
        removable = details.application.removable if details is not None else False
        imgui.begin_disabled(operation_disabled or not removable)
        if imgui.button(f"{fa.ICON_FA_TRASH}  Uninstall", (104.0, 30.0)):
            self.application_confirmation = "uninstall"
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(snapshot is None or self.application_busy)
        if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:
            destination = Path.home() / "Downloads" / "harmony-applications.csv"
            self.file_dialog = pfd.save_file("Export application listing", str(destination))
            self.file_dialog_target = ("application-index", "export")
        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))
        if imgui.button("Close", (78.0, 30.0)):
            self._close_modal()
        imgui.end_popup()

    def _render_application_details(self) -> None:
        imgui.begin_child("application-details", (0.0, 196.0), imgui.ChildFlags_.borders)
        selected = self.application_selected
        details = self.application_details
        if self.application_confirmation and selected is not None:
            if self.application_confirmation == "uninstall":
                imgui.text_colored(palette(self.dark)["error"], f"Uninstall {selected.bundle} from this guest?")
                imgui.text_wrapped("The package will be removed from HarmonyOS. Application data is deleted unless Keep data is selected.")
                _, self.application_keep_data = imgui.checkbox("Keep application data", self.application_keep_data)
                if self._primary_button("Confirm Uninstall", (138.0, 30.0)):
                    keep_data = self.application_keep_data
                    self.application_confirmation = ""
                    self._run_application_operation(
                        "Uninstalling application",
                        lambda: self.backend.uninstall_application(selected, keep_data),
                    )
            else:
                imgui.text_colored(palette(self.dark)["error"], f"Disable {selected.bundle}?")
                imgui.text_wrapped("HarmonyOS may prevent this application and its abilities from running until it is enabled again.")
                if self._primary_button("Confirm Disable", (128.0, 30.0)):
                    self.application_confirmation = ""
                    self._run_application_operation(
                        "Disabling application",
                        lambda: self.backend.set_application_enabled(selected, False),
                    )
            imgui.same_line()
            if imgui.button("Cancel", (78.0, 30.0)):
                self.application_confirmation = ""
            imgui.end_child()
            return
        if self.application_details_busy:
            imgui.text_colored(palette(self.dark)["muted"], "Loading bundle metadata...")
        elif details is None:
            message = "Select an application to inspect its manifest, abilities and requested permissions."
            if selected is not None:
                message = f"No metadata loaded for {selected.bundle}."
            imgui.text_colored(palette(self.dark)["muted"], message)
        elif imgui.begin_tab_bar("application-detail-tabs"):
            visible, _ = imgui.begin_tab_item("Summary")
            if visible:
                application = details.application
                self._key_value_table("application-summary-table", (
                    ("Bundle", application.bundle),
                    ("Version", f"{application.version} ({application.version_code})"),
                    ("UID", application.uid),
                    ("Type", f"{application.kind}  |  {'Enabled' if application.enabled else 'Disabled'}  |  {'Removable' if application.removable else 'Protected'}  |  {'Keep alive' if details.keep_alive else 'On demand'}"),
                    ("Vendor", application.vendor),
                    ("Code path", application.code_path),
                    ("Data path", details.data_directory or details.database_directory or "Unavailable"),
                ))
                imgui.end_tab_item()
            visible, _ = imgui.begin_tab_item(f"Abilities ({len(details.abilities):,})")
            if visible:
                if imgui.begin_table("application-abilities", 5, TABLE_FLAGS, (0.0, 132.0)):
                    for column in ("ABILITY", "MODULE", "TYPE", "VISIBLE", "LAUNCHER"):
                        imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch)
                    imgui.table_headers_row()
                    for ability in details.abilities:
                        imgui.table_next_row()
                        imgui.table_next_column(); imgui.text(ability.name)
                        imgui.table_next_column(); imgui.text(ability.module)
                        imgui.table_next_column(); imgui.text(ability.kind)
                        imgui.table_next_column(); imgui.text("Yes" if ability.visible else "No")
                        imgui.table_next_column(); imgui.text("Yes" if ability.launcher else "No")
                    imgui.end_table()
                imgui.end_tab_item()
            visible, _ = imgui.begin_tab_item(f"Modules ({len(details.modules):,})")
            if visible:
                if imgui.begin_table("application-modules", 4, TABLE_FLAGS, (0.0, 132.0)):
                    for column in ("MODULE", "MAIN ABILITY", "TYPE", "HAP PATH"):
                        imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch)
                    imgui.table_headers_row()
                    for module in details.modules:
                        imgui.table_next_row()
                        imgui.table_next_column(); imgui.text(module.name)
                        imgui.table_next_column(); imgui.text(module.main_ability or "-")
                        imgui.table_next_column(); imgui.text(str(module.module_type))
                        imgui.table_next_column(); imgui.text(one_line(module.hap_path, 72))
                    imgui.end_table()
                imgui.end_tab_item()
            visible, _ = imgui.begin_tab_item(f"Permissions ({len(details.permissions):,})")
            if visible:
                for permission in details.permissions:
                    imgui.bullet_text(permission)
                if not details.permissions:
                    imgui.text_colored(palette(self.dark)["muted"], "No requested permissions were reported.")
                imgui.end_tab_item()
            imgui.end_tab_bar()
        imgui.end_child()

    def _load_applications(self) -> None:
        if self.application_busy:
            return
        self.application_busy = True
        self.application_error = ""
        self.application_operation = "Reading installed applications..."

        def worker() -> None:
            try:
                self.events.put(("applications", (True, self.backend.load_applications())))
            except Exception as error:
                self.events.put(("applications", (False, str(error))))

        threading.Thread(target=worker, name="application-list", daemon=True).start()

    def _complete_applications(self, success: bool, payload: Any) -> None:
        self.application_busy = False
        self.application_operation = ""
        if not success:
            self.application_error = str(payload)
            return
        selected_bundle = self.application_selected.bundle if self.application_selected is not None else ""
        self.application_snapshot = payload
        self.application_selected = next((item for item in payload.applications if item.bundle == selected_bundle), None)
        if self.application_selected is None:
            self.application_details = None
        self._filter_applications(RESEARCH_TOOL_BY_KEY["applications"])
        if self.application_selected is not None:
            self._load_application_details(self.application_selected)

    def _filter_applications(self, spec: ResearchToolSpec) -> None:
        if self.application_snapshot is None:
            self.applications_filtered = ()
            return
        view = spec.options[self.research_option]
        self.applications_filtered = tuple(
            application
            for application in self.application_snapshot.applications
            if application.matches(self.research_filter, view)
        )
        if self.application_selected not in self.applications_filtered:
            self.application_selected = None
            self.application_details = None

    def _load_application_details(self, application: ApplicationEntry) -> None:
        if self.application_details_busy:
            return
        self.application_details_busy = True
        self.application_error = ""

        def worker() -> None:
            try:
                details = self.backend.load_application_details(application)
                self.events.put(("application-details", (True, application.bundle, details)))
            except Exception as error:
                self.events.put(("application-details", (False, application.bundle, str(error))))

        threading.Thread(target=worker, name="application-details", daemon=True).start()

    def _complete_application_details(self, success: bool, bundle: str, payload: Any) -> None:
        self.application_details_busy = False
        if self.application_selected is None or self.application_selected.bundle != bundle:
            return
        if not success:
            self.application_details = None
            self.application_error = str(payload)
            return
        self.application_details = payload
        self.application_selected = payload.application
        snapshot = self.application_snapshot
        if snapshot is not None:
            applications = tuple(payload.application if item.bundle == bundle else item for item in snapshot.applications)
            self.application_snapshot = ApplicationSnapshot(
                applications,
                sum(item.state == "Running" for item in applications),
                sum(item.kind == "System" for item in applications),
                sum(item.enabled for item in applications),
            )
            self._filter_applications(RESEARCH_TOOL_BY_KEY["applications"])

    def _run_application_operation(self, label: str, operation: Callable[[], None]) -> None:
        if self.application_busy:
            return
        self.application_busy = True
        self.application_error = ""
        self.application_operation = f"{label}..."

        def worker() -> None:
            try:
                operation()
                self.events.put(("application-operation", (True, label, "")))
            except Exception as error:
                self.events.put(("application-operation", (False, label, str(error))))

        threading.Thread(target=worker, name="application-operation", daemon=True).start()

    def _complete_application_operation(self, success: bool, label: str, message: str) -> None:
        self.application_busy = False
        self.application_operation = ""
        if not success:
            self.application_error = message
            self._toast(f"{label} failed: {message}", "error", 7.0)
            return
        self._toast(f"{label} completed", "success")
        self._load_applications()

    def _install_application(self, package: Path) -> None:
        self._run_application_operation("Installing application", lambda: self.backend.install_application(package))

    def _export_applications(self, destination: Path) -> None:
        if self.application_snapshot is None:
            return
        try:
            result = self.backend.export_applications(destination, self.application_snapshot)
            self._toast(f"Application listing exported to {result}", "success")
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Unable to export application listing: {error}", "error")


    def _render_network_monitor_modal(self, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
        display = imgui.get_io().display_size
        size = (min(1180.0, max(760.0, display.x - 32.0)), min(760.0, max(620.0, display.y - 48.0)))
        if not self._begin_modal("Research Tool", size):
            return
        active = self._is_active(instance)
        snapshot = self.network_snapshot

        imgui.text(spec.title)
        imgui.text_colored(palette(self.dark)["muted"], "Inspect guest sockets or capture packets directly from the QEMU network backend.")
        if imgui.begin_tab_bar("network-monitor-tabs"):
            visible, _ = imgui.begin_tab_item("Sockets")
            if visible:
                self.network_view = 0
                imgui.end_tab_item()
            visible, _ = imgui.begin_tab_item("Packets")
            if visible:
                self.network_view = 1
                imgui.end_tab_item()
            imgui.end_tab_bar()
        if self.network_view == 1:
            self._render_network_packets(instance)
            imgui.end_popup()
            return
        imgui.begin_child("network-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
        values = (
            ("INSTANCE", instance.name),
            ("SOCKETS", f"{len(snapshot.sockets):,}" if snapshot is not None else "-"),
            ("TCP / UDP / UNIX", f"{snapshot.tcp:,} / {snapshot.udp:,} / {snapshot.unix:,}" if snapshot is not None else "-"),
            ("PROCESS OWNERS", f"{snapshot.owned:,}" if snapshot is not None else "-"),
        )
        width = max(170.0, imgui.get_content_region_avail().x / 4.0)
        for index, (label, value) in enumerate(values):
            imgui.begin_group(); imgui.text_colored(palette(self.dark)["muted"], label); imgui.text(value); imgui.end_group()
            if index < 3:
                imgui.same_line((index + 1) * width)
        imgui.end_child()

        imgui.set_next_item_width(max(280.0, imgui.get_content_region_avail().x - 326.0))
        changed, self.research_filter = imgui.input_text_with_hint("##network-filter", spec.filter_hint, self.research_filter)
        imgui.same_line()
        imgui.set_next_item_width(150.0)
        option_changed, self.research_option = imgui.combo("##network-protocol", self.research_option, spec.options)
        imgui.same_line()
        imgui.begin_disabled(self.network_busy or not active)
        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (108.0, 0.0)):
            self._load_network_sockets()
        imgui.end_disabled()
        if changed or option_changed:
            self._filter_network_sockets(spec)

        table_height = max(250.0, imgui.get_content_region_avail().y - 170.0)
        if imgui.begin_table("network-sockets", len(spec.columns), TABLE_FLAGS, (0.0, table_height)):
            widths = (0.65, 1.65, 1.65, 1.2, 0.9, 0.75)
            for column, column_width in zip(spec.columns, widths):
                imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.network_sockets_filtered))
            while clipper.step():
                for index in range(clipper.display_start, clipper.display_end):
                    socket = self.network_sockets_filtered[index]
                    imgui.push_id(f"network-{index}-{socket.inode}")
                    imgui.table_next_row()
                    imgui.table_next_column()
                    selected = self.network_selected == socket
                    clicked, _ = imgui.selectable(socket.protocol, selected, imgui.SelectableFlags_.span_all_columns, ImVec2(0.0, 24.0))
                    if clicked:
                        self.network_selected = socket
                    imgui.table_next_column(); imgui.text(one_line(socket.local, 80))
                    if imgui.is_item_hovered(): imgui.set_tooltip(socket.local)
                    imgui.table_next_column(); imgui.text(one_line(socket.remote, 80))
                    if imgui.is_item_hovered(): imgui.set_tooltip(socket.remote)
                    imgui.table_next_column(); imgui.text(f"{socket.process or 'Unknown'} ({socket.pid or '-'})")
                    imgui.table_next_column(); imgui.text(socket.state)
                    imgui.table_next_column(); imgui.text(format_bytes(socket.queued_bytes))
                    imgui.pop_id()
            imgui.end_table()

        selected = self.network_selected
        imgui.begin_child("network-details", (0.0, 64.0), imgui.ChildFlags_.borders)
        if selected is None:
            imgui.text_colored(palette(self.dark)["muted"], "Select a socket to inspect its owner, inode and queue counters.")
        else:
            imgui.text(f"{selected.protocol}  |  {selected.process or 'Unknown process'}  |  PID {selected.pid or '-'}  |  UID {selected.uid}  |  Inode {selected.inode}")
            imgui.text_colored(palette(self.dark)["muted"], f"TX queue: {format_bytes(selected.tx_queue)}  |  RX queue: {format_bytes(selected.rx_queue)}")
        imgui.end_child()

        if self.network_error:
            imgui.text_colored(palette(self.dark)["error"], one_line(self.network_error, 170))
        elif self.network_busy:
            imgui.text_colored(palette(self.dark)["muted"], "Reading guest socket tables and process descriptors...")
        elif snapshot is not None:
            imgui.text_colored(palette(self.dark)["muted"], f"Showing {len(self.network_sockets_filtered):,} of {len(snapshot.sockets):,} sockets  |  Captured {timestamp(snapshot.captured_at)}")
        elif not active:
            imgui.text_colored(palette(self.dark)["error"], "Start this instance before inspecting network sockets.")
        else:
            imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)

        imgui.begin_disabled(snapshot is None or self.network_busy)
        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):
            destination = Path.home() / "Downloads" / "harmony-network-sockets.csv"
            self.file_dialog = pfd.save_file("Export network sockets", str(destination))
            self.file_dialog_target = ("network-sockets", "export")
        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))
        if imgui.button("Close", (78.0, 30.0)):
            self._close_modal()
        imgui.end_popup()

    def _load_network_sockets(self) -> None:
        if self.network_busy:
            return
        self.network_busy = True
        self.network_error = ""

        def worker() -> None:
            try:
                self.events.put(("network-sockets", (True, self.backend.load_network_sockets())))
            except Exception as error:
                self.events.put(("network-sockets", (False, str(error))))

        threading.Thread(target=worker, name="network-sockets", daemon=True).start()

    def _complete_network_sockets(self, success: bool, payload: Any) -> None:
        self.network_busy = False
        if not success:
            self.network_error = str(payload)
            return
        selected_inode = self.network_selected.inode if self.network_selected is not None else None
        self.network_snapshot = payload
        self.network_selected = next((socket for socket in payload.sockets if socket.inode == selected_inode), None)
        self._filter_network_sockets(RESEARCH_TOOL_BY_KEY["network"])

    def _filter_network_sockets(self, spec: ResearchToolSpec) -> None:
        if self.network_snapshot is None:
            self.network_sockets_filtered = ()
            self.network_selected = None
            return
        protocol = spec.options[self.research_option]
        self.network_sockets_filtered = tuple(
            socket for socket in self.network_snapshot.sockets if socket.matches(self.research_filter, protocol)
        )
        if self.network_selected not in self.network_sockets_filtered:
            self.network_selected = None

    def _export_network_sockets(self, destination: Path) -> None:
        if self.network_snapshot is None:
            return
        try:
            filtered = NetworkSnapshot(
                self.network_sockets_filtered,
                sum(socket.protocol == "TCP" for socket in self.network_sockets_filtered),
                sum(socket.protocol == "UDP" for socket in self.network_sockets_filtered),
                sum(socket.protocol == "UNIX" for socket in self.network_sockets_filtered),
                sum(socket.pid > 0 for socket in self.network_sockets_filtered),
                self.network_snapshot.captured_at,
            )
            result = self.backend.export_network_sockets(destination, filtered)
            self._toast(f"Network socket listing exported to {result}", "success")
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Unable to export network sockets: {error}", "error")

    def _render_network_packets(self, instance: InstanceRecord) -> None:
        active = self._is_active(instance)
        snapshot = self.network_packets
        protocols = ("All protocols", "TLS", "QUIC", "TCP", "UDP", "ICMP", "ICMPv6", "ARP")

        imgui.begin_child("network-packet-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
        values = (
            ("INSTANCE", instance.name),
            ("CAPTURE", "Running" if self.network_capturing else "Stopped"),
            ("PACKETS", f"{snapshot.total:,}"),
            ("DISPLAYED / DROPPED", f"{len(snapshot.packets):,} / {snapshot.dropped:,}"),
        )
        width = max(170.0, imgui.get_content_region_avail().x / 4.0)
        for index, (label, value) in enumerate(values):
            imgui.begin_group(); imgui.text_colored(palette(self.dark)["muted"], label); imgui.text(value); imgui.end_group()
            if index < 3:
                imgui.same_line((index + 1) * width)
        imgui.end_child()

        imgui.set_next_item_width(max(250.0, imgui.get_content_region_avail().x - 568.0))
        changed, self.research_filter = imgui.input_text_with_hint("##packet-filter", "Filter protocol, address, port or packet details", self.research_filter)
        imgui.same_line()
        imgui.set_next_item_width(126.0)
        protocol_changed, self.network_packet_protocol = imgui.combo("##packet-protocol", self.network_packet_protocol, protocols)
        imgui.same_line()
        imgui.begin_disabled(not active or self.network_capturing)
        if self._primary_button(f"{fa.ICON_FA_CIRCLE}  Capture", (100.0, 0.0)):
            self._start_network_capture()
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(not self.network_capturing)
        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 0.0)):
            self._stop_network_capture()
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(self.network_packet_busy or not snapshot.capture_path)
        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (98.0, 0.0)):
            self._load_network_packets()
        imgui.end_disabled()
        if changed or protocol_changed:
            self._filter_network_packets(protocols)

        table_height = max(220.0, imgui.get_content_region_avail().y - 245.0)
        if imgui.begin_table("network-packets", 7, TABLE_FLAGS, (0.0, table_height)):
            widths = (0.45, 0.85, 0.65, 1.45, 1.45, 0.55, 1.8)
            for column, column_width in zip(("NO.", "TIME", "PROTOCOL", "SOURCE", "DESTINATION", "LENGTH", "INFO"), widths):
                imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.network_packets_filtered))
            while clipper.step():
                for index in range(clipper.display_start, clipper.display_end):
                    packet = self.network_packets_filtered[index]
                    imgui.push_id(f"packet-{packet.number}")
                    imgui.table_next_row()
                    imgui.table_next_column()
                    clicked, _ = imgui.selectable(str(packet.number), self.network_packet_selected == packet, imgui.SelectableFlags_.span_all_columns, ImVec2(0.0, 24.0))
                    if clicked:
                        self.network_packet_selected = packet
                    imgui.table_next_column(); imgui.text(packet.timestamp)
                    imgui.table_next_column(); imgui.text(packet.protocol)
                    imgui.table_next_column(); imgui.text(one_line(packet.source, 70))
                    if imgui.is_item_hovered(): imgui.set_tooltip(packet.source)
                    imgui.table_next_column(); imgui.text(one_line(packet.destination, 70))
                    if imgui.is_item_hovered(): imgui.set_tooltip(packet.destination)
                    imgui.table_next_column(); imgui.text(str(packet.length))
                    imgui.table_next_column(); imgui.text(one_line(packet.info, 120))
                    if imgui.is_item_hovered(): imgui.set_tooltip(packet.info)
                    imgui.pop_id()
            if self.network_packet_auto_scroll and len(self.network_packets_filtered) > self.network_packet_rendered_count:
                imgui.set_scroll_here_y(1.0)
            self.network_packet_rendered_count = len(self.network_packets_filtered)
            imgui.end_table()

        imgui.begin_child("network-packet-details", (0.0, 132.0), imgui.ChildFlags_.borders)
        packet = self.network_packet_selected
        if packet is None:
            imgui.text_colored(palette(self.dark)["muted"], "Select a packet to inspect its decoded fields and payload.")
        else:
            imgui.text(f"Packet {packet.number}  |  {packet.protocol}  |  {packet.source} -> {packet.destination}  |  {packet.length} bytes")
            imgui.text_colored(palette(self.dark)["muted"], packet.info)
            imgui.separator()
            imgui.input_text_multiline("##packet-payload", self._packet_payload_text(packet.payload), (-1.0, 76.0), imgui.InputTextFlags_.read_only)
        imgui.end_child()

        if self.network_packet_error:
            imgui.text_colored(palette(self.dark)["error"], one_line(self.network_packet_error, 170))
        elif self.network_packet_busy:
            imgui.text_colored(palette(self.dark)["muted"], "Reading captured packets...")
        elif not active:
            imgui.text_colored(palette(self.dark)["error"], "Start this instance before capturing packets.")
        elif snapshot.capture_path:
            imgui.text_colored(palette(self.dark)["muted"], one_line(snapshot.capture_path, 150))

        _, self.network_packet_auto_scroll = imgui.checkbox("Follow new packets", self.network_packet_auto_scroll)
        imgui.same_line()
        imgui.begin_disabled(not snapshot.packets)
        if imgui.button("Export CSV", (92.0, 30.0)):
            self.file_dialog = pfd.save_file("Export packet index", str(Path.home() / "Downloads" / "harmony-packets.csv"))
            self.file_dialog_target = ("network-packets", "export")
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(not snapshot.capture_path or self.network_capturing)
        if imgui.button("Save PCAP", (92.0, 30.0)):
            self.file_dialog = pfd.save_file("Save packet capture", str(Path.home() / "Downloads" / "harmony-capture.pcap"))
            self.file_dialog_target = ("network-pcap", "save")
        imgui.end_disabled()
        if self.network_capturing and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
            imgui.set_tooltip("Stop the capture before saving the finalized PCAP file.")
        imgui.same_line(self._right_x(78.0))
        if imgui.button("Close", (78.0, 30.0)):
            self._close_modal()

    def _start_network_capture(self) -> None:
        if self.network_packet_busy:
            return
        self.network_packet_busy = True
        self.network_packet_error = ""
        def worker() -> None:
            try:
                path = self.backend.start_network_capture()
                self.events.put(("network-capture", (True, "started", str(path))))
            except Exception as error:
                self.events.put(("network-capture", (False, "started", str(error))))
        threading.Thread(target=worker, name="network-capture-start", daemon=True).start()

    def _stop_network_capture(self) -> None:
        if self.network_packet_busy:
            return
        self.network_packet_busy = True
        def worker() -> None:
            try:
                path = self.backend.stop_network_capture()
                self.events.put(("network-capture", (True, "stopped", str(path or ""))))
            except Exception as error:
                self.events.put(("network-capture", (False, "stopped", str(error))))
        threading.Thread(target=worker, name="network-capture-stop", daemon=True).start()

    def _complete_network_capture(self, success: bool, action: str, payload: str) -> None:
        self.network_packet_busy = False
        if not success:
            self.network_packet_error = payload
            return
        self.network_capturing = action == "started"
        if action == "started":
            self.network_packets = PacketSnapshot((), 0, 0, payload)
            self.network_packets_filtered = ()
            self.network_packet_selected = None
            self.network_packet_rendered_count = 0
        self.network_last_packet_refresh = 0.0
        self._load_network_packets()

    def _poll_network_capture(self) -> None:
        self.network_capturing = self.backend.network_capture_active
        if not self.network_capturing or self.network_packet_busy:
            return
        now = time.monotonic()
        if now - self.network_last_packet_refresh < 0.75:
            return
        self.network_last_packet_refresh = now
        self._load_network_packets()

    def _load_network_packets(self) -> None:
        if self.network_packet_busy:
            return
        self.network_packet_busy = True
        def worker() -> None:
            try:
                self.events.put(("network-packets", (True, self.backend.network_packets())))
            except Exception as error:
                self.events.put(("network-packets", (False, str(error))))
        threading.Thread(target=worker, name="network-packet-read", daemon=True).start()

    def _complete_network_packets(self, success: bool, payload: Any) -> None:
        self.network_packet_busy = False
        if not success:
            self.network_packet_error = str(payload)
            return
        selected_number = self.network_packet_selected.number if self.network_packet_selected is not None else None
        self.network_packets = payload
        self.network_packet_selected = next((packet for packet in payload.packets if packet.number == selected_number), None)
        self._filter_network_packets(("All protocols", "TLS", "QUIC", "TCP", "UDP", "ICMP", "ICMPv6", "ARP"))

    def _filter_network_packets(self, protocols: tuple[str, ...]) -> None:
        protocol = protocols[self.network_packet_protocol]
        self.network_packets_filtered = tuple(packet for packet in self.network_packets.packets if packet.matches(self.research_filter, protocol))
        if self.network_packet_selected not in self.network_packets_filtered:
            self.network_packet_selected = None

    def _export_network_packets(self, destination: Path) -> None:
        snapshot = PacketSnapshot(self.network_packets_filtered, len(self.network_packets_filtered), 0, self.network_packets.capture_path)
        try:
            result = self.backend.export_network_packets(destination, snapshot)
            self._toast(f"Packet index exported to {result}", "success")
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Unable to export packet index: {error}", "error")

    def _save_network_capture(self, destination: Path) -> None:
        try:
            source = Path(self.network_packets.capture_path)
            result = self.backend.save_network_capture(source, destination)
            self._toast(f"Packet capture saved to {result}", "success")
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Unable to save packet capture: {error}", "error")

    @staticmethod
    def _packet_payload_text(payload: bytes) -> str:
        if not payload:
            return "No application payload in this packet."
        lines: list[str] = []
        for offset in range(0, len(payload), 16):
            block = payload[offset:offset + 16]
            hexadecimal = " ".join(f"{byte:02x}" for byte in block)
            readable = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in block)
            lines.append(f"{offset:04x}  {hexadecimal:<47}  {readable}")
        return "\n".join(lines)

    def _render_http_proxy_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        display = imgui.get_io().display_size
        size = (

            min(1220.0, max(820.0, display.x - 32.0)),
            min(800.0, max(660.0, display.y - 48.0)),

        )

        if not self._begin_modal("Research Tool", size):

            return

        active = self._is_active(instance)
        snapshot = self.http_proxy

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect HTTP/1.1 and HTTP/2 requests, responses, headers and bodies through an explicit interception proxy.",

        )
        imgui.begin_child(

            "http-proxy-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROXY", "Running" if snapshot.running and snapshot.guest_routed else "Stopped"),
            ("GUEST ENDPOINT", snapshot.guest_endpoint),
            ("FLOWS", f"{snapshot.total:,}"),
            (

                "TRANSFERRED",
                f"{format_bytes(snapshot.bytes_sent)} / {format_bytes(snapshot.bytes_received)}",

            ),

        )
        width = max(150.0, imgui.get_content_region_avail().x / len(values))

        for index, (label, value) in enumerate(values):

            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)
            imgui.text(value)
            imgui.end_group()

            if index < len(values) - 1:

                imgui.same_line((index + 1) * width)

        imgui.end_child()

        imgui.set_next_item_width(

            max(240.0, imgui.get_content_region_avail().x - 510.0)

        )
        changed, self.research_filter = imgui.input_text_with_hint(

            "##http-proxy-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.same_line()
        imgui.set_next_item_width(130.0)
        protocol_changed, self.http_proxy_protocol = imgui.combo(

            "##http-proxy-protocol",
            self.http_proxy_protocol,
            spec.options,

        )
        imgui.same_line()
        imgui.set_next_item_width(82.0)
        _, self.http_proxy_port = imgui.input_text(

            "##http-proxy-port",
            self.http_proxy_port,
            imgui.InputTextFlags_.chars_decimal,

        )

        if imgui.is_item_hovered():

            imgui.set_tooltip("Listen port")

        imgui.same_line()
        imgui.begin_disabled(self.http_proxy_busy or snapshot.running)

        if imgui.button(f"{fa.ICON_FA_PLAY}  Start", (88.0, 0.0)):

            self._operate_http_proxy("start")

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(self.http_proxy_busy or not snapshot.running)

        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

            self._operate_http_proxy("stop")

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(self.http_proxy_busy or not snapshot.flows)

        if imgui.button(f"{fa.ICON_FA_TRASH}##clear-http-proxy", (34.0, 0.0)):

            self._operate_http_proxy("clear")

        imgui.end_disabled()

        if imgui.is_item_hovered():

            imgui.set_tooltip("Clear captured flows")

        if changed or protocol_changed:

            self._filter_http_proxy(spec)

        table_height = max(210.0, imgui.get_content_region_avail().y - 294.0)

        if imgui.begin_table(

            "http-proxy-flows",
            len(spec.columns),
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            widths = (0.9, 0.65, 1.35, 2.35, 0.65, 1.1, 0.75, 0.75)

            for column, column_width in zip(spec.columns, widths):

                imgui.table_setup_column(

                    column,
                    imgui.TableColumnFlags_.width_stretch,
                    column_width,

                )

            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.http_proxy_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    flow = self.http_proxy_filtered[index]
                    imgui.push_id(f"http-flow-{flow.id}")
                    imgui.table_next_row()
                    imgui.table_next_column()
                    selected = self.http_proxy_selected == flow
                    label = datetime.fromtimestamp(flow.started).astimezone().strftime(

                        "%H:%M:%S.%f"

                    )[:-3]
                    clicked, _ = imgui.selectable(

                        label,
                        selected,
                        imgui.SelectableFlags_.span_all_columns,
                        ImVec2(0.0, 24.0),

                    )

                    if clicked:

                        self.http_proxy_selected = flow

                    imgui.table_next_column()
                    imgui.text(flow.method)
                    imgui.table_next_column()
                    imgui.text(one_line(flow.host, 70))

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(flow.host)

                    imgui.table_next_column()
                    imgui.text(one_line(flow.path, 100))

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(flow.path)

                    imgui.table_next_column()
                    imgui.text(str(flow.status) if flow.status else "Error")
                    imgui.table_next_column()
                    imgui.text(one_line(flow.content_type or "-", 50))
                    imgui.table_next_column()
                    imgui.text(format_bytes(flow.response_size))
                    imgui.table_next_column()
                    imgui.text(f"{flow.duration_ms:.0f} ms")
                    imgui.pop_id()

            imgui.end_table()

        self._render_http_proxy_details()

        if self.http_proxy_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(self.http_proxy_error, 180),

            )

        elif self.http_proxy_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Updating the HTTP proxy...",

            )

        elif not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before routing HarmonyOS traffic through the proxy.",

            )

        elif snapshot.running and snapshot.guest_routed:

            message = self.http_proxy_ca_status or (

                f"HTTP traffic is routed through {snapshot.guest_endpoint}. "
                "Install the generated CA before inspecting HTTPS."

            )
            imgui.text_colored(

                palette(self.dark)["muted"],
                one_line(message, 180),

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "The proxy is stopped. QUIC traffic must fall back to TCP before HTTP inspection is possible.",

            )

        imgui.begin_disabled(not snapshot.flows)

        if imgui.button("Export CSV", (96.0, 30.0)):

            self.file_dialog = pfd.save_file(

                "Export HTTP flows",
                str(Path.home() / "Downloads" / "harmony-http-flows.csv"),

            )
            self.file_dialog_target = ("http-proxy-csv", "export")

        imgui.same_line()

        if imgui.button("Export HAR", (96.0, 30.0)):

            self.file_dialog = pfd.save_file(

                "Export HTTP archive",
                str(Path.home() / "Downloads" / "harmony-http-flows.har"),

            )
            self.file_dialog_target = ("http-proxy-har", "export")

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(

            self.http_proxy_busy
            or not snapshot.running
            or not snapshot.certificate

        )

        if imgui.button(f"{fa.ICON_FA_CERTIFICATE}  Install CA", (112.0, 30.0)):

            self._install_http_proxy_ca()

        imgui.end_disabled()

        if imgui.is_item_hovered():

            imgui.set_tooltip(

                "Copy the CA to HarmonyOS Downloads and open Certificate Manager"

            )

        imgui.same_line()
        imgui.begin_disabled(not snapshot.certificate)

        if imgui.button(f"{fa.ICON_FA_CERTIFICATE}  Save CA", (102.0, 30.0)):

            self.file_dialog = pfd.save_file(

                "Save proxy CA",
                str(Path.home() / "Downloads" / "harmony-proxy-ca.pem"),

            )
            self.file_dialog_target = ("http-proxy-ca", "save")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _render_http_proxy_details(self,) -> None:

        imgui.begin_child(

            "http-proxy-details",
            (0.0, 174.0),
            imgui.ChildFlags_.borders,

        )
        flow = self.http_proxy_selected

        if flow is None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Select a flow to inspect its request and response.",

            )
            imgui.end_child()

            return

        if imgui.begin_tab_bar("http-proxy-detail-tabs"):

            visible, _ = imgui.begin_tab_item("Summary")

            if visible:

                self.http_proxy_detail_tab = 0
                imgui.text_wrapped(flow.url)
                imgui.separator()
                imgui.text(

                    f"{flow.method}  |  {flow.http_version}  |  "
                    f"Status {flow.status or '-'} {flow.reason}"

                )
                imgui.text_colored(

                    palette(self.dark)["muted"],
                    f"Client {flow.client or '-'}  |  Server {flow.server or '-'}  |  "
                    f"{flow.duration_ms:.2f} ms",

                )
                imgui.text_colored(

                    palette(self.dark)["muted"],
                    f"Request {format_bytes(flow.request_size)}  |  "
                    f"Response {format_bytes(flow.response_size)}",

                )

                if flow.error:

                    imgui.text_colored(palette(self.dark)["error"], flow.error)

                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Request")

            if visible:

                self.http_proxy_detail_tab = 1
                content = self._http_message_text(

                    flow.request_headers,
                    flow.request_body,
                    flow.request_truncated,

                )
                imgui.input_text_multiline(

                    "##http-request",
                    content,
                    (-1.0, 122.0),
                    imgui.InputTextFlags_.read_only,

                )
                imgui.end_tab_item()

            visible, _ = imgui.begin_tab_item("Response")

            if visible:

                self.http_proxy_detail_tab = 2
                content = self._http_message_text(

                    flow.response_headers,
                    flow.response_body,
                    flow.response_truncated,

                )
                imgui.input_text_multiline(

                    "##http-response",
                    content,
                    (-1.0, 122.0),
                    imgui.InputTextFlags_.read_only,

                )
                imgui.end_tab_item()

            imgui.end_tab_bar()

        imgui.end_child()

    @staticmethod
    def _http_message_text(

        headers: tuple[tuple[str, str], ...],
        body: bytes,
        truncated: bool,

    ) -> str:

        lines = [f"{key}: {value}" for key, value in headers]
        lines.append("")
        text = HttpProxyProvider.body_text(body)

        if len(text) > 128 * 1024:

            text = text[:128 * 1024]
            truncated = True

        lines.append(text)

        if truncated:

            lines.append("\n[Preview truncated]")

        return "\n".join(lines)

    def _operate_http_proxy(self, action: str,) -> None:

        if self.http_proxy_busy:

            return

        self.http_proxy_busy = True
        self.http_proxy_error = ""

        def worker() -> None:

            try:

                if action == "start":

                    snapshot = self.backend.start_http_proxy(int(self.http_proxy_port))

                elif action == "stop":

                    snapshot = self.backend.stop_http_proxy()

                else:

                    snapshot = self.backend.clear_http_proxy()

                self.events.put(("http-proxy", (True, action, snapshot)))

            except Exception as error:

                self.events.put(("http-proxy", (False, action, str(error))))

        threading.Thread(

            target=worker,
            name=f"http-proxy-{action}",
            daemon=True,

        ).start()

    def _complete_http_proxy(self, success: bool, action: str, payload: Any,) -> None:

        self.http_proxy_busy = False

        if not success:

            self.http_proxy_error = str(payload)

            return

        assert isinstance(payload, HttpProxySnapshot)
        self.http_proxy = payload
        self.http_proxy_error = payload.error

        if action in ("start", "stop"):

            self.http_proxy_ca_status = ""

        if action == "clear":

            self.http_proxy_selected = None

        self._filter_http_proxy(RESEARCH_TOOL_BY_KEY["http-proxy"])

    def _install_http_proxy_ca(self,) -> None:

        if self.http_proxy_busy:

            return

        self.http_proxy_busy = True
        self.http_proxy_error = ""

        def worker() -> None:

            try:

                path = self.backend.open_http_proxy_certificate_installer()
                self.events.put(("http-proxy-ca", (True, path)))

            except Exception as error:

                self.events.put(("http-proxy-ca", (False, str(error))))

        threading.Thread(

            target=worker,
            name="http-proxy-ca",
            daemon=True,

        ).start()

    def _complete_http_proxy_ca(self, success: bool, payload: str,) -> None:

        self.http_proxy_busy = False

        if not success:

            self.http_proxy_error = payload

            return

        self.http_proxy_ca_status = (

            "CA copied to Downloads/HarmonyProxyCA.pem. Confirm installation in "
            "Certificate Manager, then close and reopen the application being inspected."

        )
        self._toast("Proxy CA copied to HarmonyOS Downloads", "success")

    def _poll_http_proxy(self,) -> None:

        if (

            not self.http_proxy.running
            or self.http_proxy_busy
            or self.http_proxy_refreshing

        ):

            return

        if self.modal_name != "Research Tool" or not isinstance(self.modal_payload, tuple):

            return

        spec = self.modal_payload[0]

        if not isinstance(spec, ResearchToolSpec) or spec.key != "http-proxy":

            return

        now = time.monotonic()

        if now - self.http_proxy_last_refresh < 0.6:

            return

        self.http_proxy_last_refresh = now
        self.http_proxy_refreshing = True

        def worker() -> None:

            try:

                snapshot = self.backend.http_proxy_snapshot()
                self.events.put(("http-proxy-refresh", (True, snapshot)))

            except Exception as error:

                self.events.put(("http-proxy-refresh", (False, str(error))))

        threading.Thread(

            target=worker,
            name="http-proxy-refresh",
            daemon=True,

        ).start()

    def _complete_http_proxy_refresh(self, success: bool, payload: Any,) -> None:

        self.http_proxy_refreshing = False

        if not success:

            self.http_proxy_error = str(payload)

            return

        assert isinstance(payload, HttpProxySnapshot)
        selected_id = (

            self.http_proxy_selected.id
            if self.http_proxy_selected is not None
            else ""

        )
        self.http_proxy = payload
        self.http_proxy_error = payload.error
        self.http_proxy_selected = next(

            (flow for flow in payload.flows if flow.id == selected_id),
            None,

        )
        self._filter_http_proxy(RESEARCH_TOOL_BY_KEY["http-proxy"])

    def _filter_http_proxy(self, spec: ResearchToolSpec,) -> None:

        protocol = spec.options[self.http_proxy_protocol]
        self.http_proxy_filtered = tuple(

            flow
            for flow in self.http_proxy.flows
            if flow.matches(self.research_filter, protocol)

        )

        if self.http_proxy_selected not in self.http_proxy_filtered:

            self.http_proxy_selected = None

    def _export_http_proxy_csv(self, destination: Path,) -> None:

        try:

            result = self.backend.export_http_proxy_csv(

                destination,
                self.http_proxy_filtered,

            )
            self._toast(f"HTTP flow index exported to {result}", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(f"Unable to export HTTP flow index: {error}", "error")

    def _export_http_proxy_har(self, destination: Path,) -> None:

        try:

            result = self.backend.export_http_proxy_har(

                destination,
                self.http_proxy_filtered,

            )
            self._toast(f"HTTP archive exported to {result}", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(f"Unable to export HTTP archive: {error}", "error")

    def _save_http_proxy_certificate(self, destination: Path,) -> None:

        try:

            result = self.backend.save_http_proxy_certificate(destination)
            self._toast(f"Proxy CA saved to {result}", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(f"Unable to save proxy CA: {error}", "error")

    def _render_harmony_logs_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        display = imgui.get_io().display_size
        size = (

            min(1180.0, max(760.0, display.x - 32.0)),
            min(760.0, max(620.0, display.y - 48.0)),

        )

        if not self._begin_modal("Research Tool", size):

            return

        active = self._is_active(instance)
        snapshot = self.harmony_logs
        levels = ("All levels", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Stream application, service and kernel messages through the active HDC endpoint.",

        )
        imgui.begin_child("harmony-log-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
        values = (

            ("INSTANCE", instance.name),
            ("STATE", snapshot.state),
            ("RECEIVED", f"{snapshot.received:,}"),
            ("DROPPED", f"{snapshot.dropped:,}"),

        )
        width = max(170.0, imgui.get_content_region_avail().x / 4.0)

        for index, (label, value) in enumerate(values):

            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)
            imgui.text(value)
            imgui.end_group()

            if index < 3:

                imgui.same_line((index + 1) * width)

        imgui.end_child()

        available = imgui.get_content_region_avail().x
        imgui.set_next_item_width(max(220.0, available - 554.0))
        changed, self.research_filter = imgui.input_text_with_hint(

            "##harmony-log-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.same_line()
        imgui.set_next_item_width(142.0)
        source_changed, self.research_option = imgui.combo(

            "##harmony-log-source",
            self.research_option,
            spec.options,

        )
        imgui.same_line()
        imgui.set_next_item_width(126.0)
        level_changed, self.harmony_log_level = imgui.combo(

            "##harmony-log-level",
            self.harmony_log_level,
            levels,

        )
        imgui.same_line()

        if snapshot.state in {"Stopped", "Failed"}:

            imgui.begin_disabled(not active)

            if self._primary_button(f"{fa.ICON_FA_PLAY}  Start", (82.0, 0.0)):

                self._start_harmony_logs(spec.options[self.research_option])

            imgui.end_disabled()

        elif snapshot.state == "Paused":

            if self._primary_button(f"{fa.ICON_FA_PLAY}  Resume", (92.0, 0.0)):

                self.backend.resume_harmony_logs()
                self.harmony_logs_dirty = True

        else:

            if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (88.0, 0.0)):

                self.backend.pause_harmony_logs()
                self.harmony_logs_dirty = True

        imgui.same_line()
        imgui.begin_disabled(snapshot.state in {"Stopped", "Stopping"})

        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 0.0)):

            threading.Thread(

                target=self.backend.stop_harmony_logs,
                name="harmony-log-stop",
                daemon=True,

            ).start()

        imgui.end_disabled()

        if changed or source_changed or level_changed:

            self._filter_harmony_logs(spec, levels)

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before streaming HarmonyOS logs.",

            )

        elif snapshot.error or self.harmony_log_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(snapshot.error or self.harmony_log_error, 170),

            )

        else:

            sources = ", ".join(snapshot.sources) if snapshot.sources else "No active source"
            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.harmony_logs_filtered):,} events  |  {sources}",

            )

        table_height = max(260.0, imgui.get_content_region_avail().y - 80.0)

        if imgui.begin_table("harmony-log-events", 5, TABLE_FLAGS, (0.0, table_height)):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("TIME", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_setup_column("LEVEL", imgui.TableColumnFlags_.width_fixed, 72.0)
            imgui.table_setup_column("PID", imgui.TableColumnFlags_.width_fixed, 72.0)
            imgui.table_setup_column("TAG", imgui.TableColumnFlags_.width_stretch, 160.0)
            imgui.table_setup_column("MESSAGE", imgui.TableColumnFlags_.width_stretch, 520.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.harmony_logs_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    event = self.harmony_logs_filtered[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(event.timestamp)
                    imgui.table_next_column()
                    self._harmony_log_level_text(event.level)
                    imgui.table_next_column()
                    imgui.text(str(event.pid) if event.pid else "-")
                    imgui.table_next_column()
                    imgui.text(f"{event.source}/{event.tag}")

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(f"{event.domain}  |  TID {event.tid}")

                    imgui.table_next_column()
                    imgui.text(one_line(event.message, 240))

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(event.message)

            if self.harmony_logs_auto_scroll and len(self.harmony_logs_filtered) > self.harmony_logs_rendered_count:

                imgui.set_scroll_here_y(1.0)

            self.harmony_logs_rendered_count = len(self.harmony_logs_filtered)
            imgui.end_table()

        _, self.harmony_logs_auto_scroll = imgui.checkbox("Auto-scroll", self.harmony_logs_auto_scroll)
        imgui.same_line()

        if imgui.button("Clear", (72.0, 30.0)):

            self.backend.clear_harmony_logs()
            self.harmony_logs_dirty = True

        imgui.same_line()
        imgui.begin_disabled(not self.harmony_logs_filtered)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):

            destination = Path.home() / "Downloads" / "harmony-logs.csv"
            self.file_dialog = pfd.save_file("Export HarmonyOS logs", str(destination))
            self.file_dialog_target = ("harmony-logs", "export")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _start_harmony_logs(self, source: str,) -> None:

        self.harmony_log_error = ""

        try:

            self.backend.start_harmony_logs(

                source,
                lambda: setattr(self, "harmony_logs_dirty", True),

            )

        except Exception as error:

            self.harmony_log_error = str(error)

    def _refresh_harmony_logs(self,) -> None:

        if not self.harmony_logs_dirty or time.monotonic() - self.harmony_logs_refreshed_at < 0.05:

            return

        self.harmony_logs_dirty = False
        self.harmony_logs_refreshed_at = time.monotonic()
        self.harmony_logs = self.backend.harmony_log_snapshot()
        self._filter_harmony_logs(

            RESEARCH_TOOL_BY_KEY["logs"],
            ("All levels", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"),

        )

    def _filter_harmony_logs(self, spec: ResearchToolSpec, levels: tuple[str, ...],) -> None:

        source = spec.options[self.research_option]
        level = levels[self.harmony_log_level]
        self.harmony_logs_filtered = tuple(

            event
            for event in self.harmony_logs.events
            if event.matches(self.research_filter, source, level)

        )

    def _export_harmony_logs(self, destination: Path,) -> None:

        try:

            result = self.backend.export_harmony_logs(

                destination,
                list(self.harmony_logs_filtered),

            )
            self._toast(f"HarmonyOS logs exported to {result}", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(f"Unable to export HarmonyOS logs: {error}", "error")

    def _harmony_log_level_text(self, level: str,) -> None:

        colors = {

            "DEBUG": palette(self.dark)["muted"],
            "INFO": palette(self.dark)["info"],
            "WARN": palette(self.dark)["warning"],
            "ERROR": palette(self.dark)["error"],
            "FATAL": palette(self.dark)["error"],

        }
        imgui.text_colored(colors.get(level, palette(self.dark)["text"]), level)

    def _render_filesystem_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1120.0, 720.0)):

            return

        active = self._is_active(instance)
        snapshot = self.filesystem_snapshot

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Browse guest directories and receive selected files through the active HDC endpoint.",

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
        summary_height = 120.0 if summary_columns == 2 else 72.0
        imgui.begin_child(

            "filesystem-summary",
            (0.0, summary_height),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PATH", snapshot.path if snapshot is not None else self.filesystem_path),
            ("ENTRIES", str(len(snapshot.entries)) if snapshot is not None else "-"),
            ("HDC", f"127.0.0.1:{instance.hdc_port}" if active else "Stopped"),

        )

        if imgui.begin_table("filesystem-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(one_line(value, 52))

            imgui.end_table()

        imgui.end_child()

        imgui.text_colored(palette(self.dark)["muted"], "GUEST PATH")
        imgui.begin_disabled(self.filesystem_busy or not active)
        imgui.set_next_item_width(-1.0)
        submitted, self.filesystem_path = imgui.input_text(

            "##filesystem-path",
            self.filesystem_path,
            imgui.InputTextFlags_.enter_returns_true,

        )

        if imgui.button(f"{fa.ICON_FA_ARROW_LEFT}  Parent", (88.0, 30.0)):

            current = snapshot.path if snapshot is not None else self.filesystem_path
            self._load_filesystem(FileSystemProvider.parent(current))

        imgui.same_line()

        if self._primary_button("Open Path", (88.0, 30.0)) or submitted:

            self._load_filesystem(self.filesystem_path)

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (88.0, 30.0)):

            current = snapshot.path if snapshot is not None else self.filesystem_path
            self._load_filesystem(current)

        imgui.end_disabled()

        filter_width = max(180.0, imgui.get_content_region_avail().x - 228.0)
        imgui.set_next_item_width(filter_width)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##filesystem-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.same_line()
        imgui.set_next_item_width(210.0)
        option_changed, self.research_option = imgui.combo(

            "##filesystem-view",
            self.research_option,
            spec.options,

        )

        if changed or option_changed:

            self._filter_filesystem(spec)

        table_height = max(210.0, imgui.get_content_region_avail().y - 112.0)

        if imgui.begin_table(

            "filesystem-results",
            len(spec.columns),
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            widths = (2.4, 0.8, 0.9, 0.9, 0.8, 1.2)

            for column, column_width in zip(spec.columns, widths):

                imgui.table_setup_column(

                    column,
                    imgui.TableColumnFlags_.width_stretch,
                    column_width,

                )

            imgui.table_headers_row()

            for entry in self.filesystem_entries:

                imgui.table_next_row()
                imgui.table_next_column()
                selected = (

                    self.filesystem_selected is not None
                    and self.filesystem_selected.path == entry.path

                )

                if imgui.selectable(

                    f"{entry.name}##filesystem-{entry.path}",
                    selected,
                    imgui.SelectableFlags_.span_all_columns,
                    ImVec2(0.0, 26.0),

                )[0]:

                    self.filesystem_selected = entry

                imgui.table_next_column()
                imgui.text(entry.type_name)
                imgui.table_next_column()
                imgui.text(entry.permissions)
                imgui.table_next_column()
                imgui.text(entry.owner)
                imgui.table_next_column()
                imgui.text("-" if entry.directory else format_bytes(entry.size))
                imgui.table_next_column()
                imgui.text(entry.modified_at)

            imgui.end_table()

        selected = self.filesystem_selected

        if self.filesystem_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(self.filesystem_error, 150),

            )

        elif selected is not None:

            detail = selected.path

            if selected.link_target:

                detail += f" -> {selected.link_target}"

            imgui.text_colored(

                palette(self.dark)["muted"],
                one_line(detail, 150),

            )

        elif self.filesystem_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Reading guest directory...",

            )

        else:

            imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)

        imgui.begin_disabled(

            selected is None
            or selected.kind == "f"
            or self.filesystem_busy
            or not active

        )

        if imgui.button("Open Entry", (92.0, 30.0)) and selected is not None:

            self._load_filesystem(selected.path)

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(

            selected is None
            or selected.directory
            or self.filesystem_busy
            or not active

        )

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Receive", (94.0, 30.0)) and selected is not None:

            destination = Path.home() / "Downloads" / selected.name
            self.file_dialog = pfd.save_file(

                "Receive guest file",
                str(destination),

            )
            self.file_dialog_target = ("filesystem-file", "receive")

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(snapshot is None or self.filesystem_busy)

        if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:

            destination = Path.home() / "Downloads" / "harmony-filesystem.csv"
            self.file_dialog = pfd.save_file(

                "Export guest directory listing",
                str(destination),

            )
            self.file_dialog_target = ("filesystem-index", "export")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _load_filesystem(self, path: str,) -> None:

        if self.filesystem_busy:

            return

        self.filesystem_busy = True
        self.filesystem_error = ""

        def worker() -> None:

            try:

                snapshot = self.backend.load_filesystem(path)
                self.events.put(("filesystem", (True, snapshot)))

            except Exception as error:

                self.events.put(("filesystem", (False, str(error))))

        threading.Thread(

            target=worker,
            name="filesystem-list",
            daemon=True,

        ).start()

    def _complete_filesystem(self, success: bool, payload: Any,) -> None:

        self.filesystem_busy = False

        if not success:

            self.filesystem_error = str(payload)

            return

        snapshot: FileSystemSnapshot = payload
        self.filesystem_snapshot = snapshot
        self.filesystem_path = snapshot.path
        self.filesystem_selected = None
        self._filter_filesystem(RESEARCH_TOOL_BY_KEY["filesystem"])

    def _filter_filesystem(self, spec: ResearchToolSpec,) -> None:

        if self.filesystem_snapshot is None:

            self.filesystem_entries = ()
            self.filesystem_selected = None

            return

        view = spec.options[self.research_option]
        self.filesystem_entries = tuple(

            entry
            for entry in self.filesystem_snapshot.entries
            if entry.matches(self.research_filter, view)

        )

        if self.filesystem_selected not in self.filesystem_entries:

            self.filesystem_selected = None

    def _download_filesystem_entry(self, destination: Path,) -> None:

        entry = self.filesystem_selected

        if entry is None or self.filesystem_busy:

            return

        self.filesystem_busy = True
        self.filesystem_error = ""

        def worker() -> None:

            try:

                result = self.backend.receive_filesystem_entry(entry, destination)
                self.events.put(("filesystem-download", (True, result)))

            except Exception as error:

                self.events.put(("filesystem-download", (False, str(error))))

        threading.Thread(

            target=worker,
            name="filesystem-receive",
            daemon=True,

        ).start()

    def _complete_filesystem_download(self, success: bool, payload: Any,) -> None:

        self.filesystem_busy = False

        if success:

            self._toast(f"Guest file received at {payload}", "success")

        else:

            self.filesystem_error = str(payload)
            self._toast(

                f"Unable to receive guest file: {payload}",
                "error",

            )

    def _export_filesystem(self, destination: Path,) -> None:

        if self.filesystem_snapshot is None:

            return

        try:

            result = self.backend.export_filesystem(

                destination,
                self.filesystem_snapshot,

            )
            self._toast(

                f"Guest directory listing exported to {result}",
                "success",

            )

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(

                f"Unable to export directory listing: {error}",
                "error",

            )

    def _render_memory_inspector_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1180.0, 760.0)):

            return

        active = self._is_active(instance)
        snapshot = self.memory_snapshot
        process_name = snapshot.process.name if snapshot is not None else "Not loaded"
        regions = self.memory_filtered_regions

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect Linux process mappings and extract individual readable regions through HDC.",

        )
        imgui.begin_child(

            "memory-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROCESS", process_name),
            ("MAPPINGS", f"{len(snapshot.regions):,}" if snapshot is not None else "0"),
            ("MAPPED", format_bytes(snapshot.mapped_bytes) if snapshot is not None else "0 B"),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("memory-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_disabled(self.memory_busy or not active)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "PROCESS")
        imgui.set_next_item_width(360.0)
        labels = (

            tuple(process.label() for process in self.memory_processes)
            or ("No processes loaded",)

        )
        changed, self.memory_process_index = imgui.combo(

            "##memory-process",
            self.memory_process_index,
            labels,

        )

        if changed and self.memory_processes:

            process = self.memory_processes[self.memory_process_index]
            self.research_filter = str(process.pid)
            self.memory_snapshot = None
            self.memory_filtered_regions = ()
            self.memory_selected_region = None

        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "PERMISSIONS")
        imgui.set_next_item_width(180.0)
        filter_changed, self.research_option = imgui.combo(

            "##memory-permissions",
            self.research_option,
            spec.options,

        )

        if filter_changed:

            self._filter_memory_regions(spec)

        imgui.end_group()
        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_SYNC}  Processes", (112.0, 0.0)):

            self._load_memory_processes()

        imgui.same_line()
        imgui.begin_disabled(not self.memory_processes)

        if self._primary_button(f"{fa.ICON_FA_SEARCH}  Load Maps", (112.0, 0.0)):

            self._load_memory_maps()

        imgui.end_disabled()
        imgui.end_disabled()

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before inspecting process memory.",

            )

        elif self.memory_error:

            imgui.text_colored(palette(self.dark)["error"], self.memory_error)

        elif self.memory_busy:

            imgui.text_colored(palette(self.dark)["muted"], self.memory_operation)

        elif snapshot is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                (

                    f"Showing {len(regions):,} of {len(snapshot.regions):,} mappings  |  "
                    f"Readable: {format_bytes(snapshot.readable_bytes)}"

                ),

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Select a process and load its current memory map.",

            )

        table_height = max(250.0, imgui.get_content_region_avail().y - 92.0)

        if imgui.begin_table(

            "memory-regions",
            6,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column(

                "START",
                imgui.TableColumnFlags_.width_fixed,
                132.0,

            )
            imgui.table_setup_column(

                "END",
                imgui.TableColumnFlags_.width_fixed,
                132.0,

            )
            imgui.table_setup_column(

                "PERMS",
                imgui.TableColumnFlags_.width_fixed,
                68.0,

            )
            imgui.table_setup_column(

                "SIZE",
                imgui.TableColumnFlags_.width_fixed,
                92.0,

            )
            imgui.table_setup_column(

                "OFFSET",
                imgui.TableColumnFlags_.width_fixed,
                108.0,

            )
            imgui.table_setup_column(

                "MODULE",
                imgui.TableColumnFlags_.width_stretch,
                320.0,

            )
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(regions))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    region = regions[index]
                    selected = region == self.memory_selected_region
                    imgui.table_next_row()
                    imgui.table_next_column()
                    clicked, _ = imgui.selectable(

                        f"0x{region.start:016x}##memory-{region.start:x}-{index}",
                        selected,
                        imgui.SelectableFlags_.span_all_columns,

                    )

                    if clicked:

                        self.memory_selected_region = region

                    imgui.table_next_column()
                    imgui.text(f"0x{region.end:016x}")
                    imgui.table_next_column()
                    imgui.text(region.permissions)
                    imgui.table_next_column()
                    imgui.text(format_bytes(region.size))
                    imgui.table_next_column()
                    imgui.text(f"0x{region.offset:x}")
                    imgui.table_next_column()
                    imgui.text(region.module)

                    if imgui.is_item_hovered() and region.path:

                        imgui.set_tooltip(region.path)

            imgui.end_table()

        selected = self.memory_selected_region

        if selected is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                (

                    f"Selected 0x{selected.start:x}-0x{selected.end:x}  |  "
                    f"{selected.permissions}  |  {format_bytes(selected.size)}"

                ),

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Select a mapping to enable region extraction.",

            )

        imgui.same_line(self._right_x(300.0))
        imgui.begin_disabled(snapshot is None or self.memory_busy)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Maps", (112.0, 30.0)):

            process = snapshot.process if snapshot is not None else None
            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"memory-maps-{process.pid if process else 0}.csv"

            )
            self.file_dialog = pfd.save_file(

                "Export memory maps",
                str(destination),

            )
            self.file_dialog_target = ("memory-maps", "export")

        imgui.end_disabled()
        imgui.same_line()
        dump_disabled = (

            snapshot is None
            or selected is None
            or not selected.readable
            or selected.size > MAX_DUMP_SIZE
            or self.memory_busy

        )
        imgui.begin_disabled(dump_disabled)

        if imgui.button(f"{fa.ICON_FA_SAVE}  Dump Region", (112.0, 30.0)):

            assert snapshot is not None
            assert selected is not None
            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"memory-{snapshot.process.pid}-{selected.start:x}-{selected.end:x}.bin"

            )
            self.file_dialog = pfd.save_file(

                "Dump memory region",
                str(destination),

            )
            self.file_dialog_target = ("memory-dump", "dump")

        imgui.end_disabled()

        if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) and dump_disabled:

            if selected is None:

                reason = "Select a memory mapping first"

            elif not selected.readable:

                reason = "The selected mapping is not readable"

            elif selected.size > MAX_DUMP_SIZE:

                reason = f"Region dumps are limited to {MAX_DUMP_SIZE // (1024 * 1024)} MiB"

            else:

                reason = "Wait for the current memory operation to finish"

            imgui.set_tooltip(reason)

        imgui.same_line()

        if imgui.button("Close", (68.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _load_memory_processes(self,) -> None:

        if self.memory_busy:

            return

        self.memory_busy = True
        self.memory_error = ""
        self.memory_operation = "Loading guest processes..."

        def worker() -> None:

            try:

                processes = self.backend.memory_processes()
                self.events.put(("memory-processes", (True, processes)))

            except Exception as error:

                self.events.put(("memory-processes", (False, str(error))))

        threading.Thread(

            target=worker,
            name="memory-processes",
            daemon=True,

        ).start()

    def _complete_memory_processes(self, success: bool, payload: Any,) -> None:

        self.memory_busy = False

        if not success:

            self.memory_error = str(payload)

            return

        self.memory_processes = tuple(payload)

        if not self.memory_processes:

            self.memory_error = "No guest processes were returned"

            return

        preferred = next(

            (

                index
                for index, process in enumerate(self.memory_processes)
                if process.name == "com.ohos.sceneboard"

            ),
            0,

        )
        self.memory_process_index = preferred
        self.research_filter = str(self.memory_processes[preferred].pid)
        self._load_memory_maps()

    def _load_memory_maps(self,) -> None:

        if self.memory_busy or not self.memory_processes:

            return

        process = self.memory_processes[self.memory_process_index]
        self.research_filter = str(process.pid)
        self.memory_busy = True
        self.memory_error = ""
        self.memory_operation = (

            f"Loading memory maps for {process.name} [{process.pid}]..."

        )

        def worker() -> None:

            try:

                snapshot = self.backend.load_memory_maps(

                    self.research_filter,
                    self.memory_processes,

                )
                self.events.put(("memory-maps", (True, snapshot)))

            except Exception as error:

                self.events.put(("memory-maps", (False, str(error))))

        threading.Thread(

            target=worker,
            name="memory-maps",
            daemon=True,

        ).start()

    def _complete_memory_maps(self, success: bool, payload: Any,) -> None:

        self.memory_busy = False

        if not success:

            self.memory_error = str(payload)

            return

        self.memory_snapshot = payload
        self.memory_selected_region = None
        self._filter_memory_regions(RESEARCH_TOOL_BY_KEY["memory"])
        self._toast(f"Loaded {len(payload.regions):,} memory mappings", "success")

    def _filter_memory_regions(self, spec: ResearchToolSpec,) -> None:

        if self.memory_snapshot is None:

            self.memory_filtered_regions = ()

            return

        permission = spec.options[self.research_option]
        self.memory_filtered_regions = tuple(

            region
            for region in self.memory_snapshot.regions
            if region.matches(permission)

        )

        if self.memory_selected_region not in self.memory_filtered_regions:

            self.memory_selected_region = None

    def _dump_memory_region(self, destination: Path,) -> None:

        if (

            self.memory_busy
            or self.memory_snapshot is None
            or self.memory_selected_region is None

        ):

            return

        if destination.suffix.casefold() != ".bin":

            destination = destination.with_suffix(".bin")

        snapshot = self.memory_snapshot
        region = self.memory_selected_region
        self.memory_busy = True
        self.memory_error = ""
        self.memory_operation = (

            f"Dumping {format_bytes(region.size)} from process {snapshot.process.pid}..."

        )

        def worker() -> None:

            try:

                result = self.backend.dump_memory_region(

                    snapshot,
                    region,
                    destination,

                )
                self.events.put(("memory-dump", (True, result)))

            except Exception as error:

                self.events.put(("memory-dump", (False, str(error))))

        threading.Thread(

            target=worker,
            name="memory-dump",
            daemon=True,

        ).start()

    def _complete_memory_dump(self, success: bool, payload: Any,) -> None:

        self.memory_busy = False

        if not success:

            self.memory_error = str(payload)
            self._toast(f"Unable to dump memory: {payload}", "error")

            return

        self._toast(f"Memory region saved to {payload}", "success")

    def _export_memory_maps(self, destination: Path,) -> None:

        if self.memory_snapshot is None:

            return

        try:

            if destination.suffix.casefold() != ".csv":

                destination = destination.with_suffix(".csv")

            result = self.backend.export_memory_maps(

                destination,
                self.memory_snapshot,

            )
            self._toast(f"Memory maps exported to {result}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export memory maps: {error}", "error")

    def _render_crash_analyzer_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1040.0, 680.0)):

            return

        active = self._is_active(instance)
        snapshot = self.crash_snapshot
        selected = self.crash_selected
        report = self.crash_report

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect FaultLogger reports, native tombstones and persistent kernel crash artifacts.",

        )
        imgui.begin_child(

            "crash-summary",
            (0.0, 64.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("ARTIFACTS", f"{len(snapshot.artifacts):,}" if snapshot is not None else "0"),
            ("SOURCES", f"{len(snapshot.scanned_roots):,}" if snapshot is not None else "0"),
            ("SELECTED", selected.kind if selected is not None else "None"),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("crash-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_disabled(self.crash_busy or not active)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.filter_label.upper())
        imgui.set_next_item_width(420.0)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##crash-filter",
            spec.filter_hint,
            self.research_filter,

        )

        if changed:

            self._filter_crashes(spec)

        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.option_label.upper())
        imgui.set_next_item_width(180.0)
        filter_changed, self.research_option = imgui.combo(

            "##crash-kind",
            self.research_option,
            spec.options,

        )

        if filter_changed:

            self._filter_crashes(spec)

        imgui.end_group()
        imgui.same_line()

        if self._primary_button(f"{fa.ICON_FA_SEARCH}  Scan Crashes", (128.0, 0.0)):

            self._scan_crashes()

        imgui.end_disabled()

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before scanning crash artifacts.",

            )

        elif self.crash_error:

            imgui.text_colored(palette(self.dark)["error"], self.crash_error)

        elif self.crash_busy:

            imgui.text_colored(palette(self.dark)["muted"], self.crash_operation)

        elif snapshot is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.crash_filtered):,} of {len(snapshot.artifacts):,} artifacts",

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Scan the active instance for crash artifacts.",

            )

        if imgui.begin_table(

            "crash-artifacts",
            6,
            TABLE_FLAGS,
            (0.0, 210.0),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column(

                "TIME",
                imgui.TableColumnFlags_.width_fixed,
                150.0,

            )
            imgui.table_setup_column(

                "PROCESS",
                imgui.TableColumnFlags_.width_stretch,
                210.0,

            )
            imgui.table_setup_column(

                "PID",
                imgui.TableColumnFlags_.width_fixed,
                72.0,

            )
            imgui.table_setup_column(

                "SIGNAL",
                imgui.TableColumnFlags_.width_fixed,
                92.0,

            )
            imgui.table_setup_column(

                "THREAD",
                imgui.TableColumnFlags_.width_stretch,
                170.0,

            )
            imgui.table_setup_column(

                "ARTIFACT",
                imgui.TableColumnFlags_.width_stretch,
                260.0,

            )
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.crash_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    artifact = self.crash_filtered[index]
                    is_selected = (

                        selected is not None
                        and artifact.remote_path == selected.remote_path

                    )
                    imgui.table_next_row()
                    imgui.table_next_column()
                    clicked, _ = imgui.selectable(

                        f"{artifact.timestamp}##crash-{index}",
                        is_selected,
                        imgui.SelectableFlags_.span_all_columns,

                    )

                    if clicked:

                        self.crash_selected = artifact
                        self.crash_report = None
                        self._load_crash_report(artifact)

                    imgui.table_next_column()
                    imgui.text(artifact.process)
                    imgui.table_next_column()
                    imgui.text(str(artifact.pid or "-"))
                    imgui.table_next_column()
                    imgui.text(artifact.signal)
                    imgui.table_next_column()
                    imgui.text(artifact.thread)
                    imgui.table_next_column()
                    imgui.text(artifact.name)

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(artifact.remote_path)

            imgui.end_table()

        if (

            report is not None
            and selected is not None
            and report.artifact.remote_path == selected.remote_path

        ):

            status = (

                f"{report.artifact.process}  |  PID {report.artifact.pid or '-'}  |  "
                f"{report.artifact.signal}  |  {format_bytes(report.artifact.size)}"

            )
            imgui.text_colored(palette(self.dark)["muted"], status)

            if report.truncated:

                imgui.same_line()
                imgui.text_colored(

                    palette(self.dark)["warning"],
                    "Preview truncated to 256 KB",

                )

            preview_height = max(

                100.0,
                min(160.0, imgui.get_content_region_avail().y - 42.0),

            )
            imgui.input_text_multiline(

                "##crash-preview",
                report.text,
                (-1.0, preview_height),
                imgui.InputTextFlags_.read_only,

            )

        else:

            preview_height = max(

                100.0,
                min(160.0, imgui.get_content_region_avail().y - 42.0),

            )
            imgui.begin_child(

                "crash-preview-empty",
                (0.0, preview_height),
                imgui.ChildFlags_.borders,

            )
            detail = (

                "Select an artifact to load its report preview."
                if snapshot and snapshot.artifacts
                else spec.empty_detail

            )
            imgui.text_colored(palette(self.dark)["muted"], detail)
            imgui.end_child()

        imgui.begin_disabled(

            snapshot is None
            or not snapshot.artifacts
            or self.crash_busy

        )

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Index", (112.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / "crash-artifacts.csv"

            )
            self.file_dialog = pfd.save_file(

                "Export crash artifact index",
                str(destination),

            )
            self.file_dialog_target = ("crash-index", "export")

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(selected is None or self.crash_busy)

        if imgui.button(f"{fa.ICON_FA_SAVE}  Save Artifact", (118.0, 30.0)):

            assert selected is not None
            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / selected.name

            )
            self.file_dialog = pfd.save_file(

                "Save crash artifact",
                str(destination),

            )
            self.file_dialog_target = ("crash-artifact", "save")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _scan_crashes(self,) -> None:

        if self.crash_busy:

            return

        self.crash_busy = True
        self.crash_error = ""
        self.crash_operation = "Scanning HarmonyOS crash directories..."

        def worker() -> None:

            try:

                snapshot = self.backend.scan_crashes()
                self.events.put(("crashes", (True, snapshot)))

            except Exception as error:

                self.events.put(("crashes", (False, str(error))))

        threading.Thread(

            target=worker,
            name="crash-scan",
            daemon=True,

        ).start()

    def _complete_crash_scan(self, success: bool, payload: Any,) -> None:

        self.crash_busy = False

        if not success:

            self.crash_error = str(payload)

            return

        self.crash_snapshot = payload
        self.crash_selected = None
        self.crash_report = None
        self._filter_crashes(RESEARCH_TOOL_BY_KEY["crashes"])

        if payload.artifacts:

            self.crash_selected = payload.artifacts[0]
            self._load_crash_report(payload.artifacts[0])

        else:

            self._toast("No crash artifacts were found", "info")

    def _filter_crashes(self, spec: ResearchToolSpec,) -> None:

        if self.crash_snapshot is None:

            self.crash_filtered = ()

            return

        kind = spec.options[self.research_option]
        self.crash_filtered = tuple(

            artifact
            for artifact in self.crash_snapshot.artifacts
            if artifact.matches(self.research_filter, kind)

        )

        if self.crash_selected not in self.crash_filtered:

            self.crash_selected = None
            self.crash_report = None

    def _load_crash_report(self, artifact: CrashArtifact,) -> None:

        if self.crash_busy:

            return

        self.crash_busy = True
        self.crash_error = ""
        self.crash_operation = f"Loading {artifact.name}..."

        def worker() -> None:

            try:

                report = self.backend.load_crash_report(artifact)
                self.events.put(("crash-report", (True, report)))

            except Exception as error:

                self.events.put(("crash-report", (False, str(error))))

        threading.Thread(

            target=worker,
            name="crash-report",
            daemon=True,

        ).start()

    def _complete_crash_report(self, success: bool, payload: Any,) -> None:

        self.crash_busy = False

        if not success:

            self.crash_error = str(payload)

            return

        report: CrashReport = payload
        self.crash_report = report
        self.crash_selected = report.artifact

        if self.crash_snapshot is not None:

            self.crash_snapshot = CrashSnapshot(

                tuple(

                    report.artifact
                    if artifact.remote_path == report.artifact.remote_path
                    else artifact
                    for artifact in self.crash_snapshot.artifacts

                ),
                self.crash_snapshot.scanned_roots,

            )
            self._filter_crashes(RESEARCH_TOOL_BY_KEY["crashes"])

    def _receive_crash_artifact(self, destination: Path,) -> None:

        if self.crash_busy or self.crash_selected is None:

            return

        artifact = self.crash_selected
        self.crash_busy = True
        self.crash_error = ""
        self.crash_operation = f"Receiving {artifact.name}..."

        def worker() -> None:

            try:

                result = self.backend.receive_crash_artifact(artifact, destination)
                self.events.put(("crash-download", (True, result)))

            except Exception as error:

                self.events.put(("crash-download", (False, str(error))))

        threading.Thread(

            target=worker,
            name="crash-download",
            daemon=True,

        ).start()

    def _complete_crash_download(self, success: bool, payload: Any,) -> None:

        self.crash_busy = False

        if not success:

            self.crash_error = str(payload)
            self._toast(f"Unable to save crash artifact: {payload}", "error")

            return

        self._toast(f"Crash artifact saved to {payload}", "success")

    def _export_crash_index(self, destination: Path,) -> None:

        if self.crash_snapshot is None:

            return

        try:

            if destination.suffix.casefold() != ".csv":

                destination = destination.with_suffix(".csv")

            result = self.backend.export_crash_index(

                destination,
                self.crash_snapshot,

            )
            self._toast(f"Crash artifact index exported to {result}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export crash artifact index: {error}", "error")

    def _render_kernel_event_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1180.0, 760.0)):

            return

        active = self._is_active(instance)
        snapshot = self.kernel_events
        capturing = snapshot.state in {"Starting", "Running", "Paused", "Stopping"}
        category = spec.options[self.research_option]
        rows = tuple(

            event
            for event in snapshot.events
            if event.matches(self.research_filter, category)

        )[-5000:]

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Stream process, memory, Binder IPC and driver tracepoints from an isolated tracefs instance.",

        )
        imgui.begin_child(

            "kernel-event-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROVIDER", f"tracefs / {len(snapshot.enabled_events)} tracepoints"),
            ("STATE", snapshot.state),
            ("EVENTS", f"{snapshot.received:,} received  |  {snapshot.dropped:,} dropped"),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("kernel-event-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)

                if label == "STATE":

                    self._status_text(value)

                else:

                    imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_disabled(capturing)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "EVENT OR PROCESS")
        imgui.set_next_item_width(340.0)
        _, self.research_filter = imgui.input_text_with_hint(

            "##kernel-event-filter",
            "All events, PID or process name",
            self.research_filter,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "CATEGORY")
        imgui.set_next_item_width(180.0)
        _, self.research_option = imgui.combo(

            "##kernel-event-category",
            self.research_option,
            spec.options,

        )
        imgui.end_group()
        imgui.end_disabled()
        imgui.same_line()

        if not capturing:

            imgui.begin_disabled(not active)

            if self._primary_button(f"{fa.ICON_FA_PLAY}  Start Monitor", (136.0, 0.0)):

                self._start_kernel_events()

            imgui.end_disabled()

        else:

            if snapshot.state == "Paused":

                if imgui.button(f"{fa.ICON_FA_PLAY}  Resume", (98.0, 0.0)):

                    self.backend.resume_kernel_events()
                    self._mark_kernel_events_dirty()

            elif snapshot.state == "Running":

                if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (98.0, 0.0)):

                    self.backend.pause_kernel_events()
                    self._mark_kernel_events_dirty()

            else:

                imgui.begin_disabled()
                imgui.button(snapshot.state, (98.0, 0.0))
                imgui.end_disabled()

            imgui.same_line()

            if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

                self._stop_kernel_events()

        if not active and not capturing:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before opening a kernel event session.",

            )

        elif snapshot.error:

            imgui.text_colored(palette(self.dark)["error"], snapshot.error)

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(rows):,} events. Numeric process filters are applied through set_event_pid.",

            )

        table_height = max(260.0, imgui.get_content_region_avail().y - 78.0)

        if imgui.begin_table(

            "kernel-event-results",
            7,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("TIMESTAMP", imgui.TableColumnFlags_.width_fixed, 108.0)
            imgui.table_setup_column("CPU", imgui.TableColumnFlags_.width_fixed, 48.0)
            imgui.table_setup_column("PROCESS", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_setup_column("PID / TID", imgui.TableColumnFlags_.width_fixed, 110.0)
            imgui.table_setup_column("CATEGORY", imgui.TableColumnFlags_.width_fixed, 84.0)
            imgui.table_setup_column("EVENT", imgui.TableColumnFlags_.width_fixed, 210.0)
            imgui.table_setup_column("DETAIL", imgui.TableColumnFlags_.width_stretch, 360.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(rows))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    event = rows[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(f"{event.timestamp:.6f}")
                    imgui.table_next_column()
                    imgui.text(str(event.cpu))
                    imgui.table_next_column()
                    imgui.text(event.process)
                    imgui.table_next_column()
                    imgui.text(f"{event.pid} / {event.tid}")
                    imgui.table_next_column()
                    imgui.text(event.category)
                    imgui.table_next_column()
                    imgui.text(event.name)
                    imgui.table_next_column()
                    imgui.text(event.detail)

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(event.detail)

            if self.kernel_events_auto_scroll and len(snapshot.events) != self.kernel_events_rendered_count:

                imgui.set_scroll_here_y(1.0)
                self.kernel_events_rendered_count = len(snapshot.events)

            imgui.end_table()

        _, self.kernel_events_auto_scroll = imgui.checkbox(

            "Auto-scroll",
            self.kernel_events_auto_scroll,

        )
        imgui.same_line()

        if imgui.button("Clear"):

            self.backend.clear_kernel_events()
            self._mark_kernel_events_dirty()

        imgui.same_line(self._right_x(184.0))
        imgui.begin_disabled(not rows)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (104.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"kernel-events-{datetime.now():%Y%m%d-%H%M%S}.csv"

            )
            self.file_dialog = pfd.save_file("Export kernel events", str(destination))
            self.file_dialog_target = ("kernel-events", "export")

        imgui.end_disabled()
        imgui.same_line()

        if imgui.button("Close", (72.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _start_kernel_events(self,) -> None:

        try:

            category = RESEARCH_TOOL_BY_KEY["kernel-events"].options[self.research_option]
            self.backend.start_kernel_events(

                self.research_filter,
                category,
                self._mark_kernel_events_dirty,

            )
            self._mark_kernel_events_dirty()

        except (RuntimeError, ValueError, OSError) as error:

            self._toast(str(error), "error")

    def _stop_kernel_events(self,) -> None:

        def worker() -> None:

            self.backend.stop_kernel_events()
            self._mark_kernel_events_dirty()

        threading.Thread(

            target=worker,
            name="stop-kernel-events",
            daemon=True,

        ).start()

    def _mark_kernel_events_dirty(self,) -> None:

        self.kernel_events_dirty = True

    def _refresh_kernel_events(self,) -> None:

        now = time.monotonic()

        if not self.kernel_events_dirty or now - self.kernel_events_refreshed_at < 0.1:

            return

        self.kernel_events_dirty = False
        self.kernel_events = self.backend.kernel_event_snapshot()
        self.kernel_events_refreshed_at = now

    def _export_kernel_events(self, destination: Path,) -> None:

        try:

            if destination.suffix.casefold() != ".csv":

                destination = destination.with_suffix(".csv")

            spec = RESEARCH_TOOL_BY_KEY["kernel-events"]
            category = spec.options[self.research_option]
            events = [

                event
                for event in self.kernel_events.events
                if event.matches(self.research_filter, category)

            ]
            self.backend.export_kernel_events(destination, events)
            self._toast(f"Kernel events exported to {destination}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export kernel events: {error}", "error")

    def _render_qemu_device_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1080.0, 700.0)):

            return

        active = self._is_active(instance)
        snapshot = self.qemu_device_snapshot
        selected = self.qemu_device_selected

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect emulated PCI and VirtIO devices through the private QEMU Machine Protocol endpoint.",

        )
        imgui.begin_child(

            "qemu-device-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("QEMU", snapshot.version if snapshot is not None else "-"),
            (

                "RUNTIME",
                snapshot.status
                if snapshot is not None
                else "Running"
                if active
                else "Stopped",

            ),
            ("DEVICES", f"{len(snapshot.devices):,}" if snapshot is not None else "0"),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("qemu-device-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)

                if label == "RUNTIME":

                    self._status_text(value)

                else:

                    imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.filter_label.upper())
        imgui.set_next_item_width(430.0)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##qemu-device-filter",
            spec.filter_hint,
            self.research_filter,

        )

        if changed:

            self._filter_qemu_devices(spec)

        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.option_label.upper())
        imgui.set_next_item_width(180.0)
        changed, self.research_option = imgui.combo(

            "##qemu-device-bus",
            self.research_option,
            spec.options,

        )

        if changed:

            self._filter_qemu_devices(spec)

        imgui.end_group()
        imgui.same_line()

        if self._primary_button(

            f"{fa.ICON_FA_SYNC}  Refresh",
            (112.0, 0.0),
            disabled=self.qemu_devices_busy or not active,

        ):

            self._refresh_qemu_devices()

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before inspecting QEMU devices.",

            )

        elif self.qemu_devices_error:

            imgui.text_colored(palette(self.dark)["error"], self.qemu_devices_error)

        elif self.qemu_devices_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Querying the QEMU device tree and runtime counters...",

            )

        elif snapshot is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.qemu_devices_filtered):,} of {len(snapshot.devices):,} devices",

            )

        table_height = min(250.0, max(180.0, imgui.get_content_region_avail().y * 0.48))

        if imgui.begin_table(

            "qemu-device-results",
            6,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("DEVICE", imgui.TableColumnFlags_.width_stretch, 260.0)
            imgui.table_setup_column("BUS", imgui.TableColumnFlags_.width_fixed, 92.0)
            imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 82.0)
            imgui.table_setup_column("QUEUES", imgui.TableColumnFlags_.width_fixed, 92.0)
            imgui.table_setup_column("IRQS", imgui.TableColumnFlags_.width_fixed, 100.0)
            imgui.table_setup_column("ACTIVITY", imgui.TableColumnFlags_.width_stretch, 220.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.qemu_devices_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    device = self.qemu_devices_filtered[index]
                    is_selected = (

                        selected is not None
                        and device.address == selected.address

                    )
                    imgui.table_next_row()
                    imgui.table_next_column()
                    clicked, _ = imgui.selectable(

                        f"{device.name}##qemu-device-{index}",
                        is_selected,
                        imgui.SelectableFlags_.span_all_columns,

                    )

                    if clicked:

                        self.qemu_device_selected = device

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(device.address)

                    imgui.table_next_column()
                    imgui.text(device.bus)
                    imgui.table_next_column()
                    imgui.text(device.state)
                    imgui.table_next_column()
                    imgui.text(device.queues)
                    imgui.table_next_column()
                    imgui.text(device.irqs)
                    imgui.table_next_column()
                    imgui.text(device.activity)

            imgui.end_table()

        selected = self.qemu_device_selected

        if selected is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"{selected.name}  |  {selected.address}  |  {selected.bus}",

            )
            imgui.input_text_multiline(

                "##qemu-device-details",
                selected.details,
                (-1.0, max(96.0, imgui.get_content_region_avail().y - 42.0)),
                imgui.InputTextFlags_.read_only,

            )

        else:

            imgui.begin_child(

                "qemu-device-empty",
                (0.0, max(96.0, imgui.get_content_region_avail().y - 42.0)),
                imgui.ChildFlags_.borders,

            )
            imgui.text_colored(

                palette(self.dark)["muted"],
                spec.empty_detail
                if snapshot is not None
                else "Refresh the active instance to load its QEMU devices.",

            )
            imgui.end_child()

        imgui.begin_disabled(snapshot is None or self.qemu_devices_busy)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Snapshot", (132.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"qemu-devices-{datetime.now():%Y%m%d-%H%M%S}.json"

            )
            self.file_dialog = pfd.save_file(

                "Export QEMU device snapshot",
                str(destination),

            )
            self.file_dialog_target = ("qemu-devices", "export")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _refresh_qemu_devices(self,) -> None:

        if self.qemu_devices_busy:

            return

        self.qemu_devices_busy = True
        self.qemu_devices_error = ""

        def worker() -> None:

            try:

                snapshot = self.backend.inspect_qemu_devices()
                self.events.put(("qemu-devices", (True, snapshot)))

            except Exception as error:

                self.events.put(("qemu-devices", (False, str(error))))

        threading.Thread(

            target=worker,
            name="qemu-device-inspector",
            daemon=True,

        ).start()

    def _complete_qemu_devices(self, success: bool, payload: Any,) -> None:

        self.qemu_devices_busy = False

        if not success:

            self.qemu_devices_error = str(payload)

            return

        self.qemu_device_snapshot = payload
        self._filter_qemu_devices(RESEARCH_TOOL_BY_KEY["qemu-devices"])
        self.qemu_device_selected = (

            self.qemu_devices_filtered[0]
            if self.qemu_devices_filtered
            else None

        )

    def _filter_qemu_devices(self, spec: ResearchToolSpec,) -> None:

        if self.qemu_device_snapshot is None:

            self.qemu_devices_filtered = ()

            return

        bus = spec.options[self.research_option]
        self.qemu_devices_filtered = tuple(

            device
            for device in self.qemu_device_snapshot.devices
            if device.matches(self.research_filter, bus)

        )

        if self.qemu_device_selected not in self.qemu_devices_filtered:

            self.qemu_device_selected = (

                self.qemu_devices_filtered[0]
                if self.qemu_devices_filtered
                else None

            )

    def _export_qemu_devices(self, destination: Path,) -> None:

        if self.qemu_device_snapshot is None:

            return

        try:

            result = self.backend.export_qemu_devices(

                destination,
                self.qemu_device_snapshot,

            )
            self._toast(f"QEMU device snapshot exported to {result}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export QEMU device snapshot: {error}", "error")

    def _render_system_property_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1100.0, 700.0)):

            return

        active = self._is_active(instance)
        snapshot = self.property_snapshot

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Inspect HarmonyOS parameters, registered system abilities, mounts and security state.",

        )
        imgui.begin_child(

            "property-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            (

                "PROPERTIES",
                f"{len(snapshot.properties):,}"
                if snapshot is not None
                else "0",

            ),
            (

                "SOURCES",
                f"{len(snapshot.sources):,}"
                if snapshot is not None
                else "0",

            ),
            ("SECURITY", self._property_security_state(snapshot)),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("property-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.filter_label.upper())
        imgui.set_next_item_width(430.0)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##property-filter",
            spec.filter_hint,
            self.research_filter,

        )

        if changed:

            self._filter_system_properties(spec)

        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.option_label.upper())
        imgui.set_next_item_width(180.0)
        changed, self.research_option = imgui.combo(

            "##property-namespace",
            self.research_option,
            spec.options,

        )

        if changed:

            self._filter_system_properties(spec)

        imgui.end_group()
        imgui.same_line()

        if self._primary_button(

            f"{fa.ICON_FA_SYNC}  Load Properties",
            (142.0, 0.0),
            disabled=self.properties_busy or not active,

        ):

            self._load_system_properties()

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before loading system properties.",

            )

        elif self.properties_error:

            imgui.text_colored(palette(self.dark)["error"], self.properties_error)

        elif self.properties_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Collecting guest parameters and runtime state...",

            )

        elif snapshot is not None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.properties_filtered):,} of {len(snapshot.properties):,} entries",

            )

        table_height = max(260.0, imgui.get_content_region_avail().y - 42.0)

        if imgui.begin_table(

            "property-results",
            4,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("NAMESPACE", imgui.TableColumnFlags_.width_fixed, 104.0)
            imgui.table_setup_column("KEY", imgui.TableColumnFlags_.width_stretch, 310.0)
            imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch, 480.0)
            imgui.table_setup_column("SOURCE", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.properties_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    item = self.properties_filtered[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(item.namespace)
                    imgui.table_next_column()
                    imgui.text(item.key)

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(item.key)

                    imgui.table_next_column()
                    imgui.text(item.value)

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(item.value)

                    imgui.table_next_column()
                    imgui.text(item.source)

            imgui.end_table()

        imgui.begin_disabled(snapshot is None or self.properties_busy)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"system-properties-{datetime.now():%Y%m%d-%H%M%S}.csv"

            )
            self.file_dialog = pfd.save_file(

                "Export system properties",
                str(destination),

            )
            self.file_dialog_target = ("system-properties", "export")

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _load_system_properties(self,) -> None:

        if self.properties_busy:

            return

        self.properties_busy = True
        self.properties_error = ""

        def worker() -> None:

            try:

                snapshot = self.backend.load_system_properties()
                self.events.put(("system-properties", (True, snapshot)))

            except Exception as error:

                self.events.put(("system-properties", (False, str(error))))

        threading.Thread(

            target=worker,
            name="system-property-loader",
            daemon=True,

        ).start()

    def _complete_system_properties(self, success: bool, payload: Any,) -> None:

        self.properties_busy = False

        if not success:

            self.properties_error = str(payload)

            return

        self.property_snapshot = payload
        self._filter_system_properties(RESEARCH_TOOL_BY_KEY["properties"])

    def _filter_system_properties(self, spec: ResearchToolSpec,) -> None:

        if self.property_snapshot is None:

            self.properties_filtered = ()

            return

        namespace = spec.options[self.research_option]
        self.properties_filtered = tuple(

            item
            for item in self.property_snapshot.properties
            if item.matches(self.research_filter, namespace)

        )

    def _export_system_properties(self, destination: Path,) -> None:

        if self.property_snapshot is None:

            return

        try:

            result = self.backend.export_system_properties(

                destination,
                self.property_snapshot,

            )
            self._toast(f"System properties exported to {result}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export system properties: {error}", "error")

    @staticmethod
    def _property_security_state(snapshot: SystemPropertySnapshot | None,) -> str:

        if snapshot is None:

            return "-"

        for item in snapshot.properties:

            if item.namespace == "Security" and item.key == "SELINUX":

                return item.value

        return "Unknown"

    def _render_arkui_inspector_modal(self, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
        if not self._begin_modal("Research Tool", (1180.0, 760.0)):
            return
        active = self._is_active(instance)
        snapshot = self.arkui_snapshot
        selected = self.arkui_selected

        imgui.text(spec.title)
        imgui.text_colored(
            palette(self.dark)["muted"],
            "Inspect the active component hierarchy and perform coordinate-based uitest actions.",
        )
        imgui.begin_child("arkui-summary", (0.0, 66.0), imgui.ChildFlags_.borders)
        values = (
            ("INSTANCE", instance.name),
            ("BUNDLE", snapshot.bundle if snapshot is not None and snapshot.bundle else "All windows"),
            ("WINDOWS", str(snapshot.windows) if snapshot is not None else "0"),
            ("NODES", f"{len(snapshot.nodes):,}" if snapshot is not None else "0"),
        )
        width = max(180.0, imgui.get_content_region_avail().x / 4.0)
        for index, (label, value) in enumerate(values):
            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)
            imgui.text(value)
            imgui.end_group()
            if index < 3:
                imgui.same_line((index + 1) * width)
        imgui.end_child()

        imgui.set_next_item_width(270.0)
        changed, self.research_filter = imgui.input_text_with_hint(
            "##arkui-filter",
            spec.filter_hint,
            self.research_filter,
        )
        imgui.same_line()
        imgui.set_next_item_width(160.0)
        view_changed, self.research_option = imgui.combo("##arkui-view", self.research_option, spec.options)
        if changed or view_changed:
            self._filter_arkui(spec)
        imgui.same_line()
        imgui.set_next_item_width(220.0)
        _, self.arkui_bundle = imgui.input_text_with_hint(
            "##arkui-bundle",
            "Optional bundle filter",
            self.arkui_bundle,
        )
        imgui.same_line()
        _, self.arkui_separate_windows = imgui.checkbox("Separate windows", self.arkui_separate_windows)
        imgui.same_line()
        _, self.arkui_include_fonts = imgui.checkbox("Fonts", self.arkui_include_fonts)
        imgui.same_line()
        _, self.arkui_live_refresh = imgui.checkbox("Live", self.arkui_live_refresh)
        imgui.same_line()
        imgui.begin_disabled(self.arkui_busy or not active)

        if self._primary_button(f"{fa.ICON_FA_SYNC}  Refresh", (96.0, 0.0)):
            self._load_arkui()

        imgui.end_disabled()

        if not active:
            imgui.text_colored(palette(self.dark)["error"], "Start this instance before inspecting ArkUI.")
        elif self.arkui_error:
            imgui.text_colored(palette(self.dark)["error"], self.arkui_error)
        elif self.arkui_busy:
            imgui.text_colored(palette(self.dark)["muted"], "Collecting the active ArkUI hierarchy...")
        elif snapshot is not None:
            imgui.text_colored(
                palette(self.dark)["muted"],
                f"Showing {len(self.arkui_filtered):,} of {len(snapshot.nodes):,} components captured at {snapshot.captured_at}",
            )

        table_height = max(230.0, imgui.get_content_region_avail().y - 250.0)
        if imgui.begin_table("arkui-results", 5, TABLE_FLAGS, (0.0, table_height)):
            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("COMPONENT", imgui.TableColumnFlags_.width_stretch, 250.0)
            imgui.table_setup_column("ID", imgui.TableColumnFlags_.width_stretch, 220.0)
            imgui.table_setup_column("TEXT", imgui.TableColumnFlags_.width_stretch, 260.0)
            imgui.table_setup_column("BOUNDS", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 100.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.arkui_filtered))
            while clipper.step():
                for index in range(clipper.display_start, clipper.display_end):
                    node = self.arkui_filtered[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    label = f"{'  ' * min(node.depth, 12)}{node.node_type}##arkui-{node.key}"
                    if imgui.selectable(
                        label,
                        selected is not None and selected.key == node.key,
                        imgui.SelectableFlags_.span_all_columns,
                    )[0]:
                        self.arkui_selected = node
                        selected = node
                        self.arkui_edit_key = node.key
                        self.arkui_input_text = node.text
                    imgui.table_next_column(); imgui.text(node.component_id or "-")
                    imgui.table_next_column(); imgui.text(one_line(node.text or node.description or "-", 80))
                    imgui.table_next_column(); imgui.text(node.bounds.text if node.bounds is not None else "-")
                    imgui.table_next_column(); imgui.text(node.state)
            imgui.end_table()

        selected = self.arkui_selected
        imgui.begin_child("arkui-details", (0.0, 120.0), imgui.ChildFlags_.borders)
        if selected is None:
            self._empty_state("No component selected", "Select a hierarchy node to inspect its properties and actions.")
        else:
            imgui.text(f"{selected.node_type}  |  {selected.component_id or 'No component ID'}")
            imgui.text_colored(
                palette(self.dark)["muted"],
                f"Bundle: {selected.bundle or '-'}  |  Window: {selected.window_id or '-'}  |  Bounds: {selected.bounds.text if selected.bounds else '-'}",
            )
            details = json.dumps(selected.attributes, indent=2, ensure_ascii=False, default=str)
            imgui.input_text_multiline(
                "##arkui-attributes",
                details,
                (-1.0, 58.0),
                imgui.InputTextFlags_.read_only,
            )
        imgui.end_child()

        imgui.begin_disabled(selected is None or self.arkui_busy or not active)
        if imgui.button(f"{fa.ICON_FA_MOUSE_POINTER}  Click", (84.0, 30.0)) and selected is not None:
            self._run_arkui_action(selected, "click")
        imgui.same_line()
        if imgui.button("Double Click", (100.0, 30.0)) and selected is not None:
            self._run_arkui_action(selected, "double-click")
        imgui.same_line()
        if imgui.button("Long Click", (92.0, 30.0)) and selected is not None:
            self._run_arkui_action(selected, "long-click")
        imgui.same_line()
        if imgui.button(f"{fa.ICON_FA_CAMERA}  Capture", (92.0, 30.0)):
            destination = self.root / "runtime" / "gui" / "captures" / f"arkui-{datetime.now():%Y%m%d-%H%M%S}.png"
            self.file_dialog = pfd.save_file("Save highlighted ArkUI component", str(destination))
            self.file_dialog_target = ("arkui-capture", "save")
        imgui.end_disabled()

        imgui.begin_disabled(selected is None or self.arkui_busy or not active)
        imgui.set_next_item_width(280.0)
        _, self.arkui_input_text = imgui.input_text_with_hint(
            "##arkui-input-text",
            "Editable text value",
            self.arkui_input_text,
        )
        imgui.same_line()
        editable_text = selected is not None and selected.node_type in {"TextInput", "TextArea", "Search"}
        imgui.begin_disabled(not editable_text)
        if imgui.button("Apply Text", (88.0, 30.0)) and selected is not None:
            self._set_arkui_property(selected, "text", self.arkui_input_text)
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(selected is None or not selected.checkable)
        if imgui.button("Toggle Checked", (112.0, 30.0)) and selected is not None:
            self._set_arkui_property(selected, "checked", str(not selected.checked))
        imgui.end_disabled()
        imgui.same_line()
        if imgui.button("Focus", (68.0, 30.0)) and selected is not None:
            self._set_arkui_property(selected, "focused", "true")
        imgui.same_line()
        if imgui.button("Toggle Selected", (118.0, 30.0)) and selected is not None:
            self._set_arkui_property(selected, "selected", str(not selected.selected))
        imgui.end_disabled()
        imgui.same_line(self._right_x(190.0))
        imgui.begin_disabled(snapshot is None or self.arkui_busy)
        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export JSON", (110.0, 30.0)):
            destination = self.root / "runtime" / "gui" / "exports" / f"arkui-{datetime.now():%Y%m%d-%H%M%S}.json"
            self.file_dialog = pfd.save_file("Export ArkUI hierarchy", str(destination))
            self.file_dialog_target = ("arkui-export", "save")
        imgui.end_disabled()
        imgui.same_line()
        if imgui.button("Close", (72.0, 30.0)):
            self._close_modal()
        imgui.end_popup()

    def _load_arkui(self) -> None:
        if self.arkui_busy:
            return
        self.arkui_busy = True
        self.arkui_error = ""

        def worker() -> None:
            try:
                snapshot = self.backend.inspect_arkui(
                    self.arkui_bundle,
                    self.arkui_include_fonts,
                    self.arkui_separate_windows,
                )
                self.events.put(("arkui", (True, snapshot)))
            except Exception as error:
                self.events.put(("arkui", (False, str(error))))

        threading.Thread(target=worker, name="arkui-inspector", daemon=True).start()

    def _complete_arkui(self, success: bool, payload: Any) -> None:
        self.arkui_busy = False
        self.arkui_next_refresh = time.monotonic() + (1.5 if success else 4.0)
        if not success:
            self.arkui_error = str(payload)
            return
        selected_key = self.arkui_selected.key if self.arkui_selected is not None else ""
        self.arkui_snapshot = payload
        self._filter_arkui(RESEARCH_TOOL_BY_KEY["arkui"])
        self.arkui_selected = next(
            (node for node in self.arkui_filtered if node.key == selected_key),
            self.arkui_filtered[0] if self.arkui_filtered else None,
        )
        if self.arkui_selected is not None and self.arkui_edit_key != self.arkui_selected.key:
            self.arkui_edit_key = self.arkui_selected.key
            self.arkui_input_text = self.arkui_selected.text

    def _poll_arkui_live(self) -> None:
        if not self.arkui_live_refresh or self.arkui_busy or time.monotonic() < self.arkui_next_refresh:
            return
        payload = self.modal_payload
        if (
            self.modal_name != "Research Tool"
            or not isinstance(payload, tuple)
            or not payload
            or not isinstance(payload[0], ResearchToolSpec)
            or payload[0].key != "arkui"
        ):
            return
        self._load_arkui()

    def _filter_arkui(self, spec: ResearchToolSpec) -> None:
        if self.arkui_snapshot is None:
            self.arkui_filtered = ()
            self.arkui_selected = None
            return
        view = spec.options[self.research_option]
        self.arkui_filtered = tuple(
            node for node in self.arkui_snapshot.nodes if node.matches(self.research_filter, view)
        )
        if self.arkui_selected not in self.arkui_filtered:
            self.arkui_selected = self.arkui_filtered[0] if self.arkui_filtered else None

    def _run_arkui_action(self, node: ArkUiNode, action: str, text: str = "") -> None:
        if self.arkui_busy:
            return
        self.arkui_busy = True
        self.arkui_error = ""

        def worker() -> None:
            try:
                self.backend.perform_arkui_action(node, action, text)
                self.events.put(("arkui-action", (True, f"ArkUI {action} completed")))
            except Exception as error:
                self.events.put(("arkui-action", (False, str(error))))

        threading.Thread(target=worker, name="arkui-action", daemon=True).start()

    def _set_arkui_property(self, node: ArkUiNode, name: str, value: str) -> None:
        if self.arkui_busy:
            return
        self.arkui_busy = True
        self.arkui_error = ""

        def worker() -> None:
            try:
                self.backend.set_arkui_property(node, name, value)
                self.events.put(("arkui-action", (True, f"ArkUI {name} updated")))
            except Exception as error:
                self.events.put(("arkui-action", (False, str(error))))

        threading.Thread(target=worker, name="arkui-property", daemon=True).start()

    def _complete_arkui_action(self, success: bool, message: str) -> None:
        self.arkui_busy = False
        if not success:
            self.arkui_error = message
            self._toast(f"ArkUI action failed: {message}", "error")
            return
        self._toast(message, "success")
        self._load_arkui()

    def _capture_arkui(self, destination: Path) -> None:
        selected = self.arkui_selected
        if selected is None or self.arkui_busy:
            return
        self.arkui_busy = True

        def worker() -> None:
            try:
                path = self.backend.capture_arkui_node(selected, destination)
                self.events.put(("arkui-action", (True, f"Highlighted component saved to {path}")))
            except Exception as error:
                self.events.put(("arkui-action", (False, str(error))))

        threading.Thread(target=worker, name="arkui-capture", daemon=True).start()

    def _export_arkui(self, destination: Path) -> None:
        if self.arkui_snapshot is None:
            return
        try:
            path = self.backend.export_arkui(destination, self.arkui_snapshot)
            self._toast(f"ArkUI hierarchy exported to {path}", "success")
        except (OSError, RuntimeError) as error:
            self._toast(f"Unable to export ArkUI hierarchy: {error}", "error")


    def _render_snapshots_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1060.0, 700.0)):

            return

        active = self._is_active(instance)
        selected = self.snapshot_selected

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Restore qcow2 disk state and reopen the foreground HarmonyOS application.",

        )
        imgui.begin_child(

            "snapshot-summary",
            (0.0, 70.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("SNAPSHOTS", str(len(self.snapshots))),
            ("SELECTED", selected.name if selected is not None else "None"),
            ("RUNTIME", "Running" if active else "Stopped"),

        )
        width = max(170.0, imgui.get_content_region_avail().x / 4.0)

        for index, (label, value) in enumerate(values):

            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)
            imgui.text(value)
            imgui.end_group()

            if index < 3:

                imgui.same_line((index + 1) * width)

        imgui.end_child()
        imgui.begin_disabled(self.snapshot_busy or not active)
        imgui.set_next_item_width(250.0)
        _, self.snapshot_name = imgui.input_text_with_hint(

            "##snapshot-name",
            "Snapshot name",
            self.snapshot_name,

        )
        imgui.same_line()
        imgui.set_next_item_width(-260.0)
        _, self.snapshot_description = imgui.input_text_with_hint(

            "##snapshot-description",
            "Description",
            self.snapshot_description,

        )
        imgui.same_line()

        if self._primary_button(f"{fa.ICON_FA_PLUS}  Create", (92.0, 0.0)):

            self._run_snapshot_operation("create", instance)

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (94.0, 0.0)):

            self._run_snapshot_operation("refresh", instance)

        imgui.end_disabled()
        changed, self.research_filter = imgui.input_text_with_hint(

            "##snapshot-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.same_line()
        imgui.set_next_item_width(160.0)
        option_changed, self.research_option = imgui.combo(

            "##snapshot-state",
            self.research_option,
            spec.options,

        )

        if changed or option_changed:

            self._filter_snapshots(spec)

        if not active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before managing snapshots.",

            )

        elif self.snapshot_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(self.snapshot_error, 170),

            )

        elif self.snapshot_busy:

            imgui.text_colored(

                palette(self.dark)["muted"],
                self.snapshot_operation,

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.snapshots_filtered)} of {len(self.snapshots)} snapshots",

            )

        if imgui.begin_table("snapshots", 5, TABLE_FLAGS, (0.0, -58.0)):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 220.0)
            imgui.table_setup_column("CREATED", imgui.TableColumnFlags_.width_fixed, 190.0)
            imgui.table_setup_column("SIZE", imgui.TableColumnFlags_.width_fixed, 100.0)
            imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 90.0)
            imgui.table_setup_column("DESCRIPTION", imgui.TableColumnFlags_.width_stretch, 300.0)
            imgui.table_headers_row()

            for index, snapshot in enumerate(self.snapshots_filtered):

                imgui.table_next_row()
                imgui.table_next_column()
                is_selected = selected is not None and snapshot.tag == selected.tag
                clicked, _ = imgui.selectable(

                    f"{snapshot.name}##snapshot-{index}",
                    is_selected,
                    imgui.SelectableFlags_.span_all_columns,
                    ImVec2(0.0, 24.0),

                )

                if clicked:

                    self.snapshot_selected = snapshot
                    self.snapshot_confirmation = ""

                imgui.table_next_column()
                imgui.text(snapshot.created_at)
                imgui.table_next_column()
                imgui.text(snapshot.size)
                imgui.table_next_column()
                imgui.text(snapshot.state)
                imgui.table_next_column()
                imgui.text(snapshot.description or "-")

                if imgui.is_item_hovered() and snapshot.description:

                    imgui.set_tooltip(snapshot.description)

            imgui.end_table()

        selected = self.snapshot_selected
        imgui.begin_disabled(self.snapshot_busy or not active or selected is None)
        restore_key = f"restore:{selected.tag}" if selected is not None else ""
        restore_label = (

            "Confirm Restore"
            if self.snapshot_confirmation == restore_key
            else f"{fa.ICON_FA_UNDO}  Restore"

        )

        if self._primary_button(restore_label, (126.0, 30.0)) and selected is not None:

            if self.snapshot_confirmation == restore_key:

                self.snapshot_confirmation = ""
                self._run_snapshot_operation("restore", instance, selected)

            else:

                self.snapshot_confirmation = restore_key

        imgui.same_line()
        delete_key = f"delete:{selected.tag}" if selected is not None else ""
        delete_label = (

            "Confirm Delete"
            if self.snapshot_confirmation == delete_key
            else f"{fa.ICON_FA_TRASH}  Delete"

        )

        if imgui.button(delete_label, (118.0, 30.0)) and selected is not None:

            if self.snapshot_confirmation == delete_key:

                self.snapshot_confirmation = ""
                self._run_snapshot_operation("delete", instance, selected)

            else:

                self.snapshot_confirmation = delete_key

        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _filter_snapshots(self, spec: ResearchToolSpec,) -> None:

        state = spec.options[self.research_option]
        self.snapshots_filtered = tuple(

            snapshot
            for snapshot in self.snapshots
            if snapshot.matches(self.research_filter, state)

        )

        if self.snapshot_selected not in self.snapshots_filtered:

            self.snapshot_selected = None
            self.snapshot_confirmation = ""

    def _run_snapshot_operation(

        self,
        action: str,
        instance: InstanceRecord,
        snapshot: SnapshotEntry | None = None,

    ) -> None:

        if self.snapshot_busy:

            return

        if action == "create" and not self.snapshot_name.strip():

            self.snapshot_error = "Snapshot name is required"

            return

        self.snapshot_busy = True
        self.snapshot_error = ""
        labels = {

            "refresh": "Loading snapshots...",
            "create": "Creating snapshot...",
            "restore": "Restoring snapshot...",
            "delete": "Deleting snapshot...",

        }
        self.snapshot_operation = labels[action]
        name = self.snapshot_name
        description = self.snapshot_description

        def worker() -> None:

            try:

                if action == "create":

                    self.backend.create_snapshot(instance.id, name, description)

                elif action == "restore" and snapshot is not None:

                    self.backend.restore_snapshot(instance.id, snapshot)

                elif action == "delete" and snapshot is not None:

                    self.backend.delete_snapshot(instance.id, snapshot)

                snapshots = self.backend.snapshots(instance.id)
                self.events.put(("snapshots", (True, action, snapshots)))

            except Exception as error:

                self.events.put(("snapshots", (False, action, str(error))))

        threading.Thread(

            target=worker,
            name=f"snapshot-{action}",
            daemon=True,

        ).start()

    def _complete_snapshot_operation(self, success: bool, action: str, payload: Any,) -> None:

        self.snapshot_busy = False
        self.snapshot_operation = ""

        if not success:

            self.snapshot_error = str(payload)
            self._toast(f"Snapshot operation failed: {payload}", "error")

            return

        selected_tag = self.snapshot_selected.tag if self.snapshot_selected is not None else ""
        self.snapshots = tuple(payload)
        self._filter_snapshots(RESEARCH_TOOL_BY_KEY["snapshots"])
        self.snapshot_selected = next(

            (

                item
                for item in self.snapshots_filtered
                if item.tag == selected_tag

            ),
            self.snapshots_filtered[0] if self.snapshots_filtered else None,

        )
        self.snapshot_confirmation = ""
        self._request_status(force=True)

        if action == "create":

            self.snapshot_name = ""
            self.snapshot_description = ""
            self._toast("Snapshot created", "success")

        elif action == "restore":

            self._toast("Snapshot restored", "success")

        elif action == "delete":

            self._toast("Snapshot deleted", "success")

    def _render_input_recording_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1120.0, 720.0)):

            return

        active = self._is_active(instance)
        snapshot = self.input_recording
        input_active = snapshot.state in {"Starting", "Running", "Stopping"}
        video = self.screen_recording
        video_active = video.state in {"Starting", "Recording", "Stopping"}

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Record the QEMU display, capture guest input and replay supported actions.",

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 5
        imgui.begin_child(

            "input-recording-summary",
            (0.0, 126.0 if summary_columns == 2 else 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("VIDEO", video.state),
            ("DURATION", f"{video.elapsed:.1f} s  |  {video.fps} FPS"),
            ("VIDEO SIZE", format_bytes(video.size)),
            ("INPUT", f"{snapshot.state}  |  {len(snapshot.events):,} events"),

        )

        if imgui.begin_table("input-recording-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)

                if label in {"VIDEO", "INPUT"}:

                    self._status_text(value)

                else:

                    imgui.text(value)

            imgui.end_table()

        imgui.end_child()
        imgui.begin_disabled(not active or self.screen_recording_busy)

        if not video_active:

            if self._primary_button(f"{fa.ICON_FA_VIDEO}  Start Video", (126.0, 0.0)):

                self._start_screen_recording()

        elif imgui.button(f"{fa.ICON_FA_STOP}  Stop Video", (116.0, 0.0)):

            self._stop_screen_recording()

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(video_active or video.path is None or self.screen_recording_busy)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export MP4", (116.0, 0.0)):

            destination = (

                Path.home()
                / "Downloads"
                / f"harmony-screen-{datetime.now():%Y%m%d-%H%M%S}.mp4"

            )
            self.file_dialog = pfd.save_file(

                "Export HarmonyOS screen recording",
                str(destination),

            )
            self.file_dialog_target = ("screen-recording", "export")

        imgui.end_disabled()
        imgui.same_line()

        if video.error or self.screen_recording_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                video.error or self.screen_recording_error,

            )

        elif video.path is not None:

            imgui.text_colored(palette(self.dark)["muted"], str(video.path))

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Video is encoded as H.264 MP4 from the QEMU window.",

            )

        imgui.separator()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.filter_label.upper())
        imgui.set_next_item_width(300.0)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##input-event-filter",
            "Filter action, coordinates or target",
            self.research_filter,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], spec.option_label.upper())
        imgui.set_next_item_width(180.0)
        mode_changed, self.research_option = imgui.combo(

            "##input-recording-mode",
            self.research_option,
            spec.options,

        )
        imgui.end_group()

        if changed or mode_changed:

            self._filter_input_events(spec)

        imgui.same_line()

        if not input_active:

            if self._primary_button(

                f"{fa.ICON_FA_CIRCLE}  Start Input",
                (118.0, 0.0),
                disabled=not active or self.input_operation_busy,

            ):

                self._start_input_recording()

        elif imgui.button(f"{fa.ICON_FA_STOP}  Stop Input", (104.0, 0.0)):

            self._stop_input_recording()

        imgui.same_line()
        imgui.begin_disabled(not active or input_active or self.input_operation_busy)

        if imgui.button(f"{fa.ICON_FA_CAMERA}  Capture", (94.0, 0.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "captures"
                / f"screen-{datetime.now():%Y%m%d-%H%M%S}.png"

            )
            self.file_dialog = pfd.save_file(

                "Save HarmonyOS screen capture",
                str(destination),

            )
            self.file_dialog_target = ("screen-capture", "save")

        imgui.end_disabled()

        if not active and not input_active:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before recording input.",

            )

        elif snapshot.error or self.input_error:

            imgui.text_colored(

                palette(self.dark)["error"],
                snapshot.error or self.input_error,

            )

        elif input_active:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Interact with the guest and press Stop to load the recorded operations.",

            )

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Showing {len(self.input_events_filtered):,} of {len(snapshot.events):,} recorded operations",

            )

        table_height = max(250.0, imgui.get_content_region_avail().y - 112.0)

        if imgui.begin_table(

            "input-recording-results",
            6,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column("ORDER", imgui.TableColumnFlags_.width_fixed, 86.0)
            imgui.table_setup_column("TYPE", imgui.TableColumnFlags_.width_fixed, 88.0)
            imgui.table_setup_column("ACTION", imgui.TableColumnFlags_.width_fixed, 112.0)
            imgui.table_setup_column("COORDINATES", imgui.TableColumnFlags_.width_fixed, 180.0)
            imgui.table_setup_column("DURATION", imgui.TableColumnFlags_.width_fixed, 92.0)
            imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_stretch, 260.0)
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(self.input_events_filtered))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    event = self.input_events_filtered[index]
                    selected = self.input_event_selected == event
                    imgui.table_next_row()
                    imgui.table_next_column()

                    if imgui.selectable(

                        f"#{event.sequence:05d}##input-event-{event.sequence}",
                        selected,
                        imgui.SelectableFlags_.span_all_columns,

                    )[0]:

                        self.input_event_selected = event

                    imgui.table_next_column()
                    imgui.text(event.kind)
                    imgui.table_next_column()
                    imgui.text(event.action)
                    imgui.table_next_column()
                    imgui.text(event.coordinates)
                    imgui.table_next_column()
                    imgui.text(f"{event.duration_ms:.1f} ms")
                    imgui.table_next_column()
                    imgui.text(event.state)

            imgui.end_table()

        selected = self.input_event_selected
        imgui.begin_disabled(self.input_operation_busy or not self.input_events_filtered or input_active)

        if imgui.button(f"{fa.ICON_FA_RETWEET}  Replay Filtered", (126.0, 30.0)):

            self._replay_input_events(list(self.input_events_filtered))

        imgui.same_line()
        imgui.begin_disabled(selected is None)

        if imgui.button(f"{fa.ICON_FA_PLAY}  Replay Selected", (126.0, 30.0)) and selected is not None:

            self._replay_input_events([selected])

        imgui.end_disabled()
        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(input_active or self.input_operation_busy)

        if imgui.button("Clear", (64.0, 30.0)):

            self.backend.clear_input_recording()
            self.input_event_selected = None
            self._mark_input_recording_dirty()

        imgui.end_disabled()
        imgui.same_line(self._right_x(184.0))
        imgui.begin_disabled(not snapshot.events or input_active or self.input_operation_busy)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export JSON", (108.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"input-{datetime.now():%Y%m%d-%H%M%S}.json"

            )
            self.file_dialog = pfd.save_file(

                "Export input recording",
                str(destination),

            )
            self.file_dialog_target = ("input-recording", "export")

        imgui.end_disabled()
        imgui.same_line()

        if imgui.button("Close", (72.0, 30.0)):

            if input_active:

                self._stop_input_recording()

            if video_active:

                self._stop_screen_recording()

            self._close_modal()

        imgui.end_popup()

    def _start_input_recording(self,) -> None:

        try:

            self.input_error = ""
            self.input_event_selected = None
            self.backend.start_input_recording(self._mark_input_recording_dirty)
            self._mark_input_recording_dirty()

        except (OSError, RuntimeError) as error:

            self.input_error = str(error)

    def _stop_input_recording(self,) -> None:

        if self.input_operation_busy:

            return

        self.input_operation_busy = True

        def worker() -> None:

            try:

                self.backend.stop_input_recording()
                self.events.put(("input-operation", (True, "Recording stopped", None)))

            except Exception as error:

                self.events.put(

                    (

                        "input-operation",
                        (False, "Unable to stop recording", str(error)),

                    )

                )

        threading.Thread(

            target=worker,
            name="stop-input-recording",
            daemon=True,

        ).start()

    def _replay_input_events(self, events: list[InputEvent],) -> None:

        if self.input_operation_busy:

            return

        self.input_operation_busy = True

        def worker() -> None:

            try:

                count = self.backend.replay_input_events(events)
                self.events.put(

                    (

                        "input-operation",
                        (True, f"Replayed {count} input events", count),

                    )

                )

            except Exception as error:

                self.events.put(

                    (

                        "input-operation",
                        (False, "Unable to replay input", str(error)),

                    )

                )

        threading.Thread(

            target=worker,
            name="replay-input-recording",
            daemon=True,

        ).start()

    def _capture_screen(self, destination: Path,) -> None:

        if self.input_operation_busy:

            return

        self.input_operation_busy = True

        def worker() -> None:

            try:

                path = self.backend.capture_screen(destination)
                self.events.put(

                    (

                        "input-operation",
                        (True, f"Screen captured to {path}", path),

                    )

                )

            except Exception as error:

                self.events.put(

                    (

                        "input-operation",
                        (False, "Unable to capture screen", str(error)),

                    )

                )

        threading.Thread(

            target=worker,
            name="capture-harmony-screen",
            daemon=True,

        ).start()

    def _complete_input_operation(self, success: bool, message: str, payload: Any,) -> None:

        self.input_operation_busy = False
        self.input_error = "" if success else str(payload)
        self._mark_input_recording_dirty()
        self._toast(

            message if success else f"{message}: {payload}",
            "success" if success else "error",

        )

    def _filter_input_events(self, spec: ResearchToolSpec,) -> None:

        mode = spec.options[self.research_option]
        self.input_events_filtered = tuple(

            event
            for event in self.input_recording.events
            if event.matches(self.research_filter, mode)

        )

        if self.input_event_selected not in self.input_events_filtered:

            self.input_event_selected = None

    def _mark_input_recording_dirty(self,) -> None:

        self.input_recording_dirty = True

    def _refresh_input_recording(self,) -> None:

        now = time.monotonic()

        if not self.input_recording_dirty or now - self.input_recording_refreshed_at < 0.1:

            return

        self.input_recording_dirty = False
        self.input_recording = self.backend.input_recording_snapshot()
        self.input_recording_refreshed_at = now
        self._filter_input_events(RESEARCH_TOOL_BY_KEY["recording"])

    def _export_input_recording(self, destination: Path,) -> None:

        try:

            result = self.backend.export_input_recording(

                destination,
                list(self.input_recording.events),

            )
            self._toast(f"Input recording exported to {result}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export input recording: {error}", "error")

    def _start_screen_recording(self,) -> None:

        if self.screen_recording_busy:

            return

        try:
            self.screen_recording_error = ""
            self.backend.start_screen_recording(self._mark_screen_recording_dirty)
            self._mark_screen_recording_dirty()
            self._toast("Screen recording started", "success")

        except (OSError, RuntimeError) as error:
            self.screen_recording_error = str(error)
            self._toast(f"Unable to start screen recording: {error}", "error")

    def _stop_screen_recording(self,) -> None:

        if self.screen_recording_busy:

            return

        self.screen_recording_busy = True

        def worker() -> None:

            try:
                path = self.backend.stop_screen_recording()
                self.events.put(

                    (

                        "screen-recording",
                        (True, "Screen recording stopped", path),

                    )

                )

            except Exception as error:
                self.events.put(

                    (

                        "screen-recording",
                        (False, "Unable to stop screen recording", str(error)),

                    )

                )

        threading.Thread(

            target=worker,
            name="stop-screen-recording",
            daemon=True,

        ).start()

    def _complete_screen_recording(self, success: bool, message: str, payload: Any,) -> None:

        self.screen_recording_busy = False
        self.screen_recording_error = "" if success else str(payload)
        self._mark_screen_recording_dirty()
        detail = f"{message}: {payload}" if payload else message
        self._toast(detail, "success" if success else "error")

    def _mark_screen_recording_dirty(self,) -> None:

        self.screen_recording_dirty = True

    def _refresh_screen_recording(self,) -> None:

        now = time.monotonic()
        active = self.screen_recording.state in {"Starting", "Recording", "Stopping"}

        if not self.screen_recording_dirty and not active:

            return

        if now - self.screen_recording_refreshed_at < 0.2:

            return

        self.screen_recording_dirty = False
        self.screen_recording = self.backend.screen_recording_snapshot()
        self.screen_recording_refreshed_at = now

    def _export_screen_recording(self, destination: Path,) -> None:

        try:
            result = self.backend.export_screen_recording(destination)
            self._toast(f"Screen recording exported to {result}", "success")

        except (OSError, RuntimeError) as error:
            self._toast(f"Unable to export screen recording: {error}", "error")

    def _render_provisioning_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1120.0, 720.0)):

            return

        active = self._is_active(instance)
        profile = (

            self.provisioning_profiles[self.provisioning_selected]
            if 0 <= self.provisioning_selected < len(self.provisioning_profiles)
            else None

        )

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Save and apply repeatable guest locale, network, ArkWeb and wallpaper configuration.",

        )
        imgui.begin_child(

            "provision-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROFILES", str(len(self.provisioning_profiles))),
            ("DISPLAY", f"{TELEPORT_RESOLUTION} fixed"),
            ("RUNTIME", "Running" if active else "Stopped"),

        )
        summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

        if imgui.begin_table("provision-summary-values", summary_columns):

            for index, (label, value) in enumerate(values):

                if index % summary_columns == 0:

                    imgui.table_next_row()

                imgui.table_set_column_index(index % summary_columns)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()

        left_width = 250.0
        imgui.begin_child(

            "provision-profile-list",
            (left_width, -52.0),
            imgui.ChildFlags_.borders,

        )
        imgui.text("Profiles")
        imgui.same_line(self._right_x(58.0))

        if imgui.button(f"{fa.ICON_FA_PLUS}  New", (58.0, 0.0)):

            self.provisioning_selected = -1
            self._new_provisioning_form()

        imgui.separator()
        _, self.research_filter = imgui.input_text_with_hint(

            "##provision-filter",
            "Filter profiles",
            self.research_filter,

        )
        query = self.research_filter.strip().casefold()

        for index, item in enumerate(self.provisioning_profiles):

            searchable = f"{item.name} {item.language} {item.locale} {item.timezone}".casefold()

            if query and query not in searchable:

                continue

            if imgui.selectable(

                f"{item.name}##profile-{item.id}",
                index == self.provisioning_selected,

            )[0]:

                self._select_provisioning_profile(index)

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"{item.language}  |  {item.state}",

            )

        imgui.end_child()
        imgui.same_line()
        imgui.begin_child(

            "provision-editor",
            (0.0, -52.0),
            imgui.ChildFlags_.borders,

        )
        imgui.text("Profile configuration")
        imgui.separator()
        form = self.provisioning_form
        imgui.begin_disabled(self.provisioning_busy)
        imgui.text_colored(palette(self.dark)["muted"], "NAME")
        imgui.set_next_item_width(-1.0)
        _, form["name"] = imgui.input_text(

            "##provision-name",
            str(form.get("name", "")),

        )

        field_width = max(190.0, (imgui.get_content_region_avail().x - 24.0) / 3.0)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "LANGUAGE")
        imgui.set_next_item_width(field_width)
        _, form["language"] = imgui.input_text(

            "##provision-language",
            str(form.get("language", "en-Latn-US")),

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "LOCALE")
        imgui.set_next_item_width(field_width)
        _, form["locale"] = imgui.input_text(

            "##provision-locale",
            str(form.get("locale", "en-Latn-CN")),

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "TIMEZONE")
        imgui.set_next_item_width(-1.0)
        _, form["timezone"] = imgui.input_text(

            "##provision-timezone",
            str(form.get("timezone", "America/Sao_Paulo")),

        )
        imgui.end_group()

        _, form["restore_network"] = imgui.checkbox(

            "Restore default guest network route",
            bool(form.get("restore_network", True)),

        )
        _, form["ensure_arkweb"] = imgui.checkbox(

            "Verify and install ArkWebCore when missing",
            bool(form.get("ensure_arkweb", True)),

        )
        imgui.text_colored(palette(self.dark)["muted"], "WALLPAPERS")

        for key, label in (("wallpaper_home", "Home screen"), ("wallpaper_lock", "Lock screen")):

            imgui.set_next_item_width(-92.0)
            _, form[key] = imgui.input_text_with_hint(

                f"##{key}",
                label,
                str(form.get(key, "")),

            )
            imgui.same_line()

            if imgui.button(f"Browse##{key}", (80.0, 0.0)):

                self.file_dialog = pfd.open_file(

                    f"Select {label.lower()} wallpaper",
                    filters=["JPEG files", "*.jpg *.jpeg"],

                )
                self.file_dialog_target = ("provision-wallpaper", key)

        imgui.text_colored(

            palette(self.dark)["muted"],
            "Leave both wallpaper paths empty to preserve the current guest files.",

        )
        imgui.end_disabled()

        if self.provisioning_error:

            imgui.text_colored(palette(self.dark)["error"], self.provisioning_error)

        elif self.provisioning_progress:

            imgui.text_colored(palette(self.dark)["muted"], self.provisioning_progress)

        elif profile is not None and profile.last_applied:

            imgui.text_colored(

                palette(self.dark)["muted"],
                f"Last applied: {profile.last_applied}",

            )

        imgui.end_child()
        imgui.begin_disabled(self.provisioning_busy)

        if imgui.button(f"{fa.ICON_FA_SAVE}  Save", (84.0, 30.0)):

            self._save_provisioning_profile()

        imgui.same_line()
        imgui.begin_disabled(profile is None)

        if imgui.button(f"{fa.ICON_FA_TRASH}  Delete", (84.0, 30.0)) and profile is not None:

            self.backend.delete_provisioning_profile(profile.id)
            self._load_provisioning_profiles()

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(not active)

        if self._primary_button(

            f"{fa.ICON_FA_PLAY}  Apply Profile",
            (112.0, 30.0),

        ):

            self._apply_provisioning_profile()

        imgui.end_disabled()
        imgui.end_disabled()
        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _new_provisioning_form(self,) -> None:

        self.provisioning_form = {

            "id": "",
            "name": "",
            "language": "en-Latn-US",
            "locale": "en-Latn-CN",
            "timezone": "America/Sao_Paulo",
            "restore_network": True,
            "ensure_arkweb": True,
            "wallpaper_home": "",
            "wallpaper_lock": "",

        }
        self.provisioning_error = ""
        self.provisioning_progress = ""

    def _load_provisioning_profiles(self,) -> None:

        self.provisioning_profiles = self.backend.provisioning_profiles()

        if self.provisioning_profiles:

            self._select_provisioning_profile(0)

        else:

            self.provisioning_selected = -1
            self._new_provisioning_form()

    def _select_provisioning_profile(self, index: int,) -> None:

        self.provisioning_selected = index
        profile = self.provisioning_profiles[index]
        self.provisioning_form = asdict(profile)
        self.provisioning_error = ""
        self.provisioning_progress = ""

    def _profile_from_form(self,) -> ProvisioningProfile:

        form = self.provisioning_form

        return ProvisioningProfile(

            id=str(form.get("id", "")),
            name=str(form.get("name", "")).strip(),
            language=str(form.get("language", "")).strip(),
            locale=str(form.get("locale", "")).strip(),
            timezone=str(form.get("timezone", "")).strip(),
            restore_network=bool(form.get("restore_network", True)),
            ensure_arkweb=bool(form.get("ensure_arkweb", True)),
            wallpaper_home=str(form.get("wallpaper_home", "")).strip(),
            wallpaper_lock=str(form.get("wallpaper_lock", "")).strip(),
            created_at=str(form.get("created_at", "")),
            last_applied=str(form.get("last_applied", "")),

        )

    def _save_provisioning_profile(self,) -> ProvisioningProfile | None:

        try:

            saved = self.backend.save_provisioning_profile(self._profile_from_form())
            self.provisioning_profiles = self.backend.provisioning_profiles()
            self.provisioning_selected = next(

                index
                for index, item in enumerate(self.provisioning_profiles)
                if item.id == saved.id

            )
            self._select_provisioning_profile(self.provisioning_selected)
            self._toast("Provisioning profile saved", "success")

            return saved

        except (OSError, ValueError) as error:

            self.provisioning_error = str(error)

            return None

    def _apply_provisioning_profile(self,) -> None:

        if self.provisioning_busy:

            return

        profile = self._save_provisioning_profile()

        if profile is None:

            return

        self.provisioning_busy = True
        self.provisioning_error = ""
        self.provisioning_progress = "Applying profile..."

        def worker() -> None:

            try:

                result = self.backend.apply_provisioning_profile(

                    profile,
                    lambda message: self.events.put(("provision-progress", message)),

                )
                self.events.put(("provision-complete", (True, result)))

            except Exception as error:

                self.events.put(("provision-complete", (False, str(error))))

        threading.Thread(

            target=worker,
            name="apply-provisioning-profile",
            daemon=True,

        ).start()

    def _complete_provisioning(self, success: bool, payload: Any,) -> None:

        self.provisioning_busy = False

        if not success:

            self.provisioning_error = str(payload)
            self._toast(f"Unable to apply provisioning profile: {payload}", "error")

            return

        result: ProvisioningResult = payload
        self._load_provisioning_profiles()
        self.provisioning_progress = "Profile applied"
        message = "Provisioning profile applied"

        if result.restart_required:

            message += "; restart the guest to publish locale changes"

        self._toast(message, "success", 7.0)

    def _render_research_workspace_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1160.0, 740.0)):

            return

        session = self._current_workspace_session()
        session_artifacts = tuple(

            artifact
            for artifact in self.workspace_snapshot.artifacts
            if session is not None and artifact.session_id == session.id

        )
        total_size = sum(artifact.size for artifact in session_artifacts)

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Keep copied research artifacts and notes together in persistent local sessions.",

        )
        imgui.begin_child(

            "workspace-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("SESSIONS", str(len(self.workspace_snapshot.sessions))),
            ("ARTIFACTS", str(len(session_artifacts))),
            ("USED SPACE", format_bytes(total_size)),

        )

        if imgui.begin_table("workspace-summary-values", 4):

            imgui.table_next_row()

            for index, (label, value) in enumerate(values):

                imgui.table_set_column_index(index)
                imgui.text_colored(palette(self.dark)["muted"], label)
                imgui.text(value)

            imgui.end_table()

        imgui.end_child()

        left_width = 258.0
        imgui.begin_child(

            "workspace-sessions",
            (left_width, -48.0),
            imgui.ChildFlags_.borders,

        )
        imgui.text("Research sessions")
        imgui.same_line(self._right_x(64.0))

        if imgui.button(f"{fa.ICON_FA_PLUS}  New", (64.0, 0.0)):

            self.workspace_mode = "new-session"
            self.workspace_form = {

                "name": "",
                "description": "",
                "tags": "",

            }
            self.workspace_error = ""

        imgui.separator()

        for index, item in enumerate(self.workspace_snapshot.sessions):

            selected = index == self.workspace_session_index

            if imgui.selectable(

                f"{item.name}##workspace-session-{item.id}",
                selected,

            )[0]:

                self.workspace_session_index = index
                self.workspace_selected = None
                self.workspace_mode = ""
                self.workspace_error = ""
                self._filter_workspace_artifacts(spec)

            imgui.text_colored(

                palette(self.dark)["muted"],
                timestamp(item.updated_at),

            )

        if not self.workspace_snapshot.sessions:

            imgui.text_colored(palette(self.dark)["muted"], "No sessions yet")

        if session is not None:

            imgui.separator()

            if session.description:

                imgui.text_wrapped(session.description)

            if session.tags:

                imgui.text_colored(palette(self.dark)["muted"], session.tags)

        imgui.end_child()
        imgui.same_line()

        imgui.begin_child(

            "workspace-artifacts",
            (0.0, -48.0),
            imgui.ChildFlags_.borders,

        )

        if self.workspace_mode == "new-session":

            self._render_workspace_session_form(instance)

        elif self.workspace_mode == "new-note":

            self._render_workspace_note_form()

        elif self.workspace_mode == "delete-session" and session is not None:

            imgui.text_colored(

                palette(self.dark)["error"],
                f"Delete {session.name} and all copied artifacts?",

            )

            if self._primary_button("Delete Session", (126.0, 30.0)):

                self._delete_workspace_session(session)

            imgui.same_line()

            if imgui.button("Cancel", (78.0, 30.0)):

                self.workspace_mode = ""

            imgui.separator()

        elif self.workspace_mode == "delete-artifact" and self.workspace_selected is not None:

            imgui.text_colored(

                palette(self.dark)["error"],
                f"Remove {self.workspace_selected.name} from this workspace?",

            )

            if self._primary_button("Remove Artifact", (132.0, 30.0)):

                self._delete_workspace_artifact(self.workspace_selected)

            imgui.same_line()

            if imgui.button("Cancel", (78.0, 30.0)):

                self.workspace_mode = ""

            imgui.separator()

        imgui.begin_disabled(session is None or self.workspace_busy)
        filter_width = max(220.0, imgui.get_content_region_avail().x - 520.0)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "ARTIFACT")
        imgui.set_next_item_width(filter_width)
        changed, self.research_filter = imgui.input_text_with_hint(

            "##workspace-filter",
            spec.filter_hint,
            self.research_filter,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "TYPE")
        imgui.set_next_item_width(150.0)
        kind_changed, self.research_option = imgui.combo(

            "##workspace-kind",
            self.research_option,
            spec.options,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "IMPORT TAGS")
        imgui.set_next_item_width(150.0)
        _, self.workspace_import_tags = imgui.input_text_with_hint(

            "##workspace-import-tags",
            "Optional tags",
            self.workspace_import_tags,

        )
        imgui.end_group()

        if changed or kind_changed:

            self._filter_workspace_artifacts(spec)

        imgui.same_line()
        imgui.begin_group()
        imgui.text(" ")

        if imgui.button(f"{fa.ICON_FA_PLUS}  Import", (88.0, 0.0)):

            self.file_dialog = pfd.open_file("Import research artifact")
            self.file_dialog_target = ("workspace-import", "artifact")

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_PENCIL_ALT}  Note", (82.0, 0.0)):

            self.workspace_mode = "new-note"
            self.workspace_form = {

                "title": "",
                "content": "",
                "tags": "",

            }
            self.workspace_error = ""

        imgui.end_group()
        imgui.end_disabled()

        table_height = max(170.0, imgui.get_content_region_avail().y - 128.0)

        if imgui.begin_table(

            "workspace-results",
            len(spec.columns),
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            widths = (2.0, 0.8, 1.5, 0.7, 1.1, 1.0)

            for column, width in zip(spec.columns, widths):

                imgui.table_setup_column(

                    column,
                    imgui.TableColumnFlags_.width_stretch,
                    width,

                )

            imgui.table_headers_row()

            for artifact in self.workspace_artifacts:

                imgui.table_next_row()
                imgui.table_next_column()
                selected = (

                    self.workspace_selected is not None
                    and artifact.id == self.workspace_selected.id

                )

                if imgui.selectable(

                    f"{artifact.name}##workspace-{artifact.id}",
                    selected,
                    imgui.SelectableFlags_.span_all_columns,
                    ImVec2(0.0, 26.0),

                )[0]:

                    self.workspace_selected = artifact
                    self.workspace_mode = ""

                imgui.table_next_column()
                imgui.text(artifact.kind)
                imgui.table_next_column()
                imgui.text(one_line(artifact.source, 52))
                imgui.table_next_column()
                imgui.text(format_bytes(artifact.size))
                imgui.table_next_column()
                imgui.text(timestamp(artifact.created_at))
                imgui.table_next_column()
                imgui.text(one_line(artifact.tags, 36) or "-")

            imgui.end_table()

        selected = self.workspace_selected

        if selected is not None:

            imgui.text(selected.name)
            imgui.text_colored(

                palette(self.dark)["muted"],
                f"SHA-256  {selected.sha256}",

            )

        elif session is None:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Create a research session to begin.",

            )

        else:

            imgui.text_colored(palette(self.dark)["muted"], spec.empty_detail)

        imgui.begin_disabled(selected is None)

        if imgui.button("Open", (70.0, 28.0)) and selected is not None:

            self.backend.open_path(self.backend.research_artifact_path(selected))

        imgui.same_line()

        if imgui.button("Remove", (78.0, 28.0)):

            self.workspace_mode = "delete-artifact"

        imgui.end_disabled()
        imgui.same_line()
        imgui.begin_disabled(session is None)

        if imgui.button("Open Folder", (102.0, 28.0)) and session is not None:

            self.backend.open_path(self.backend.research_session_directory(session))

        imgui.same_line()

        if imgui.button("Export Index", (102.0, 28.0)) and session is not None:

            destination = (

                self.backend.research_session_directory(session)
                / f"{session.id}-index.json"

            )
            self.file_dialog = pfd.save_file(

                "Export research session index",
                str(destination),

            )
            self.file_dialog_target = ("workspace-manifest", "export")

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_TRASH}  Session", (92.0, 28.0)):

            self.workspace_mode = "delete-session"

        imgui.end_disabled()

        if self.workspace_error:

            imgui.same_line()
            imgui.text_colored(

                palette(self.dark)["error"],
                one_line(self.workspace_error, 100),

            )

        imgui.end_child()

        imgui.same_line(self._right_x(78.0))

        if imgui.button("Close", (78.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _render_workspace_session_form(self, instance: InstanceRecord,) -> None:

        form = self.workspace_form
        imgui.text("New research session")
        imgui.set_next_item_width(220.0)
        _, form["name"] = imgui.input_text_with_hint(

            "##workspace-session-name",
            "Session name",
            form.get("name", ""),

        )
        imgui.same_line()
        imgui.set_next_item_width(280.0)
        _, form["description"] = imgui.input_text_with_hint(

            "##workspace-session-description",
            "Description",
            form.get("description", ""),

        )
        imgui.same_line()
        imgui.set_next_item_width(180.0)
        _, form["tags"] = imgui.input_text_with_hint(

            "##workspace-session-tags",
            "Tags",
            form.get("tags", ""),

        )
        imgui.same_line()

        if self._primary_button("Create", (76.0, 0.0)):

            self._create_workspace_session(instance)

        imgui.same_line()

        if imgui.button("Cancel", (72.0, 0.0)):

            self.workspace_mode = ""

        imgui.separator()

    def _render_workspace_note_form(self,) -> None:

        form = self.workspace_form
        imgui.text("New note")
        imgui.set_next_item_width(260.0)
        _, form["title"] = imgui.input_text_with_hint(

            "##workspace-note-title",
            "Note title",
            form.get("title", ""),

        )
        imgui.same_line()
        imgui.set_next_item_width(220.0)
        _, form["tags"] = imgui.input_text_with_hint(

            "##workspace-note-tags",
            "Tags",
            form.get("tags", ""),

        )
        imgui.same_line()

        if self._primary_button("Save Note", (88.0, 0.0)):

            self._add_workspace_note()

        imgui.same_line()

        if imgui.button("Cancel", (72.0, 0.0)):

            self.workspace_mode = ""

        _, form["content"] = imgui.input_text_multiline(

            "##workspace-note-content",
            form.get("content", ""),
            (-1.0, 72.0),

        )
        imgui.separator()

    def _current_workspace_session(self,) -> ResearchSession | None:

        sessions = self.workspace_snapshot.sessions

        if 0 <= self.workspace_session_index < len(sessions):

            return sessions[self.workspace_session_index]

        return None

    def _load_research_workspace(self, instance_id: str = "", session_id: str = "", artifact_id: str = "",) -> None:

        try:

            self.workspace_snapshot = self.backend.research_workspace()
            sessions = self.workspace_snapshot.sessions

            if sessions:

                preferred = next(

                    (

                        index
                        for index, item in enumerate(sessions)
                        if item.id == session_id

                    ),
                    -1,

                )

                if preferred < 0 and instance_id:

                    preferred = next(

                        (

                            index
                            for index, item in enumerate(sessions)
                            if item.instance_id == instance_id

                        ),
                        -1,

                    )

                self.workspace_session_index = (

                    preferred
                    if preferred >= 0
                    else min(max(self.workspace_session_index, 0), len(sessions) - 1)

                )
                self.workspace_mode = ""

            else:

                self.workspace_session_index = -1
                self.workspace_mode = "new-session"
                self.workspace_form = {

                    "name": "",
                    "description": "",
                    "tags": "",

                }

            self.workspace_selected = next(

                (

                    item
                    for item in self.workspace_snapshot.artifacts
                    if item.id == artifact_id

                ),
                None,

            )
            self.workspace_error = ""
            self._filter_workspace_artifacts(RESEARCH_TOOL_BY_KEY["workspace"])

        except (OSError, RuntimeError, ValueError) as error:

            self.workspace_error = str(error)

    def _filter_workspace_artifacts(self, spec: ResearchToolSpec,) -> None:

        session = self._current_workspace_session()

        if session is None:

            self.workspace_artifacts = ()
            self.workspace_selected = None

            return

        kind = spec.options[self.research_option]
        self.workspace_artifacts = tuple(

            item
            for item in self.workspace_snapshot.artifacts
            if item.session_id == session.id
            and item.matches(self.research_filter, kind)

        )

        if self.workspace_selected not in self.workspace_artifacts:

            self.workspace_selected = None

    def _create_workspace_session(self, instance: InstanceRecord,) -> None:

        try:

            session = self.backend.create_research_session(

                self.workspace_form.get("name", ""),
                self.workspace_form.get("description", ""),
                self.workspace_form.get("tags", ""),
                instance.id,

            )
            self._load_research_workspace(session_id=session.id)
            self._toast("Research session created", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self.workspace_error = str(error)

    def _delete_workspace_session(self, session: ResearchSession,) -> None:

        try:

            self.backend.delete_research_session(session)
            self._load_research_workspace()
            self._toast("Research session removed", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self.workspace_error = str(error)

    def _add_workspace_note(self,) -> None:

        session = self._current_workspace_session()

        if session is None:

            return

        try:

            artifact = self.backend.add_research_note(

                session,
                self.workspace_form.get("title", ""),
                self.workspace_form.get("content", ""),
                self.workspace_form.get("tags", ""),

            )
            self._load_research_workspace(

                session_id=session.id,
                artifact_id=artifact.id,

            )
            self._toast("Research note saved", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self.workspace_error = str(error)

    def _import_workspace_artifact(self, source: Path,) -> None:

        session = self._current_workspace_session()

        if session is None or self.workspace_busy:

            return

        self.workspace_busy = True
        self.workspace_error = ""
        kind = RESEARCH_TOOL_BY_KEY["workspace"].options[self.research_option]
        selected_kind = "" if kind == "All artifacts" else kind
        tags = self.workspace_import_tags

        def worker() -> None:

            try:

                artifact = self.backend.import_research_artifact(

                    session,
                    source,
                    selected_kind,
                    tags,

                )
                self.events.put(

                    ("workspace-import", (True, session.id, artifact))

                )

            except Exception as error:

                self.events.put(

                    ("workspace-import", (False, session.id, str(error)))

                )

        threading.Thread(

            target=worker,
            name="research-artifact-import",
            daemon=True,

        ).start()

    def _complete_workspace_import(self, success: bool, session_id: str, payload: Any,) -> None:

        self.workspace_busy = False

        if not success:

            self.workspace_error = str(payload)
            self._toast(

                f"Unable to import research artifact: {payload}",
                "error",

            )

            return

        artifact: ResearchArtifact = payload
        self._load_research_workspace(

            session_id=session_id,
            artifact_id=artifact.id,

        )
        self.workspace_import_tags = ""
        self._toast("Research artifact imported", "success")

    def _delete_workspace_artifact(self, artifact: ResearchArtifact,) -> None:

        session = self._current_workspace_session()

        try:

            self.backend.delete_research_artifact(artifact)
            self._load_research_workspace(

                session_id=session.id if session is not None else ""

            )
            self._toast("Research artifact removed", "success")

        except (OSError, RuntimeError, ValueError) as error:

            self.workspace_error = str(error)

    def _export_workspace_manifest(self, destination: Path,) -> None:

        session = self._current_workspace_session()

        if session is None:

            return

        try:

            result = self.backend.export_research_manifest(session, destination)
            self._toast(

                f"Research session index exported to {result}",
                "success",

            )

        except (OSError, RuntimeError, ValueError) as error:

            self._toast(

                f"Unable to export research session index: {error}",
                "error",

            )

    def _render_syscall_trace_modal(self, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

        if not self._begin_modal("Research Tool", (1180.0, 760.0)):

            return

        active = self._is_active(instance)
        trace = self.syscall_trace
        capturing = trace.state in {"Starting", "Running", "Paused", "Stopping"}

        imgui.text(spec.title)
        imgui.text_colored(

            palette(self.dark)["muted"],
            "Stream Linux x86_64 syscall entry and exit events from the guest tracefs instance.",

        )
        imgui.begin_child(

            "syscall-summary",
            (0.0, 72.0),
            imgui.ChildFlags_.borders,

        )
        values = (

            ("INSTANCE", instance.name),
            ("PROVIDER", "tracefs / raw_syscalls / 362 signatures"),
            ("STATE", trace.state),
            ("EVENTS", f"{trace.received:,} received  |  {trace.dropped:,} dropped"),

        )
        width = max(180.0, imgui.get_content_region_avail().x / 4.0)

        for index, (label, value) in enumerate(values):

            imgui.begin_group()
            imgui.text_colored(palette(self.dark)["muted"], label)

            if label == "STATE":

                self._status_text(value)

            else:

                imgui.text(value)

            imgui.end_group()

            if index < 3:

                imgui.same_line((index + 1) * width)

        imgui.end_child()
        imgui.begin_disabled(capturing)
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "PROCESS")
        imgui.set_next_item_width(300.0)
        _, self.research_filter = imgui.input_text_with_hint(

            "##syscall-process",
            "All processes, PID or process name",
            self.research_filter,

        )
        imgui.end_group()
        imgui.same_line()
        imgui.begin_group()
        imgui.text_colored(palette(self.dark)["muted"], "CATEGORY")
        imgui.set_next_item_width(190.0)
        _, self.research_option = imgui.combo(

            "##syscall-category",
            self.research_option,
            spec.options,

        )
        imgui.end_group()
        imgui.end_disabled()
        imgui.same_line()

        if not capturing:

            imgui.begin_disabled(not active)

            if self._primary_button(f"{fa.ICON_FA_PLAY}  Start Trace", (126.0, 0.0)) and active:

                self._start_syscall_trace()

            imgui.end_disabled()

        else:

            if trace.state == "Paused":

                if imgui.button(f"{fa.ICON_FA_PLAY}  Resume", (98.0, 0.0)):

                    self.backend.resume_syscall_trace()
                    self._mark_syscall_trace_dirty()

            elif trace.state == "Running":

                if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (98.0, 0.0)):

                    self.backend.pause_syscall_trace()
                    self._mark_syscall_trace_dirty()

            else:

                imgui.begin_disabled()
                imgui.button(trace.state, (98.0, 0.0))
                imgui.end_disabled()

            imgui.same_line()

            if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

                self._stop_syscall_trace()

        if not active and not capturing:

            imgui.text_colored(

                palette(self.dark)["error"],
                "Start this instance before opening a trace session.",

            )

        elif trace.error:

            imgui.text_colored(palette(self.dark)["error"], trace.error)

        else:

            imgui.text_colored(

                palette(self.dark)["muted"],
                "Known arguments, flags, pathnames, results and errno values are decoded. "
                "Hover arguments to inspect raw registers.",

            )

        rows = trace.events[-5000:]
        table_height = max(260.0, imgui.get_content_region_avail().y - 78.0)

        if imgui.begin_table(

            "syscall-results",
            7,
            TABLE_FLAGS,
            (0.0, table_height),

        ):

            imgui.table_setup_scroll_freeze(0, 1)
            imgui.table_setup_column(

                "TIMESTAMP",
                imgui.TableColumnFlags_.width_fixed,
                108.0,

            )
            imgui.table_setup_column(

                "PROCESS",
                imgui.TableColumnFlags_.width_fixed,
                150.0,

            )
            imgui.table_setup_column(

                "PID / TID",
                imgui.TableColumnFlags_.width_fixed,
                112.0,

            )
            imgui.table_setup_column(

                "SYSCALL",
                imgui.TableColumnFlags_.width_fixed,
                150.0,

            )
            imgui.table_setup_column(

                "ARGUMENTS",
                imgui.TableColumnFlags_.width_stretch,
                320.0,

            )
            imgui.table_setup_column(

                "RESULT",
                imgui.TableColumnFlags_.width_fixed,
                82.0,

            )
            imgui.table_setup_column(

                "DURATION",
                imgui.TableColumnFlags_.width_fixed,
                88.0,

            )
            imgui.table_headers_row()
            clipper = imgui.ListClipper()
            clipper.begin(len(rows))

            while clipper.step():

                for index in range(clipper.display_start, clipper.display_end):

                    event = rows[index]
                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(f"{event.timestamp:.6f}")
                    imgui.table_next_column()
                    imgui.text(event.process)
                    imgui.table_next_column()
                    imgui.text(f"{event.pid} / {event.tid}")
                    imgui.table_next_column()
                    imgui.text(event.name)
                    imgui.table_next_column()
                    imgui.text(event.arguments_text())

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(

                            f"Decoded\n{event.arguments_text()}\n\n"
                            f"Raw registers\n{event.raw_arguments_text()}"

                        )

                    imgui.table_next_column()
                    imgui.text(event.result_text())
                    imgui.table_next_column()
                    imgui.text(

                        "..."
                        if event.duration_us is None
                        else f"{event.duration_us:.1f} us"

                    )

            if self.syscall_auto_scroll and trace.received != self.syscall_rendered_count:

                imgui.set_scroll_here_y(1.0)
                self.syscall_rendered_count = trace.received

            imgui.end_table()

        _, self.syscall_auto_scroll = imgui.checkbox(

            "Auto-scroll",
            self.syscall_auto_scroll,

        )
        imgui.same_line()

        if imgui.button("Clear"):

            self.backend.clear_syscall_trace()
            self._mark_syscall_trace_dirty()

        imgui.same_line(self._right_x(184.0))
        imgui.begin_disabled(not trace.events)

        if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (104.0, 30.0)):

            destination = (

                self.root
                / "runtime"
                / "gui"
                / "exports"
                / f"syscalls-{datetime.now():%Y%m%d-%H%M%S}.csv"

            )
            self.file_dialog = pfd.save_file(

                "Export syscall trace",
                str(destination),

            )
            self.file_dialog_target = ("syscalls", "export")

        imgui.end_disabled()
        imgui.same_line()

        if imgui.button("Close", (72.0, 30.0)):

            self._close_modal()

        imgui.end_popup()

    def _start_syscall_trace(self,) -> None:

        try:

            category = RESEARCH_TOOL_BY_KEY["syscalls"].options[self.research_option]
            self.backend.start_syscall_trace(

                self.research_filter,
                category,
                self._mark_syscall_trace_dirty,

            )
            self._mark_syscall_trace_dirty()

        except (RuntimeError, ValueError, OSError) as error:

            self._toast(str(error), "error")

    def _stop_syscall_trace(self,) -> None:

        def worker() -> None:

            self.backend.stop_syscall_trace()
            self._mark_syscall_trace_dirty()

        threading.Thread(

            target=worker,
            name="stop-syscall-trace",
            daemon=True,

        ).start()

    def _mark_syscall_trace_dirty(self,) -> None:

        self.syscall_trace_dirty = True

    def _refresh_syscall_trace(self,) -> None:

        now = time.monotonic()

        if not self.syscall_trace_dirty or now - self.syscall_trace_refreshed_at < 0.1:

            return

        self.syscall_trace_dirty = False
        self.syscall_trace = self.backend.syscall_trace_snapshot()
        self.syscall_trace_refreshed_at = now

    def _export_syscall_trace(self, destination: Path,) -> None:

        try:

            if destination.suffix.casefold() != ".csv":

                destination = destination.with_suffix(".csv")

            self.backend.export_syscall_trace(

                destination,
                list(self.syscall_trace.events),

            )
            self._toast(f"Trace exported to {destination}", "success")

        except (OSError, RuntimeError) as error:

            self._toast(f"Unable to export trace: {error}", "error")

    def _render_clear_activity_modal(self,) -> None:

        if not self._begin_modal("Clear Activity", (430.0, 190.0)):

            return

        imgui.text("Clear activity history?")
        imgui.text_colored(

            palette(self.dark)["muted"],
            "This removes the local event list from the manager.",

        )
        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 64.0)

        )

        if imgui.button("Cancel", (90.0, 32.0)):

            self._close_modal()

        imgui.same_line()

        if self._primary_button("Clear", (90.0, 32.0)):

            self.store.clear_activity()
            self._reload_data()
            self._close_modal()

        imgui.end_popup()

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
