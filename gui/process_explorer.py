from __future__ import annotations

import csv
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from harmony.hdc import open_hdc_shell


FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"
HEADER_MARKER = "__HARMONY_PROCESS_HEADER__"
DETAIL_MARKER = "__HARMONY_PROCESS_DETAIL__"
MAX_PROCESSES = 10_000
MAX_THREADS = 10_000
MAX_DESCRIPTORS = 10_000
PID_PATTERN = re.compile(r"^[1-9][0-9]*$")

LIST_COMMAND = r'''
clock=100
uptime=0
read -r uptime _ < /proc/uptime 2>/dev/null || true
printf '__HARMONY_PROCESS_HEADER__\037%s\037%s\036' "$clock" "$uptime"
while IFS=: read -r user _ uid _; do
    case "$uid" in
        ''|*[!0-9]*) continue ;;
    esac
    printf 'U\037%s\037%s\036' "$uid" "$user"
done < /etc/passwd
count=0
for process in /proc/[0-9]*; do
    test -r "$process/status" || continue
    pid=${process##*/}
    name=
    state=?
    ppid=0
    uid=0
    rss=0
    threads=0
    while IFS=: read -r key value; do
        value=${value#${value%%[![:space:]]*}}
        case "$key" in
            Name) name=$value ;;
            State) state=${value%%[[:space:]]*} ;;
            PPid) ppid=${value%%[[:space:]]*} ;;
            Uid) uid=${value%%[[:space:]]*} ;;
            VmRSS) rss=${value%%[[:space:]]*} ;;
            Threads) threads=${value%%[[:space:]]*} ;;
        esac
    done < "$process/status"
    ticks=0
    started=0
    if stat=$(cat "$process/stat" 2>/dev/null); then
        fields=${stat##*) }
        set -- $fields
        test "$#" -ge 20 && ticks=$((${12} + ${13})) && started=${20}
    fi
    command=$(xargs -0 printf '%s ' < "$process/cmdline" 2>/dev/null)
    test -n "$command" || command="[$name]"
    printf '%s\037%s\037%s\037%s\037%s\037%s\037%s\037%s\037%s\037%s\036' \
        "$pid" "$ppid" "$uid" "$name" "$state" "$rss" "$threads" "$ticks" "$started" "$command"
    count=$((count + 1))
    test "$count" -ge 10000 && break
done
exit 0
'''.strip()

DETAIL_COMMAND = r'''
pid={pid}
process=/proc/$pid
test -r "$process/status" || exit 44
name=
while IFS=: read -r key value; do
    value=${value#${value%%[![:space:]]*}}
    test "$key" = Name && name=$value
done < "$process/status"
command=$(xargs -0 printf '%s ' < "$process/cmdline" 2>/dev/null)
test -n "$command" || command="[$name]"
executable=$(readlink "$process/exe" 2>/dev/null || true)
cwd=$(readlink "$process/cwd" 2>/dev/null || true)
context=$(cat "$process/attr/current" 2>/dev/null)
maps=$(wc -l < "$process/maps" 2>/dev/null || printf '0')
printf '__HARMONY_PROCESS_DETAIL__\037%s\037%s\037%s\037%s\037%s\037%s\037%s\036' \
    "$pid" "$name" "$command" "$executable" "$cwd" "$context" "$maps"
count=0
for task in "$process"/task/[0-9]*; do
    test -r "$task/status" || continue
    tid=${task##*/}
    thread_name=
    thread_state=?
    while IFS=: read -r key value; do
        value=${value#${value%%[![:space:]]*}}
        case "$key" in
            Name) thread_name=$value ;;
            State) thread_state=${value%%[[:space:]]*} ;;
        esac
    done < "$task/status"
    ticks=0
    if stat=$(cat "$task/stat" 2>/dev/null); then
        fields=${stat##*) }
        set -- $fields
        test "$#" -ge 13 && ticks=$((${12} + ${13}))
    fi
    printf 'T\037%s\037%s\037%s\037%s\036' "$tid" "$thread_name" "$thread_state" "$ticks"
    count=$((count + 1))
    test "$count" -ge 10000 && break
done
count=0
for descriptor in "$process"/fd/[0-9]*; do
    test -e "$descriptor" || test -L "$descriptor" || continue
    number=${descriptor##*/}
    target=$(readlink "$descriptor" 2>/dev/null)
    printf 'F\037%s\037%s\036' "$number" "$target"
    count=$((count + 1))
    test "$count" -ge 10000 && break
done
exit 0
'''.strip()


def process_state_name(value: str) -> str:
    return {
        "R": "Running",
        "S": "Sleeping",
        "D": "Disk sleep",
        "I": "Idle",
        "T": "Stopped",
        "t": "Tracing stop",
        "Z": "Zombie",
        "X": "Dead",
        "x": "Dead",
        "K": "Wakekill",
        "W": "Waking",
        "P": "Parked",
    }.get(value, "Unknown")


@dataclass(frozen=True, slots=True)
class ProcessEntry:
    pid: int
    ppid: int
    uid: int
    user: str
    name: str
    state: str
    rss_bytes: int
    threads: int
    cpu_percent: float
    command: str

    @property
    def state_name(self) -> str:
        return process_state_name(self.state)

    def matches(self, query: str, state_filter: str) -> bool:
        if state_filter == "Running" and self.state != "R":
            return False
        if state_filter == "Sleeping" and self.state not in {"S", "D", "I"}:
            return False
        if state_filter == "Stopped" and self.state not in {"T", "t", "X", "x"}:
            return False
        if state_filter == "Zombie" and self.state != "Z":
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (str(self.pid), str(self.ppid), str(self.uid), self.user, self.name, self.command)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    processes: tuple[ProcessEntry, ...]
    users: int
    total_rss: int
    total_threads: int


@dataclass(frozen=True, slots=True)
class ProcessThread:
    tid: int
    name: str
    state: str
    cpu_seconds: float

    @property
    def state_name(self) -> str:
        return process_state_name(self.state)


@dataclass(frozen=True, slots=True)
class ProcessDescriptor:
    number: int
    target: str


@dataclass(frozen=True, slots=True)
class ProcessDetails:
    pid: int
    name: str
    command: str
    executable: str
    cwd: str
    context: str
    map_count: int
    threads: tuple[ProcessThread, ...]
    descriptors: tuple[ProcessDescriptor, ...]


class ProcessExplorerProvider:
    def __init__(self, binary: Path, port: int) -> None:
        self.binary = binary
        self.port = port
        self.clock_ticks = 100

    def load(self) -> ProcessSnapshot:
        result = open_hdc_shell(self.binary, self.port, [LIST_COMMAND])
        records = [record for record in result.stdout.split(RECORD_SEPARATOR) if record]
        if not records:
            raise RuntimeError("HarmonyOS did not return process metadata")
        header = records.pop(0).split(FIELD_SEPARATOR)
        if len(header) != 3 or header[0] != HEADER_MARKER:
            raise RuntimeError("HarmonyOS returned an invalid process header")
        try:
            clock_ticks = max(1, int(header[1]))
            uptime = max(0.0, float(header[2]))
        except ValueError as error:
            raise RuntimeError("HarmonyOS returned invalid process timing information") from error
        self.clock_ticks = clock_ticks
        users: dict[int, str] = {}
        processes: list[ProcessEntry] = []
        invalid = 0
        for record in records:
            columns = record.split(FIELD_SEPARATOR)
            if len(columns) == 3 and columns[0] == "U" and columns[1].isdecimal():
                users[int(columns[1])] = columns[2]
                continue
            if len(columns) != 10:
                invalid += 1
                continue
            pid, ppid, uid, name, state, rss, threads, ticks, started, command = columns
            values = (pid, ppid, uid, rss, threads, ticks, started)
            if not all(value.isdecimal() for value in values) or not name or len(state) != 1:
                invalid += 1
                continue
            elapsed = max(0.0, uptime - (int(started) / clock_ticks))
            cpu_percent = 0.0 if elapsed == 0.0 else (int(ticks) / clock_ticks) * 100.0 / elapsed
            numeric_uid = int(uid)
            processes.append(
                ProcessEntry(
                    int(pid),
                    int(ppid),
                    numeric_uid,
                    users.get(numeric_uid, uid),
                    name,
                    state,
                    int(rss) * 1024,
                    int(threads),
                    cpu_percent,
                    command.strip(),
                )
            )
        if invalid and not processes:
            raise RuntimeError(f"Unable to parse {invalid} process entries")
        if len(processes) > MAX_PROCESSES:
            raise RuntimeError(f"Process limit exceeded: {len(processes):,} entries")
        processes.sort(key=lambda item: item.pid)
        return ProcessSnapshot(
            tuple(processes),
            len({item.uid for item in processes}),
            sum(item.rss_bytes for item in processes),
            sum(item.threads for item in processes),
        )

    def details(self, process: ProcessEntry) -> ProcessDetails:
        pid = str(process.pid)
        if PID_PATTERN.fullmatch(pid) is None:
            raise ValueError("Invalid process identifier")
        command = DETAIL_COMMAND.replace("{pid}", shlex.quote(pid))
        result = open_hdc_shell(self.binary, self.port, [command])
        records = [record for record in result.stdout.split(RECORD_SEPARATOR) if record]
        if not records:
            raise RuntimeError(f"Process {pid} is no longer available")
        header = records.pop(0).split(FIELD_SEPARATOR)
        if len(header) != 8 or header[0] != DETAIL_MARKER or header[1] != pid:
            raise RuntimeError(f"HarmonyOS returned invalid details for process {pid}")
        threads: list[ProcessThread] = []
        descriptors: list[ProcessDescriptor] = []
        invalid = 0
        for record in records:
            columns = record.split(FIELD_SEPARATOR)
            if columns[0] == "T" and len(columns) == 5 and columns[1].isdecimal() and columns[4].isdecimal():
                threads.append(ProcessThread(int(columns[1]), columns[2], columns[3], int(columns[4]) / self.clock_ticks))
            elif columns[0] == "F" and len(columns) == 3 and columns[1].isdecimal():
                descriptors.append(ProcessDescriptor(int(columns[1]), columns[2]))
            else:
                invalid += 1
        if invalid and not threads and not descriptors:
            raise RuntimeError(f"Unable to parse details for process {pid}")
        if len(threads) > MAX_THREADS or len(descriptors) > MAX_DESCRIPTORS:
            raise RuntimeError(f"Process {pid} exceeded the detail entry limit")
        threads.sort(key=lambda item: item.tid)
        descriptors.sort(key=lambda item: item.number)
        try:
            map_count = int(header[7])
        except ValueError:
            map_count = 0
        return ProcessDetails(
            int(header[1]),
            header[2],
            header[3].strip(),
            header[4],
            header[5],
            header[6],
            map_count,
            tuple(threads),
            tuple(descriptors),
        )

    @staticmethod
    def export_csv(destination: Path, snapshot: ProcessSnapshot) -> Path:
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".csv":
            destination = destination.with_suffix(".csv")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("pid", "ppid", "uid", "user", "name", "state", "cpu_percent", "rss_bytes", "threads", "command"))
            for process in snapshot.processes:
                writer.writerow(
                    (
                        process.pid,
                        process.ppid,
                        process.uid,
                        process.user,
                        process.name,
                        process.state_name,
                        f"{process.cpu_percent:.2f}",
                        process.rss_bytes,
                        process.threads,
                        process.command,
                    )
                )
        return destination
