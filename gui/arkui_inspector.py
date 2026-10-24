from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from harmony.hdc import open_hdc_shell, receive_hdc_file


# O dumpLayout representa o retângulo como [left,top][right,bottom], usando
# as coordenadas lógicas entregues ao uiInput pelo próprio HarmonyOS.
BOUNDS_PATTERN = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
MAX_NODES = 10_000
MAX_DEPTH = 128
REMOTE_LAYOUT = "/data/local/tmp/harmony-arkui-layout.json"


def _boolean(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if not value.strip():
            return default
        return value.casefold() == "true"
    if isinstance(value, (int, float)):
        return bool(value)
    return default


@dataclass(frozen=True, slots=True)
class ArkUiBounds:
    """Representa a área interativa publicada pelo serviço uitest."""
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def text(self) -> str:
        return f"[{self.left},{self.top}][{self.right},{self.bottom}]"


@dataclass(frozen=True, slots=True)
class ArkUiNode:
    """Normaliza um componente sem descartar os atributos originais."""
    key: str
    parent: str
    depth: int
    position: int
    node_type: str
    component_id: str
    text: str
    description: str
    bundle: str
    window_id: str
    bounds: ArkUiBounds | None
    enabled: bool
    visible: bool
    clickable: bool
    long_clickable: bool
    scrollable: bool
    checkable: bool
    checked: bool
    focused: bool
    selected: bool
    attributes: dict[str, Any]

    @property
    def label(self) -> str:
        return self.text or self.description or self.component_id or self.node_type

    @property
    def state(self) -> str:
        values: list[str] = []
        if self.focused:
            values.append("Focused")
        if self.selected:
            values.append("Selected")
        if self.checked:
            values.append("Checked")
        if not self.enabled:
            values.append("Disabled")
        return ", ".join(values) or "Enabled"

    def matches(self, query: str, view: str) -> bool:
        if view == "Clickable" and not self.clickable:
            return False
        if view == "Enabled" and not self.enabled:
            return False
        if view == "Visible" and not self.visible:
            return False
        if view == "Text inputs" and self.node_type not in {"TextInput", "TextArea", "Search"}:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (self.node_type, self.component_id, self.text, self.description, self.bundle, self.window_id)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class ArkUiSnapshot:
    """Mantém a árvore original e a visão plana utilizada pela interface."""
    captured_at: str
    bundle: str
    windows: int
    nodes: tuple[ArkUiNode, ...]
    raw: dict[str, Any] | list[Any]


class ArkUiInspectorProvider:
    """Consulta a hierarquia ArkUI e executa somente ações suportadas pelo uitest."""
    def __init__(self, binary: Path, port: int) -> None:
        self.binary = binary
        self.port = port

    def inspect(self, bundle: str = "", include_fonts: bool = False, separate_windows: bool = False) -> ArkUiSnapshot:
        options = ["-m", "false" if separate_windows else "true"]
        if include_fonts:
            options.append("-a")
        if bundle.strip():
            options.extend(("-b", shlex.quote(bundle.strip())))
        # O timeout no guest evita deixar o agente preso quando o SceneBoard
        # ainda está inicializando. O HDC possui um segundo limite no host.
        command = (
            f"rm -f {REMOTE_LAYOUT}; "
            f"timeout 12s uitest dumpLayout -p {REMOTE_LAYOUT} {' '.join(options)} >/dev/null 2>&1; "
            f"status=$?; test -s {REMOTE_LAYOUT} && cat {REMOTE_LAYOUT}; exit $status"
        )
        try:
            result = open_hdc_shell(self.binary, self.port, [command])
        except Exception as error:
            raise RuntimeError(
                "HarmonyOS did not return the ArkUI hierarchy. The uitest service may be unavailable; "
                "wait for SceneBoard to finish loading and refresh again."
            ) from error
        try:
            raw = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError("HarmonyOS returned an invalid ArkUI hierarchy") from error
        if not isinstance(raw, (dict, list)):
            raise RuntimeError("HarmonyOS returned an unsupported ArkUI hierarchy")
        nodes = self._nodes(raw)
        if not nodes:
            raise RuntimeError("HarmonyOS returned an empty ArkUI hierarchy")
        bundles = [node.bundle for node in nodes if node.bundle]
        windows = {node.window_id for node in nodes if node.window_id}
        return ArkUiSnapshot(
            time.strftime("%Y-%m-%d %H:%M:%S"),
            bundles[0] if bundles else bundle.strip(),
            len(windows) or 1,
            tuple(nodes),
            raw,
        )

    def perform(self, node: ArkUiNode, action: str, text: str = "") -> None:
        if node.bounds is None or node.bounds.width <= 0 or node.bounds.height <= 0:
            raise ValueError("The selected component has no usable bounds")
        x, y = node.bounds.center
        commands = {
            "click": f"uitest uiInput click {x} {y}",
            "double-click": f"uitest uiInput doubleClick {x} {y}",
            "long-click": f"uitest uiInput longClick {x} {y}",
            "input-text": f"uitest uiInput inputText {x} {y} {shlex.quote(text)}",
        }
        command = commands.get(action)
        if command is None:
            raise ValueError(f"Unsupported ArkUI action: {action}")
        if action == "input-text" and not text:
            raise ValueError("Input text is required")
        open_hdc_shell(self.binary, self.port, [command])

    def set_property(self, node: ArkUiNode, name: str, value: str) -> None:
        """Altera estados alcançáveis por ações, sem simular escrita em atributos somente leitura."""
        property_name = name.strip().casefold()
        if property_name == "text":
            if node.node_type not in {"TextInput", "TextArea", "Search"}:
                raise ValueError("Text can only be changed on an editable ArkUI input")
            self.perform(node, "input-text", value)
            return
        if property_name not in {"checked", "focused", "selected"}:
            raise ValueError(f"ArkUI property is read-only through uitest: {name}")
        expected = value.strip().casefold() in {"1", "true", "yes", "on"}
        current = {
            "checked": node.checked,
            "focused": node.focused,
            "selected": node.selected,
        }[property_name]
        if current == expected:
            return
        if property_name == "checked" and not node.checkable:
            raise ValueError("The selected component is not checkable")
        if property_name == "focused" and not expected:
            raise ValueError("uitest cannot explicitly remove focus from a component")
        self.perform(node, "click")

    def capture(self, node: ArkUiNode, destination: Path) -> Path:
        """Salva a tela e destaca os bounds exatos fornecidos pelo dumpLayout."""
        if node.bounds is None:
            raise ValueError("The selected component has no bounds")
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".png":
            destination = destination.with_suffix(".png")
        destination.parent.mkdir(parents=True, exist_ok=True)
        remote = f"/data/local/tmp/harmony-arkui-{time.time_ns()}.png"
        try:
            open_hdc_shell(self.binary, self.port, [f"uitest screenCap -p {remote} -d 0"])
            receive_hdc_file(self.binary, self.port, remote, destination)
        finally:
            try:
                open_hdc_shell(self.binary, self.port, [f"rm -f {remote}"])
            except Exception:
                pass
        with Image.open(destination) as source:
            image = source.convert("RGB")
        draw = ImageDraw.Draw(image)
        bounds = node.bounds
        draw.rectangle((bounds.left, bounds.top, bounds.right, bounds.bottom), outline=(220, 20, 60), width=4)
        label = node.component_id or node.node_type
        top = max(0, bounds.top - 24)
        draw.rectangle((bounds.left, top, min(image.width, bounds.left + max(90, len(label) * 8)), bounds.top), fill=(220, 20, 60))
        draw.text((bounds.left + 4, top + 4), label, fill=(255, 255, 255))
        image.save(destination, format="PNG")
        return destination

    @staticmethod
    def export_json(destination: Path, snapshot: ArkUiSnapshot) -> Path:
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".json":
            destination = destination.with_suffix(".json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        content = {
            "captured_at": snapshot.captured_at,
            "bundle": snapshot.bundle,
            "windows": snapshot.windows,
            "nodes": [asdict(node) for node in snapshot.nodes],
            "hierarchy": snapshot.raw,
        }
        destination.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return destination

    @classmethod
    def _nodes(cls, raw: dict[str, Any] | list[Any]) -> list[ArkUiNode]:
        nodes: list[ArkUiNode] = []

        def visit(value: Any, parent: str, depth: int, position: int, inherited_bundle: str = "", inherited_window: str = "") -> None:
            if len(nodes) >= MAX_NODES:
                raise RuntimeError(f"ArkUI node limit reached: {MAX_NODES:,}")
            if depth > MAX_DEPTH:
                raise RuntimeError(f"ArkUI hierarchy depth limit reached: {MAX_DEPTH}")
            if isinstance(value, list):
                for index, child in enumerate(value):
                    visit(child, parent, depth, index, inherited_bundle, inherited_window)
                return
            if not isinstance(value, dict):
                return
            attributes = value.get("attributes", value)
            if not isinstance(attributes, dict):
                attributes = {}
            bundle = str(attributes.get("bundleName") or inherited_bundle)
            window = str(
                attributes.get("hostWindowId")
                or attributes.get("windowId")
                or attributes.get("windowID")
                or inherited_window
            )
            bounds = cls._bounds(attributes.get("bounds") or attributes.get("boundsInScreen"))
            key = f"{parent}.{position}" if parent else str(position)
            node = ArkUiNode(
                key=key,
                parent=parent,
                depth=depth,
                position=len(nodes),
                node_type=str(attributes.get("type") or attributes.get("componentType") or "Node"),
                component_id=str(attributes.get("id") or attributes.get("componentId") or attributes.get("accessibilityId") or ""),
                text=str(attributes.get("text") or ""),
                description=str(attributes.get("description") or attributes.get("contentDescription") or ""),
                bundle=bundle,
                window_id=window,
                bounds=bounds,
                enabled=_boolean(attributes.get("enabled"), True),
                visible=_boolean(attributes.get("visible"), True),
                clickable=_boolean(attributes.get("clickable")),
                long_clickable=_boolean(attributes.get("longClickable")),
                scrollable=_boolean(attributes.get("scrollable")),
                checkable=_boolean(attributes.get("checkable")),
                checked=_boolean(attributes.get("checked")),
                focused=_boolean(attributes.get("focused")),
                selected=_boolean(attributes.get("selected")),
                attributes={str(name): item for name, item in attributes.items()},
            )
            nodes.append(node)
            children = value.get("children", ())
            if isinstance(children, list):
                for index, child in enumerate(children):
                    visit(child, key, depth + 1, index, bundle, window)

        visit(raw, "", 0, 0)
        return nodes

    @staticmethod
    def _bounds(value: Any) -> ArkUiBounds | None:
        if isinstance(value, dict):
            try:
                return ArkUiBounds(int(value["left"]), int(value["top"]), int(value["right"]), int(value["bottom"]))
            except (KeyError, TypeError, ValueError):
                return None
        match = BOUNDS_PATTERN.fullmatch(str(value or ""))
        if match is None:
            return None
        left, top, right, bottom = (int(item) for item in match.groups())
        return ArkUiBounds(left, top, right, bottom)
