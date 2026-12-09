from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if app._primary_button(f"{fa.ICON_FA_PLUS}  New Instance"):

        app._open_instance_modal(None)

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_STOP}  Stop Running"):

        app._stop_runtime()

    imgui.same_line()
    imgui.set_next_item_width(max(220.0, imgui.get_content_region_avail().x))
    _, app.instance_filter = imgui.input_text_with_hint(

        "##instance-filter",
        "Filter instances...",
        app.instance_filter,

    )
    needle = app.instance_filter.casefold().strip()
    records = [

        instance
        for instance in app.instances
        if not needle
        or needle
        in f"{instance.name} {instance.version} {instance.architecture}".casefold()

    ]

    if not records:

        app._empty_state(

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

            active = app._is_active(instance)
            imgui.push_id(instance.id)
            imgui.table_next_row(0, 42.0)
            imgui.table_next_column()

            if imgui.selectable(

                instance.name,
                False,
                imgui.SelectableFlags_.none,
                ImVec2(0.0, 30.0),

            )[0]:

                app.detail_instance_id = instance.id

            values = (

                "Cloning" if app.cloning_instance_id == instance.id else "Running" if active else "Stopped",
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

                    app._status_text(value)

                else:

                    imgui.text(value)

            imgui.table_next_column()

            if app._icon_button(

                fa.ICON_FA_STOP if active else fa.ICON_FA_PLAY,
                "Stop" if active else "Start",
                "run",

            ):

                app._stop_runtime() if active else app._start_instance(instance)

            imgui.same_line()

            if app._icon_button("\uf040", "Edit", "edit"):

                app._open_instance_modal(instance)

            imgui.same_line()

            if app._icon_button(fa.ICON_FA_COPY, "Clone", "clone"):

                app._clone_instance(instance)

            imgui.same_line()

            if app._icon_button(fa.ICON_FA_BUG, "Trace syscalls", "trace"):

                app._open_research_tool("syscalls", instance)

            imgui.same_line()

            if app._icon_button("\uf08e", "Open details", "open"):

                app.detail_instance_id = instance.id

            imgui.same_line()

            if app._icon_button(fa.ICON_FA_TRASH, "Delete", "delete"):

                app._open_modal("Delete Instance", instance)

            imgui.pop_id()

        imgui.end_table()


def render_detail(app: HarmonyEmulatorApp,) -> None:

    instance = next(

        (

            current
            for current in app.instances
            if current.id == app.detail_instance_id

        ),
        None,

    )

    if instance is None:

        app.detail_instance_id = ""

        return

    active = app._is_active(instance)

    if imgui.button(f"{fa.ICON_FA_ARROW_LEFT}  Back"):

        app.detail_instance_id = ""
        app.page = "Instances"

    imgui.same_line()
    imgui.text(instance.name)
    imgui.same_line()
    app._status_text("Running" if active else "Stopped")
    imgui.same_line(app._right_x(330.0))

    if imgui.button(f"{fa.ICON_FA_TERMINAL}  Shell"):

        if active:

            app._open_modal("HDC Shell")

        else:

            app._toast("Start this instance before opening the shell", "error")

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_PENCIL_ALT}  Edit"):

        app._open_instance_modal(instance)

    imgui.same_line()

    action = fa.ICON_FA_STOP if active else fa.ICON_FA_PLAY
    label = "Stop" if active else "Start"

    if app._primary_button(f"{action}  {label}"):

        app._stop_runtime() if active else app._start_instance(instance)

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
            app._key_value_table("summary-table", details)
            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item("Storage")

        if visible:

            rows = app.image_storage_rows.get(instance.id)

            if rows is not None:

                app._key_value_table("storage-table", rows)

            else:

                imgui.text_colored(

                    palette(app.dark)["error"],
                    app.image_errors.get(instance.id, "Storage metadata is unavailable"),

                )

            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item("Network")

        if visible:

            app._key_value_table(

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


def render_dialog(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("Instance", (780.0, 680.0)):

        return

    instance = app.instance_form.get("record")
    imgui.text("Edit Instance" if instance else "Create Instance")
    imgui.separator()

    if imgui.begin_tab_bar("instance-tabs"):

        visible, _ = imgui.begin_tab_item("Identity")

        if visible:

            app.instance_tab = "Identity"
            app._form_text(

                "Instance name",
                "name",
                app.instance_form,
                "HarmonyOS NEXT Device",

            )
            app._form_text(

                "HarmonyOS version",
                "version",
                app.instance_form,
                "HarmonyOS NEXT",

            )
            architectures = ("x86_64", "arm64")
            architecture = (

                architectures.index(app.instance_form["architecture"])
                if app.instance_form["architecture"] in architectures
                else 0

            )
            _, architecture = imgui.combo("Architecture", architecture, architectures)
            app.instance_form["architecture"] = architectures[architecture]
            app._form_text(

                "Resolution",
                "resolution",
                app.instance_form,
                "456x976",

            )
            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item("Images")

        if visible:

            app.instance_tab = "Images"

            choices = [

                f"{image.version} ({image.architecture})"
                for image in app.bootable_images

            ]
            identifiers = [image.id for image in app.bootable_images]
            choices.append("Import files manually")
            identifiers.append("manual")
            selected_identifier = str(app.instance_form.get("image_id", "manual"))
            selected = (

                identifiers.index(selected_identifier)
                if selected_identifier in identifiers
                else len(identifiers) - 1

            )
            imgui.set_next_item_width(-1.0)
            changed, selected = imgui.combo("System image", selected, choices)

            if changed:

                app.instance_form["image_id"] = identifiers[selected]

                if identifiers[selected] != "manual":

                    selected_image = next(

                        image
                        for image in app.installed_images
                        if image.id == identifiers[selected]

                    )
                    app.instance_form["version"] = selected_image.version
                    app.instance_form["architecture"] = selected_image.architecture

            selected_identifier = str(app.instance_form.get("image_id", "manual"))

            if selected_identifier != "manual":

                image = next(

                    item
                    for item in app.installed_images
                    if item.id == selected_identifier

                )
                imgui.spacing()
                app._key_value_table(

                    "selected-image",
                    (

                        ("Version", image.version),
                        ("API", str(image.api)),
                        ("Architecture", image.architecture),
                        ("Location", image.directory),

                    ),

                )
                imgui.text_colored(

                    palette(app.dark)["muted"],
                    "Private QCOW2 overlays will be created for this instance.",

                )

            else:

                for key, label in app.IMAGE_FIELDS:

                    imgui.push_id(key)
                    imgui.text_colored(palette(app.dark)["muted"], label.upper())
                    imgui.set_next_item_width(-88.0)
                    _, app.instance_form[key] = imgui.input_text_with_hint(

                        "##path",
                        "Select an image file",
                        str(app.instance_form[key]),

                    )
                    imgui.same_line()

                    if imgui.button("Browse", (78.0, 0.0)):

                        app.file_dialog = pfd.open_file(f"Select {label}")
                        app.file_dialog_target = key

                    imgui.pop_id()

            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item("Performance")

        if visible:

            app.instance_tab = "Performance"
            _, app.instance_form["cpus"] = imgui.input_int(

                "Virtual CPUs",
                int(app.instance_form["cpus"]),
                1,
                4,

            )
            _, app.instance_form["memory_mib"] = imgui.input_int(

                "Memory (MiB)",
                int(app.instance_form["memory_mib"]),
                256,
                1024,

            )
            _, app.instance_form["hdc_port"] = imgui.input_int(

                "HDC host port",
                int(app.instance_form["hdc_port"]),
                1,
                10,

            )
            accelerators = ("Auto", "KVM", "WHPX", "TCG")
            accelerator = (

                accelerators.index(app.instance_form["accelerator"])
                if app.instance_form["accelerator"] in accelerators
                else 0

            )
            _, accelerator = imgui.combo("Accelerator", accelerator, accelerators)
            app.instance_form["accelerator"] = accelerators[accelerator]
            imgui.end_tab_item()

        imgui.end_tab_bar()

    imgui.set_cursor_pos_y(

        max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 78.0)

    )
    imgui.separator()

    if app.modal_error:

        imgui.text_colored(palette(app.dark)["error"], app.modal_error)

    if imgui.button("Cancel", (90.0, 32.0)):

        app._close_modal()

    imgui.same_line()

    if app._primary_button("Save Instance", (126.0, 32.0)):

        app._save_instance_form()

    imgui.end_popup()

