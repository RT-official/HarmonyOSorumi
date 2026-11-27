from __future__ import annotations

from typing import Any, TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui

from gui.image_downloads import ACTIVE_DOWNLOAD_STATES
from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    imgui.begin_child(

        "downloads-toolbar",
        (0.0, 52.0),
        imgui.ChildFlags_.borders,
        imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

    )
    imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 5.0)
    imgui.align_text_to_frame_padding()
    imgui.text("Image transfers")
    imgui.same_line(app._right_x(132.0))

    if app._primary_button(f"{fa.ICON_FA_DOWNLOAD}  New Download"):

        app._open_download_modal()

    imgui.end_child()
    imgui.spacing()

    if not app.downloads:

        imgui.begin_child(

            "downloads-empty",
            (0.0, 0.0),
            imgui.ChildFlags_.borders,
            imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

        )
        title = "No downloads"
        detail = app.catalog_error or "No image transfers"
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
        imgui.text_colored(palette(app.dark)["muted"], detail)
        imgui.end_child()

        return

    clipper = imgui.ListClipper()
    clipper.begin(len(app.downloads), 159.0)

    while clipper.step():

        for index in range(clipper.display_start, clipper.display_end):

            record = app.downloads[index]
            imgui.push_id(record.id)
            imgui.begin_child("download-card", (0.0, 152.0), imgui.ChildFlags_.borders)
            imgui.text(record.name)
            imgui.same_line(app._right_x(100.0))
            app._status_text(record.status)
            app._download_text(record.destination, palette(app.dark)["muted"])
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
            app._download_text(

                detail,

                (

                    palette(app.dark)["error"]
                    if record.error
                    else palette(app.dark)["muted"]

                ),
            )
            if record.catalog_id:
                if record.status in ACTIVE_DOWNLOAD_STATES and record.status != "Cancelling":
                    if app._icon_button(fa.ICON_FA_PAUSE, "Pause", "pause-download"):
                        app.backend.image_downloader.control(record.id)
                elif record.status not in {"Complete", "Cancelling"}:
                    if app._icon_button(fa.ICON_FA_SYNC, "Resume or retry", "retry-download"):
                        app._start_image_download(record.catalog_id)
                if record.status not in {"Complete", "Cancelled"}:
                    if record.status != "Cancelling":
                        imgui.same_line()
                    if app._icon_button(fa.ICON_FA_TIMES, "Cancel download", "cancel-download",
                                         disabled=record.status == "Cancelling"):
                        app._cancel_image_download(record.id)
                if record.status in {"Cancelled", "Complete"}:
                    if record.status == "Cancelled":
                        imgui.same_line()
                    if app._icon_button(fa.ICON_FA_TRASH, "Remove from downloads", "remove-download"):
                        app._remove_image_download(record.id)
            imgui.end_child()
            imgui.pop_id()

    clipper.end()



def render_text(text: str, color: Any,) -> None:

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



def render_dialog(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("Download Image", (700.0, 430.0)):

        return

    imgui.text("HarmonyOS NEXT system images")
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Choose a version to add to the local image library.",

    )
    imgui.separator()

    installed = app.present_image_ids

    if imgui.begin_table("download-catalog", 3, TABLE_FLAGS, (0.0, 280.0)):

        imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 1.2)
        imgui.table_setup_column("VERSION (API)", imgui.TableColumnFlags_.width_stretch, 2.2)
        imgui.table_setup_column("ACTIONS", imgui.TableColumnFlags_.width_fixed, 130.0)
        imgui.table_headers_row()

        for item in app.image_catalog:

            imgui.table_next_row(0, 40.0)
            imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(item.name)
            imgui.table_next_column(); imgui.align_text_to_frame_padding(); imgui.text(f"{item.version} ({item.architecture})")
            imgui.table_next_column()

            if item.identifier in installed:

                imgui.align_text_to_frame_padding()
                app._status_text("Downloaded")

            elif item.available:

                active = next((record for record in app.downloads if record.catalog_id == item.identifier
                               and record.status in ACTIVE_DOWNLOAD_STATES), None)
                if active is not None:
                    app._status_text(active.status)
                elif app._primary_button(f"{fa.ICON_FA_DOWNLOAD}  Download##{item.identifier}"):

                    app._start_image_download(item.identifier)

            else:

                imgui.begin_disabled()
                imgui.button(f"Unavailable##{item.identifier}")
                imgui.end_disabled()

        imgui.end_table()

    if app.modal_error or app.catalog_error:

        imgui.text_colored(palette(app.dark)["error"], app.modal_error or app.catalog_error)

    imgui.set_cursor_pos_y(

        max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 66.0)

    )
    imgui.separator()

    if imgui.button("Close", (90.0, 32.0)):

        app._close_modal()

    imgui.end_popup()
