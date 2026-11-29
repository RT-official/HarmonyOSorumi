from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    display = imgui.get_io().display_size
    size = (

        min(1220.0, max(820.0, display.x - 32.0)),
        min(800.0, max(660.0, display.y - 48.0)),

    )

    if not app._begin_modal("Research Tool", size):

        return

    active = app._is_active(instance)
    snapshot = app.http_proxy

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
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
        imgui.text_colored(palette(app.dark)["muted"], label)
        imgui.text(value)
        imgui.end_group()

        if index < len(values) - 1:

            imgui.same_line((index + 1) * width)

    imgui.end_child()

    imgui.set_next_item_width(

        max(240.0, imgui.get_content_region_avail().x - 510.0)

    )
    changed, app.research_filter = imgui.input_text_with_hint(

        "##http-proxy-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.same_line()
    imgui.set_next_item_width(130.0)
    protocol_changed, app.http_proxy_protocol = imgui.combo(

        "##http-proxy-protocol",
        app.http_proxy_protocol,
        spec.options,

    )
    imgui.same_line()
    imgui.set_next_item_width(82.0)
    _, app.http_proxy_port = imgui.input_text(

        "##http-proxy-port",
        app.http_proxy_port,
        imgui.InputTextFlags_.chars_decimal,

    )

    if imgui.is_item_hovered():

        imgui.set_tooltip("Listen port")

    imgui.same_line()
    imgui.begin_disabled(app.http_proxy_busy or snapshot.running)

    if imgui.button(f"{fa.ICON_FA_PLAY}  Start", (88.0, 0.0)):

        app._operate_http_proxy("start")

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(app.http_proxy_busy or not snapshot.running)

    if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

        app._operate_http_proxy("stop")

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(app.http_proxy_busy or not snapshot.flows)

    if imgui.button(f"{fa.ICON_FA_TRASH}##clear-http-proxy", (34.0, 0.0)):

        app._operate_http_proxy("clear")

    imgui.end_disabled()

    if imgui.is_item_hovered():

        imgui.set_tooltip("Clear captured flows")

    if changed or protocol_changed:

        app._filter_http_proxy(spec)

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
        clipper.begin(len(app.http_proxy_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                flow = app.http_proxy_filtered[index]
                imgui.push_id(f"http-flow-{flow.id}")
                imgui.table_next_row()
                imgui.table_next_column()
                selected = app.http_proxy_selected == flow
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

                    app.http_proxy_selected = flow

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

    app._render_http_proxy_details()

    if app.http_proxy_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(app.http_proxy_error, 180),

        )

    elif app.http_proxy_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Updating the HTTP proxy...",

        )

    elif not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before routing HarmonyOS traffic through the proxy.",

        )

    elif snapshot.running and snapshot.guest_routed:

        message = app.http_proxy_ca_status or (

            f"HTTP traffic is routed through {snapshot.guest_endpoint}. "
            "Install the generated CA before inspecting HTTPS."

        )
        imgui.text_colored(

            palette(app.dark)["muted"],
            one_line(message, 180),

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "The proxy is stopped. QUIC traffic must fall back to TCP before HTTP inspection is possible.",

        )

    imgui.begin_disabled(not snapshot.flows)

    if imgui.button("Export CSV", (96.0, 30.0)):

        app.file_dialog = pfd.save_file(

            "Export HTTP flows",
            str(Path.home() / "Downloads" / "harmony-http-flows.csv"),

        )
        app.file_dialog_target = ("http-proxy-csv", "export")

    imgui.same_line()

    if imgui.button("Export HAR", (96.0, 30.0)):

        app.file_dialog = pfd.save_file(

            "Export HTTP archive",
            str(Path.home() / "Downloads" / "harmony-http-flows.har"),

        )
        app.file_dialog_target = ("http-proxy-har", "export")

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(

        app.http_proxy_busy
        or not snapshot.running
        or not snapshot.certificate

    )

    if imgui.button(f"{fa.ICON_FA_CERTIFICATE}  Install CA", (112.0, 30.0)):

        app._install_http_proxy_ca()

    imgui.end_disabled()

    if imgui.is_item_hovered():

        imgui.set_tooltip(

            "Copy the CA to HarmonyOS Downloads and open Certificate Manager"

        )

    imgui.same_line()
    imgui.begin_disabled(not snapshot.certificate)

    if imgui.button(f"{fa.ICON_FA_CERTIFICATE}  Save CA", (102.0, 30.0)):

        app.file_dialog = pfd.save_file(

            "Save proxy CA",
            str(Path.home() / "Downloads" / "harmony-proxy-ca.pem"),

        )
        app.file_dialog_target = ("http-proxy-ca", "save")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()


def render_details(app: HarmonyEmulatorApp,) -> None:

    imgui.begin_child(

        "http-proxy-details",
        (0.0, 174.0),
        imgui.ChildFlags_.borders,

    )
    flow = app.http_proxy_selected

    if flow is None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Select a flow to inspect its request and response.",

        )
        imgui.end_child()

        return

    if imgui.begin_tab_bar("http-proxy-detail-tabs"):

        visible, _ = imgui.begin_tab_item("Summary")

        if visible:

            app.http_proxy_detail_tab = 0
            imgui.text_wrapped(flow.url)
            imgui.separator()
            imgui.text(

                f"{flow.method}  |  {flow.http_version}  |  "
                f"Status {flow.status or '-'} {flow.reason}"

            )
            imgui.text_colored(

                palette(app.dark)["muted"],
                f"Client {flow.client or '-'}  |  Server {flow.server or '-'}  |  "
                f"{flow.duration_ms:.2f} ms",

            )
            imgui.text_colored(

                palette(app.dark)["muted"],
                f"Request {format_bytes(flow.request_size)}  |  "
                f"Response {format_bytes(flow.response_size)}",

            )

            if flow.error:

                imgui.text_colored(palette(app.dark)["error"], flow.error)

            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item("Request")

        if visible:

            app.http_proxy_detail_tab = 1
            content = app._http_message_text(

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

            app.http_proxy_detail_tab = 2
            content = app._http_message_text(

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
