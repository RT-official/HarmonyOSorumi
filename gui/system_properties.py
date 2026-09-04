from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from harmony.hdc import open_hdc_shell

# Cada marcador separa uma fonte coletada pelo mesmo processo HDC. Isso evita
# abrir várias sessões apenas para consultar dados pequenos do mesmo guest.
SECTION_PATTERN = re.compile(r"^__HARMONY_PROPERTY_SECTION_([A-Z]+)__$")

SECURITY_KEYWORDS = (

    "security",
    "secure",
    "selinux",
    "sandbox",
    "developermode",

)

SERVICE_PREFIXES = (

    "bootevent.",
    "init.svc.",

)

MAX_PROPERTIES = 10_000

# O comando param pertence ao HarmonyOS e expõe os parâmetros observados no
# emulador oficial. As demais fontes complementam serviços, mounts, segurança
# e namespaces sem escrever ou alterar qualquer estado dentro do guest.
COLLECT_COMMAND = r'''
printf '__HARMONY_PROPERTY_SECTION_PARAMETERS__\n'
param get 2>/dev/null || true
printf '__HARMONY_PROPERTY_SECTION_SERVICES__\n'
hidumper -ls 2>/dev/null || true
printf '__HARMONY_PROPERTY_SECTION_MOUNTS__\n'
cat /proc/mounts 2>/dev/null || true
printf '__HARMONY_PROPERTY_SECTION_SECURITY__\n'
selinux=$(getenforce 2>/dev/null || printf 'Unknown')
pid1_context=$(cat /proc/1/attr/current 2>/dev/null || printf 'Unknown')
printf 'SELINUX=%s\n' "$selinux"
printf 'PID1_CONTEXT=%s\n' "$pid1_context"
printf '__HARMONY_PROPERTY_SECTION_SYSTEM__\n'
kernel=$(uname -a 2>/dev/null || true)
command_line=$(cat /proc/cmdline 2>/dev/null || true)
printf 'KERNEL=%s\n' "$kernel"
printf 'COMMAND_LINE=%s\n' "$command_line"
printf '__HARMONY_PROPERTY_SECTION_NAMESPACES__\n'
for namespace in /proc/1/ns/*; do
    test -L "$namespace" || continue
    name=${namespace##*/}
    target=$(readlink "$namespace" 2>/dev/null || true)
    printf '%s=%s\n' "$name" "$target"
done
'''.strip()


@dataclass(frozen=True, slots=True)
class SystemProperty:
    """Representa um valor coletado de uma fonte somente leitura do guest."""

    namespace: str
    key: str
    value: str
    source: str

    def matches(self, query: str, namespace: str,) -> bool:

        if namespace != "All namespaces" and self.namespace != namespace:

            return False

        value = query.strip().casefold()

        if not value:

            return True

        fields = (

            self.namespace,
            self.key,
            self.value,
            self.source,

        )

        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class SystemPropertySnapshot:
    """Mantém uma leitura consistente das fontes disponíveis no guest."""

    properties: tuple[SystemProperty, ...]
    sources: tuple[str, ...]


class SystemPropertyProvider:
    """Coleta parâmetros e informações de runtime por uma sessão HDC."""

    def __init__(self, binary: Path, port: int,) -> None:

        self.binary = binary
        self.port = port

    def load(self,) -> SystemPropertySnapshot:

        result = open_hdc_shell(

            self.binary,
            self.port,
            [COLLECT_COMMAND],

        )
        sections = self._sections(result.stdout)

        if "PARAMETERS" not in sections:

            raise RuntimeError("HarmonyOS did not return the system property sections")

        properties = [

            *self._parameters(sections.get("PARAMETERS", ())),
            *self._services(sections.get("SERVICES", ())),
            *self._mounts(sections.get("MOUNTS", ())),
            *self._pairs(

                sections.get("SECURITY", ()),
                "Security",
                "guest security state",

            ),
            *self._pairs(

                sections.get("SYSTEM", ()),
                "System",
                "guest runtime",

            ),
            *self._pairs(

                sections.get("NAMESPACES", ()),
                "System",
                "/proc/1/ns",

            ),

        ]

        if not properties:

            raise RuntimeError("HarmonyOS did not return any system properties")

        if len(properties) > MAX_PROPERTIES:

            raise RuntimeError(f"System property limit exceeded: {len(properties):,} entries")

        properties.sort(

            key=lambda item: (

                item.namespace,
                item.key.casefold(),
                item.value.casefold(),

            )

        )
        sources = tuple(dict.fromkeys(item.source for item in properties))

        return SystemPropertySnapshot(tuple(properties), sources)

    @staticmethod
    def export_csv(destination: Path, snapshot: SystemPropertySnapshot,) -> Path:

        destination = destination.expanduser().resolve()

        if destination.suffix.casefold() != ".csv":

            destination = destination.with_suffix(".csv")

        destination.parent.mkdir(parents=True, exist_ok=True)

        with destination.open("w", newline="", encoding="utf-8") as output:

            writer = csv.writer(output)
            writer.writerow(("namespace", "key", "value", "source"))

            for item in snapshot.properties:

                writer.writerow(

                    (

                        item.namespace,
                        item.key,
                        item.value,
                        item.source,

                    )

                )

        return destination

    @staticmethod
    def _sections(output: str,) -> dict[str, tuple[str, ...]]:

        sections: dict[str, list[str]] = {}
        current = ""

        for line in output.splitlines():

            marker = SECTION_PATTERN.match(line.strip())

            if marker is not None:

                current = marker.group(1)
                sections.setdefault(current, [])

                continue

            if current:

                sections[current].append(line.rstrip())

        return {

            name: tuple(lines)
            for name, lines in sections.items()

        }

    @classmethod
    def _parameters(cls, lines: tuple[str, ...],) -> list[SystemProperty]:

        properties: list[SystemProperty] = []

        for line in lines:

            content = line.strip()

            if " = " not in content:

                continue

            key, value = content.split(" = ", 1)
            normalized = key.casefold()
            namespace = "System"

            if normalized.startswith(SERVICE_PREFIXES):

                namespace = "Services"

            elif any(keyword in normalized for keyword in SECURITY_KEYWORDS):

                namespace = "Security"

            properties.append(

                SystemProperty(

                    namespace,
                    key,
                    value,
                    "param get",

                )

            )

        return properties

    @staticmethod
    def _services(lines: tuple[str, ...],) -> list[SystemProperty]:

        services: list[SystemProperty] = []

        for line in lines:

            content = line.strip()

            if not content or content == "System ability list:":

                continue

            for service in content.split():

                services.append(

                    SystemProperty(

                        "Services",
                        service,
                        "Registered",
                        "hidumper -ls",

                    )

                )

        return services

    @classmethod
    def _mounts(cls, lines: tuple[str, ...],) -> list[SystemProperty]:

        mounts: list[SystemProperty] = []

        for line in lines:

            columns = line.split()

            if len(columns) < 4:

                continue

            device, mount_point, filesystem, options = columns[:4]
            device = cls._unescape_mount_field(device)
            mount_point = cls._unescape_mount_field(mount_point)
            value = f"{device} ({filesystem}, {options})"
            mounts.append(

                SystemProperty(

                    "Mounts",
                    mount_point,
                    value,
                    "/proc/mounts",

                )

            )

        return mounts

    @staticmethod
    def _pairs(lines: tuple[str, ...], namespace: str, source: str,) -> list[SystemProperty]:

        properties: list[SystemProperty] = []

        for line in lines:

            if "=" not in line:

                continue

            key, value = line.split("=", 1)
            key = key.strip()

            if key:

                properties.append(

                    SystemProperty(

                        namespace,
                        key,
                        value.strip(),
                        source,

                    )

                )

        return properties

    @staticmethod
    def _unescape_mount_field(value: str,) -> str:

        replacements = {

            r"\040": " ",
            r"\011": "\t",
            r"\012": "\n",
            r"\134": "\\",

        }

        for escaped, character in replacements.items():

            value = value.replace(escaped, character)

        return value
