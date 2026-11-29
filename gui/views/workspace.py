from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, one_line, timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1160.0, 740.0)):

        return

    session = app._current_workspace_session()
    session_artifacts = tuple(

        artifact
        for artifact in app.workspace_snapshot.artifacts
        if session is not None and artifact.session_id == session.id

    )
    total_size = sum(artifact.size for artifact in session_artifacts)

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Keep copied research artifacts and notes together in persistent local sessions.",

    )
    imgui.begin_child(

        "workspace-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("SESSIONS", str(len(app.workspace_snapshot.sessions))),
        ("ARTIFACTS", str(len(session_artifacts))),
        ("USED SPACE", format_bytes(total_size)),

    )

    if imgui.begin_table("workspace-summary-values", 4):

        imgui.table_next_row()

        for index, (label, value) in enumerate(values):

            imgui.table_set_column_index(index)
            imgui.text_colored(palette(app.dark)["muted"], label)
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
    imgui.same_line(app._right_x(64.0))

    if imgui.button(f"{fa.ICON_FA_PLUS}  New", (64.0, 0.0)):

        app.workspace_mode = "new-session"
        app.workspace_form = {

            "name": "",
            "description": "",
            "tags": "",

        }
        app.workspace_error = ""

    imgui.separator()

    for index, item in enumerate(app.workspace_snapshot.sessions):

        selected = index == app.workspace_session_index

        if imgui.selectable(

            f"{item.name}##workspace-session-{item.id}",
            selected,

        )[0]:

            app.workspace_session_index = index
            app.workspace_selected = None
            app.workspace_mode = ""
            app.workspace_error = ""
            app._filter_workspace_artifacts(spec)

        imgui.text_colored(

            palette(app.dark)["muted"],
            timestamp(item.updated_at),

        )

    if not app.workspace_snapshot.sessions:

        imgui.text_colored(palette(app.dark)["muted"], "No sessions yet")

    if session is not None:

        imgui.separator()

        if session.description:

            imgui.text_wrapped(session.description)

        if session.tags:

            imgui.text_colored(palette(app.dark)["muted"], session.tags)

    imgui.end_child()
    imgui.same_line()

    imgui.begin_child(

        "workspace-artifacts",
        (0.0, -48.0),
        imgui.ChildFlags_.borders,

    )

    if app.workspace_mode == "new-session":

        app._render_workspace_session_form(instance)

    elif app.workspace_mode == "new-note":

        app._render_workspace_note_form()

    elif app.workspace_mode == "delete-session" and session is not None:

        imgui.text_colored(

            palette(app.dark)["error"],
            f"Delete {session.name} and all copied artifacts?",

        )

        if app._primary_button("Delete Session", (126.0, 30.0)):

            app._delete_workspace_session(session)

        imgui.same_line()

        if imgui.button("Cancel", (78.0, 30.0)):

            app.workspace_mode = ""

        imgui.separator()

    elif app.workspace_mode == "delete-artifact" and app.workspace_selected is not None:

        imgui.text_colored(

            palette(app.dark)["error"],
            f"Remove {app.workspace_selected.name} from this workspace?",

        )

        if app._primary_button("Remove Artifact", (132.0, 30.0)):

            app._delete_workspace_artifact(app.workspace_selected)

        imgui.same_line()

        if imgui.button("Cancel", (78.0, 30.0)):

            app.workspace_mode = ""

        imgui.separator()

    imgui.begin_disabled(session is None or app.workspace_busy)
    filter_width = max(220.0, imgui.get_content_region_avail().x - 520.0)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "ARTIFACT")
    imgui.set_next_item_width(filter_width)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##workspace-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "TYPE")
    imgui.set_next_item_width(150.0)
    kind_changed, app.research_option = imgui.combo(

        "##workspace-kind",
        app.research_option,
        spec.options,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "IMPORT TAGS")
    imgui.set_next_item_width(150.0)
    _, app.workspace_import_tags = imgui.input_text_with_hint(

        "##workspace-import-tags",
        "Optional tags",
        app.workspace_import_tags,

    )
    imgui.end_group()

    if changed or kind_changed:

        app._filter_workspace_artifacts(spec)

    imgui.same_line()
    imgui.begin_group()
    imgui.text(" ")

    if imgui.button(f"{fa.ICON_FA_PLUS}  Import", (88.0, 0.0)):

        app.file_dialog = pfd.open_file("Import research artifact")
        app.file_dialog_target = ("workspace-import", "artifact")

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_PENCIL_ALT}  Note", (82.0, 0.0)):

        app.workspace_mode = "new-note"
        app.workspace_form = {

            "title": "",
            "content": "",
            "tags": "",

        }
        app.workspace_error = ""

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

        for artifact in app.workspace_artifacts:

            imgui.table_next_row()
            imgui.table_next_column()
            selected = (

                app.workspace_selected is not None
                and artifact.id == app.workspace_selected.id

            )

            if imgui.selectable(

                f"{artifact.name}##workspace-{artifact.id}",
                selected,
                imgui.SelectableFlags_.span_all_columns,
                ImVec2(0.0, 26.0),

            )[0]:

                app.workspace_selected = artifact
                app.workspace_mode = ""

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

    selected = app.workspace_selected

    if selected is not None:

        imgui.text(selected.name)
        imgui.text_colored(

            palette(app.dark)["muted"],
            f"SHA-256  {selected.sha256}",

        )

    elif session is None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Create a research session to begin.",

        )

    else:

        imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)

    imgui.begin_disabled(selected is None)

    if imgui.button("Open", (70.0, 28.0)) and selected is not None:

        app.backend.open_path(app.backend.research_artifact_path(selected))

    imgui.same_line()

    if imgui.button("Remove", (78.0, 28.0)):

        app.workspace_mode = "delete-artifact"

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(session is None)

    if imgui.button("Open Folder", (102.0, 28.0)) and session is not None:

        app.backend.open_path(app.backend.research_session_directory(session))

    imgui.same_line()

    if imgui.button("Export Index", (102.0, 28.0)) and session is not None:

        destination = (

            app.backend.research_session_directory(session)
            / f"{session.id}-index.json"

        )
        app.file_dialog = pfd.save_file(

            "Export research session index",
            str(destination),

        )
        app.file_dialog_target = ("workspace-manifest", "export")

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_TRASH}  Session", (92.0, 28.0)):

        app.workspace_mode = "delete-session"

    imgui.end_disabled()

    if app.workspace_error:

        imgui.same_line()
        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(app.workspace_error, 100),

        )

    imgui.end_child()

    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()


def render_session_form(app: HarmonyEmulatorApp, instance: InstanceRecord,) -> None:

    form = app.workspace_form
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

    if app._primary_button("Create", (76.0, 0.0)):

        app._create_workspace_session(instance)

    imgui.same_line()

    if imgui.button("Cancel", (72.0, 0.0)):

        app.workspace_mode = ""

    imgui.separator()


def render_note_form(app: HarmonyEmulatorApp,) -> None:

    form = app.workspace_form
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

    if app._primary_button("Save Note", (88.0, 0.0)):

        app._add_workspace_note()

    imgui.same_line()

    if imgui.button("Cancel", (72.0, 0.0)):

        app.workspace_mode = ""

    _, form["content"] = imgui.input_text_multiline(

        "##workspace-note-content",
        form.get("content", ""),
        (-1.0, 72.0),

    )
    imgui.separator()
