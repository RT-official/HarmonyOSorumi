from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.provisioning import TELEPORT_RESOLUTION

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1120.0, 720.0)):

        return

    active = app._is_active(instance)
    profile = (

        app.provisioning_profiles[app.provisioning_selected]
        if 0 <= app.provisioning_selected < len(app.provisioning_profiles)
        else None

    )

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Save and apply repeatable guest locale, network, ArkWeb and wallpaper configuration.",

    )
    imgui.begin_child(

        "provision-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PROFILES", str(len(app.provisioning_profiles))),
        ("DISPLAY", f"{TELEPORT_RESOLUTION} fixed"),
        ("RUNTIME", "Running" if active else "Stopped"),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("provision-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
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
    imgui.same_line(app._right_x(58.0))

    if imgui.button(f"{fa.ICON_FA_PLUS}  New", (58.0, 0.0)):

        app.provisioning_selected = -1
        app._new_provisioning_form()

    imgui.separator()
    _, app.research_filter = imgui.input_text_with_hint(

        "##provision-filter",
        "Filter profiles",
        app.research_filter,

    )
    query = app.research_filter.strip().casefold()

    for index, item in enumerate(app.provisioning_profiles):

        searchable = f"{item.name} {item.language} {item.locale} {item.timezone}".casefold()

        if query and query not in searchable:

            continue

        if imgui.selectable(

            f"{item.name}##profile-{item.id}",
            index == app.provisioning_selected,

        )[0]:

            app._select_provisioning_profile(index)

        imgui.text_colored(

            palette(app.dark)["muted"],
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
    form = app.provisioning_form
    imgui.begin_disabled(app.provisioning_busy)
    imgui.text_colored(palette(app.dark)["muted"], "NAME")
    imgui.set_next_item_width(-1.0)
    _, form["name"] = imgui.input_text(

        "##provision-name",
        str(form.get("name", "")),

    )

    field_width = max(190.0, (imgui.get_content_region_avail().x - 24.0) / 3.0)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "LANGUAGE")
    imgui.set_next_item_width(field_width)
    _, form["language"] = imgui.input_text(

        "##provision-language",
        str(form.get("language", "en-Latn-US")),

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "LOCALE")
    imgui.set_next_item_width(field_width)
    _, form["locale"] = imgui.input_text(

        "##provision-locale",
        str(form.get("locale", "en-Latn-CN")),

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "TIMEZONE")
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
    imgui.text_colored(palette(app.dark)["muted"], "WALLPAPERS")

    for key, label in (("wallpaper_home", "Home screen"), ("wallpaper_lock", "Lock screen")):

        imgui.set_next_item_width(-92.0)
        _, form[key] = imgui.input_text_with_hint(

            f"##{key}",
            label,
            str(form.get(key, "")),

        )
        imgui.same_line()

        if imgui.button(f"Browse##{key}", (80.0, 0.0)):

            app.file_dialog = pfd.open_file(

                f"Select {label.lower()} wallpaper",
                filters=["JPEG files", "*.jpg *.jpeg"],

            )
            app.file_dialog_target = ("provision-wallpaper", key)

    imgui.text_colored(

        palette(app.dark)["muted"],
        "Leave both wallpaper paths empty to preserve the current guest files.",

    )
    imgui.end_disabled()

    if app.provisioning_error:

        imgui.text_colored(palette(app.dark)["error"], app.provisioning_error)

    elif app.provisioning_progress:

        imgui.text_colored(palette(app.dark)["muted"], app.provisioning_progress)

    elif profile is not None and profile.last_applied:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Last applied: {profile.last_applied}",

        )

    imgui.end_child()
    imgui.begin_disabled(app.provisioning_busy)

    if imgui.button(f"{fa.ICON_FA_SAVE}  Save", (84.0, 30.0)):

        app._save_provisioning_profile()

    imgui.same_line()
    imgui.begin_disabled(profile is None)

    if imgui.button(f"{fa.ICON_FA_TRASH}  Delete", (84.0, 30.0)) and profile is not None:

        app._delete_provisioning_profile(profile.id)

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(not active)

    if app._primary_button(

        f"{fa.ICON_FA_PLAY}  Apply Profile",
        (112.0, 30.0),

    ):

        app._apply_provisioning_profile()

    imgui.end_disabled()
    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()
