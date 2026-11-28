from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, one_line, timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
    display = imgui.get_io().display_size
    size = (min(1180.0, max(760.0, display.x - 32.0)), min(760.0, max(620.0, display.y - 48.0)))
    if not app._begin_modal("Research Tool", size):
        return
    active = app._is_active(instance)
    snapshot = app.network_snapshot

    imgui.text(spec.title)
    imgui.text_colored(palette(app.dark)["muted"], "Inspect guest sockets or capture packets directly from the QEMU network backend.")
    if imgui.begin_tab_bar("network-monitor-tabs"):
        visible, _ = imgui.begin_tab_item("Sockets")
        if visible:
            app.network_view = 0
            imgui.end_tab_item()
        visible, _ = imgui.begin_tab_item("Packets")
        if visible:
            app.network_view = 1
            imgui.end_tab_item()
        imgui.end_tab_bar()
    if app.network_view == 1:
        app._render_network_packets(instance)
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
        imgui.begin_group(); imgui.text_colored(palette(app.dark)["muted"], label); imgui.text(value); imgui.end_group()
        if index < 3:
            imgui.same_line((index + 1) * width)
    imgui.end_child()

    imgui.set_next_item_width(max(280.0, imgui.get_content_region_avail().x - 326.0))
    changed, app.research_filter = imgui.input_text_with_hint("##network-filter", spec.filter_hint, app.research_filter)
    imgui.same_line()
    imgui.set_next_item_width(150.0)
    option_changed, app.research_option = imgui.combo("##network-protocol", app.research_option, spec.options)
    imgui.same_line()
    imgui.begin_disabled(app.network_busy or not active)
    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (108.0, 0.0)):
        app._load_network_sockets()
    imgui.end_disabled()
    if changed or option_changed:
        app._filter_network_sockets(spec)

    table_height = max(250.0, imgui.get_content_region_avail().y - 170.0)
    if imgui.begin_table("network-sockets", len(spec.columns), TABLE_FLAGS, (0.0, table_height)):
        widths = (0.65, 1.65, 1.65, 1.2, 0.9, 0.75)
        for column, column_width in zip(spec.columns, widths):
            imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.network_sockets_filtered))
        while clipper.step():
            for index in range(clipper.display_start, clipper.display_end):
                socket = app.network_sockets_filtered[index]
                imgui.push_id(f"network-{index}-{socket.inode}")
                imgui.table_next_row()
                imgui.table_next_column()
                selected = app.network_selected == socket
                clicked, _ = imgui.selectable(socket.protocol, selected, imgui.SelectableFlags_.span_all_columns, ImVec2(0.0, 24.0))
                if clicked:
                    app.network_selected = socket
                imgui.table_next_column(); imgui.text(one_line(socket.local, 80))
                if imgui.is_item_hovered(): imgui.set_tooltip(socket.local)
                imgui.table_next_column(); imgui.text(one_line(socket.remote, 80))
                if imgui.is_item_hovered(): imgui.set_tooltip(socket.remote)
                imgui.table_next_column(); imgui.text(f"{socket.process or 'Unknown'} ({socket.pid or '-'})")
                imgui.table_next_column(); imgui.text(socket.state)
                imgui.table_next_column(); imgui.text(format_bytes(socket.queued_bytes))
                imgui.pop_id()
        imgui.end_table()

    selected = app.network_selected
    imgui.begin_child("network-details", (0.0, 64.0), imgui.ChildFlags_.borders)
    if selected is None:
        imgui.text_colored(palette(app.dark)["muted"], "Select a socket to inspect its owner, inode and queue counters.")
    else:
        imgui.text(f"{selected.protocol}  |  {selected.process or 'Unknown process'}  |  PID {selected.pid or '-'}  |  UID {selected.uid}  |  Inode {selected.inode}")
        imgui.text_colored(palette(app.dark)["muted"], f"TX queue: {format_bytes(selected.tx_queue)}  |  RX queue: {format_bytes(selected.rx_queue)}")
    imgui.end_child()

    if app.network_error:
        imgui.text_colored(palette(app.dark)["error"], one_line(app.network_error, 170))
    elif app.network_busy:
        imgui.text_colored(palette(app.dark)["muted"], "Reading guest socket tables and process descriptors...")
    elif snapshot is not None:
        imgui.text_colored(palette(app.dark)["muted"], f"Showing {len(app.network_sockets_filtered):,} of {len(snapshot.sockets):,} sockets  |  Captured {timestamp(snapshot.captured_at)}")
    elif not active:
        imgui.text_colored(palette(app.dark)["error"], "Start this instance before inspecting network sockets.")
    else:
        imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)

    imgui.begin_disabled(snapshot is None or app.network_busy)
    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):
        destination = Path.home() / "Downloads" / "harmony-network-sockets.csv"
        app.file_dialog = pfd.save_file("Export network sockets", str(destination))
        app.file_dialog_target = ("network-sockets", "export")
    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))
    if imgui.button("Close", (78.0, 30.0)):
        app._close_modal()
    imgui.end_popup()


def render_packets(app: HarmonyEmulatorApp, instance: InstanceRecord) -> None:
    active = app._is_active(instance)
    snapshot = app.network_packets
    protocols = ("All protocols", "TLS", "QUIC", "TCP", "UDP", "ICMP", "ICMPv6", "ARP")

    imgui.begin_child("network-packet-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
    values = (
        ("INSTANCE", instance.name),
        ("CAPTURE", "Running" if app.network_capturing else "Stopped"),
        ("PACKETS", f"{snapshot.total:,}"),
        ("DISPLAYED / DROPPED", f"{len(snapshot.packets):,} / {snapshot.dropped:,}"),
    )
    width = max(170.0, imgui.get_content_region_avail().x / 4.0)
    for index, (label, value) in enumerate(values):
        imgui.begin_group(); imgui.text_colored(palette(app.dark)["muted"], label); imgui.text(value); imgui.end_group()
        if index < 3:
            imgui.same_line((index + 1) * width)
    imgui.end_child()

    imgui.set_next_item_width(max(250.0, imgui.get_content_region_avail().x - 568.0))
    changed, app.research_filter = imgui.input_text_with_hint("##packet-filter", "Filter protocol, address, port or packet details", app.research_filter)
    imgui.same_line()
    imgui.set_next_item_width(126.0)
    protocol_changed, app.network_packet_protocol = imgui.combo("##packet-protocol", app.network_packet_protocol, protocols)
    imgui.same_line()
    imgui.begin_disabled(not active or app.network_capturing)
    if app._primary_button(f"{fa.ICON_FA_CIRCLE}  Capture", (100.0, 0.0)):
        app._start_network_capture()
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(not app.network_capturing)
    if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 0.0)):
        app._stop_network_capture()
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(app.network_packet_busy or not snapshot.capture_path)
    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (98.0, 0.0)):
        app._load_network_packets()
    imgui.end_disabled()
    if changed or protocol_changed:
        app._filter_network_packets(protocols)

    table_height = max(220.0, imgui.get_content_region_avail().y - 245.0)
    if imgui.begin_table("network-packets", 7, TABLE_FLAGS, (0.0, table_height)):
        widths = (0.45, 0.85, 0.65, 1.45, 1.45, 0.55, 1.8)
        for column, column_width in zip(("NO.", "TIME", "PROTOCOL", "SOURCE", "DESTINATION", "LENGTH", "INFO"), widths):
            imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.network_packets_filtered))
        while clipper.step():
            for index in range(clipper.display_start, clipper.display_end):
                packet = app.network_packets_filtered[index]
                imgui.push_id(f"packet-{packet.number}")
                imgui.table_next_row()
                imgui.table_next_column()
                clicked, _ = imgui.selectable(str(packet.number), app.network_packet_selected == packet, imgui.SelectableFlags_.span_all_columns, ImVec2(0.0, 24.0))
                if clicked:
                    app.network_packet_selected = packet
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
        if app.network_packet_auto_scroll and len(app.network_packets_filtered) > app.network_packet_rendered_count:
            imgui.set_scroll_here_y(1.0)
        app.network_packet_rendered_count = len(app.network_packets_filtered)
        imgui.end_table()

    imgui.begin_child("network-packet-details", (0.0, 132.0), imgui.ChildFlags_.borders)
    packet = app.network_packet_selected
    if packet is None:
        imgui.text_colored(palette(app.dark)["muted"], "Select a packet to inspect its decoded fields and payload.")
    else:
        imgui.text(f"Packet {packet.number}  |  {packet.protocol}  |  {packet.source} -> {packet.destination}  |  {packet.length} bytes")
        imgui.text_colored(palette(app.dark)["muted"], packet.info)
        imgui.separator()
        imgui.input_text_multiline("##packet-payload", app._packet_payload_text(packet.payload), (-1.0, 76.0), imgui.InputTextFlags_.read_only)
    imgui.end_child()

    if app.network_packet_error:
        imgui.text_colored(palette(app.dark)["error"], one_line(app.network_packet_error, 170))
    elif app.network_packet_busy:
        imgui.text_colored(palette(app.dark)["muted"], "Reading captured packets...")
    elif not active:
        imgui.text_colored(palette(app.dark)["error"], "Start this instance before capturing packets.")
    elif snapshot.capture_path:
        imgui.text_colored(palette(app.dark)["muted"], one_line(snapshot.capture_path, 150))

    _, app.network_packet_auto_scroll = imgui.checkbox("Follow new packets", app.network_packet_auto_scroll)
    imgui.same_line()
    imgui.begin_disabled(not snapshot.packets)
    if imgui.button("Export CSV", (92.0, 30.0)):
        app.file_dialog = pfd.save_file("Export packet index", str(Path.home() / "Downloads" / "harmony-packets.csv"))
        app.file_dialog_target = ("network-packets", "export")
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(not snapshot.capture_path or app.network_capturing)
    if imgui.button("Save PCAP", (92.0, 30.0)):
        app.file_dialog = pfd.save_file("Save packet capture", str(Path.home() / "Downloads" / "harmony-capture.pcap"))
        app.file_dialog_target = ("network-pcap", "save")
    imgui.end_disabled()
    if app.network_capturing and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
        imgui.set_tooltip("Stop the capture before saving the finalized PCAP file.")
    imgui.same_line(app._right_x(78.0))
    if imgui.button("Close", (78.0, 30.0)):
        app._close_modal()
