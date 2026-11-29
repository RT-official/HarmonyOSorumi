from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1120.0, 720.0)):

        return

    active = app._is_active(instance)
    snapshot = app.input_recording
    input_active = snapshot.state in {"Starting", "Running", "Stopping"}
    video = app.screen_recording
    video_active = video.state in {"Starting", "Recording", "Stopping"}

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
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
            imgui.text_colored(palette(app.dark)["muted"], label)

            if label in {"VIDEO", "INPUT"}:

                app._status_text(value)

            else:

                imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_disabled(not active or app.screen_recording_busy)

    if not video_active:

        if app._primary_button(f"{fa.ICON_FA_VIDEO}  Start Video", (126.0, 0.0)):

            app._start_screen_recording()

    elif imgui.button(f"{fa.ICON_FA_STOP}  Stop Video", (116.0, 0.0)):

        app._stop_screen_recording()

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(video_active or video.path is None or app.screen_recording_busy)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export MP4", (116.0, 0.0)):

        destination = (

            Path.home()
            / "Downloads"
            / f"harmony-screen-{datetime.now():%Y%m%d-%H%M%S}.mp4"

        )
        app.file_dialog = pfd.save_file(

            "Export HarmonyOS screen recording",
            str(destination),

        )
        app.file_dialog_target = ("screen-recording", "export")

    imgui.end_disabled()
    imgui.same_line()

    if video.error or app.screen_recording_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            video.error or app.screen_recording_error,

        )

    elif video.path is not None:

        imgui.text_colored(palette(app.dark)["muted"], str(video.path))

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Video is encoded as H.264 MP4 from the QEMU window.",

        )

    imgui.separator()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.filter_label.upper())
    imgui.set_next_item_width(300.0)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##input-event-filter",
        "Filter action, coordinates or target",
        app.research_filter,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.option_label.upper())
    imgui.set_next_item_width(180.0)
    mode_changed, app.research_option = imgui.combo(

        "##input-recording-mode",
        app.research_option,
        spec.options,

    )
    imgui.end_group()

    if changed or mode_changed:

        app._filter_input_events(spec)

    imgui.same_line()

    if not input_active:

        if app._primary_button(

            f"{fa.ICON_FA_CIRCLE}  Start Input",
            (118.0, 0.0),
            disabled=not active or app.input_operation_busy,

        ):

            app._start_input_recording()

    elif imgui.button(f"{fa.ICON_FA_STOP}  Stop Input", (104.0, 0.0)):

        app._stop_input_recording()

    imgui.same_line()
    imgui.begin_disabled(not active or input_active or app.input_operation_busy)

    if imgui.button(f"{fa.ICON_FA_CAMERA}  Capture", (94.0, 0.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "captures"
            / f"screen-{datetime.now():%Y%m%d-%H%M%S}.png"

        )
        app.file_dialog = pfd.save_file(

            "Save HarmonyOS screen capture",
            str(destination),

        )
        app.file_dialog_target = ("screen-capture", "save")

    imgui.end_disabled()

    if not active and not input_active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before recording input.",

        )

    elif snapshot.error or app.input_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            snapshot.error or app.input_error,

        )

    elif input_active:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Interact with the guest and press Stop to load the recorded operations.",

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.input_events_filtered):,} of {len(snapshot.events):,} recorded operations",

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
        clipper.begin(len(app.input_events_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                event = app.input_events_filtered[index]
                selected = app.input_event_selected == event
                imgui.table_next_row()
                imgui.table_next_column()

                if imgui.selectable(

                    f"#{event.sequence:05d}##input-event-{event.sequence}",
                    selected,
                    imgui.SelectableFlags_.span_all_columns,

                )[0]:

                    app.input_event_selected = event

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

    selected = app.input_event_selected
    imgui.begin_disabled(app.input_operation_busy or not app.input_events_filtered or input_active)

    if imgui.button(f"{fa.ICON_FA_RETWEET}  Replay Filtered", (126.0, 30.0)):

        app._replay_input_events(list(app.input_events_filtered))

    imgui.same_line()
    imgui.begin_disabled(selected is None)

    if imgui.button(f"{fa.ICON_FA_PLAY}  Replay Selected", (126.0, 30.0)) and selected is not None:

        app._replay_input_events([selected])

    imgui.end_disabled()
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(input_active or app.input_operation_busy)

    if imgui.button("Clear", (64.0, 30.0)):

        app.backend.clear_input_recording()
        app.input_event_selected = None
        app._mark_input_recording_dirty()

    imgui.end_disabled()
    imgui.same_line(app._right_x(184.0))
    imgui.begin_disabled(not snapshot.events or input_active or app.input_operation_busy)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export JSON", (108.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"input-{datetime.now():%Y%m%d-%H%M%S}.json"

        )
        app.file_dialog = pfd.save_file(

            "Export input recording",
            str(destination),

        )
        app.file_dialog_target = ("input-recording", "export")

    imgui.end_disabled()
    imgui.same_line()

    if imgui.button("Close", (72.0, 30.0)):

        if input_active:

            app._stop_input_recording()

        if video_active:

            app._stop_screen_recording()

        app._close_modal()

    imgui.end_popup()
