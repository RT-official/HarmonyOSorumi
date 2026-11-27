from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui

from gui.image_library import validate_image_files
from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if imgui.begin_tab_bar("image-tabs"):

        for name in ("Installed", "Available"):

            visible, _ = imgui.begin_tab_item(name)

            if visible:

                app.images_tab = name
                imgui.end_tab_item()

        imgui.end_tab_bar()

    imgui.same_line(app._right_x(150.0))

    if app._primary_button(f"{fa.ICON_FA_PLUS}  Import Image Set"):

        app._open_instance_modal(None)

    if app.images_tab == "Available":

        installed = app.present_image_ids

        if app.catalog_error:
            imgui.text_wrapped(app.catalog_error)
            return

        if imgui.begin_table("available-images", 4, TABLE_FLAGS, (0.0, -1.0)):

            imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 1.2)
            imgui.table_setup_column("VERSION (API)", imgui.TableColumnFlags_.width_stretch, 2.0)
            imgui.table_setup_column("ARCHITECTURE", imgui.TableColumnFlags_.width_stretch, 1.0)
            imgui.table_setup_column("STATUS", imgui.TableColumnFlags_.width_fixed, 150.0)
            imgui.table_headers_row()

            for item in app.image_catalog:

                imgui.table_next_row(0, 38.0)
                imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.name)
                imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.version)
                imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.architecture)
                imgui.table_next_column(); imgui.align_text_to_frame_padding()

                if item.identifier in installed:

                    app._status_text("Installed")

                elif item.available:

                    if imgui.button(f"Open Downloads##{item.identifier}"):

                        app.page = "Downloads"
                        app._open_download_modal()

                else:

                    imgui.text_colored(palette(app.dark)["muted"], "Unavailable")

            imgui.end_table()

        return

    if not app.installed_images:

        app._empty_state(

            "No installed image sets",
            "Download a HarmonyOS system image or import files already available on this host.",

        )

        return

    for image in app.installed_images:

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

            palette(app.dark)["muted"],
            f"API {image.api}  |  {image.architecture}  |  {format_bytes(app.installed_image_sizes.get(image.id, 0))}",

        )
        imgui.same_line(app._right_x(76.0))

        if imgui.button("Verify"):

            try:

                validate_image_files(image)
                app._toast(f"Verified {image.version}", "success")

            except ValueError as error:

                app._toast(str(error), "error")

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

                    palette(app.dark)["muted"],
                    Path(path_value).name,

                )

            imgui.end_table()

        if not image.boot_supported:
            reason = "ARM64 boot is not supported" if image.architecture == "arm64" else "Runtime ramdisk unavailable"
            imgui.text_colored(palette(app.dark)["muted"], f"Download only | {reason}")
        if not image.runtime_ramdisk or not Path(image.runtime_ramdisk).is_file() or not image.boot_supported:
            supported = any(item.identifier == image.id and item.boot_supported and item.architecture == 'x86_64'
                            and item.api == 18 for item in app.image_catalog)
            if supported and imgui.button(f'{fa.ICON_FA_COG}  Prepare image'):
                try:
                    app.backend.image_downloader.prepare_installed(
                        image.id, lambda success, message: app.events.put(('image-prepared', (success, message))))
                except (OSError, RuntimeError, ValueError) as error:
                    app._toast(str(error), 'error')

        imgui.end_child()
        imgui.pop_id()
