from __future__ import annotations

import csv
import ipaddress
import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from gui.syscall_decode import decode_arguments, decode_result
from harmony.hdc import connect_hdc, hdc_target, open_hdc_shell


TRACE_INSTANCE = "harmony-syscalls"
TRACE_ROOT = f"/sys/kernel/tracing/instances/{TRACE_INSTANCE}"

# A ordem acompanha arch/x86/entry/syscalls/syscall_64.tbl. Manter o catálogo
# local evita depender dos headers do host, que não existem em toda instalação.
_SYSCALL_SEQUENCE = """

read write open close stat fstat lstat poll lseek mmap mprotect munmap brk
rt_sigaction rt_sigprocmask rt_sigreturn ioctl pread64 pwrite64 readv writev
access pipe select sched_yield mremap msync mincore madvise shmget shmat shmctl
dup dup2 pause nanosleep getitimer alarm setitimer getpid sendfile socket connect
accept sendto recvfrom sendmsg recvmsg shutdown bind listen getsockname getpeername
socketpair setsockopt getsockopt clone fork vfork execve exit wait4 kill uname
semget semop semctl shmdt msgget msgsnd msgrcv msgctl fcntl flock fsync fdatasync
truncate ftruncate getdents getcwd chdir fchdir rename mkdir rmdir creat link unlink
symlink readlink chmod fchmod chown fchown lchown umask gettimeofday getrlimit
getrusage sysinfo times ptrace getuid syslog getgid setuid setgid geteuid getegid
setpgid getppid getpgrp setsid setreuid setregid getgroups setgroups setresuid
getresuid setresgid getresgid getpgid setfsuid setfsgid getsid capget capset
rt_sigpending rt_sigtimedwait rt_sigqueueinfo rt_sigsuspend sigaltstack utime mknod
uselib personality ustat statfs fstatfs sysfs getpriority setpriority sched_setparam
sched_getparam sched_setscheduler sched_getscheduler sched_get_priority_max
sched_get_priority_min sched_rr_get_interval mlock munlock mlockall munlockall
vhangup modify_ldt pivot_root _sysctl prctl arch_prctl adjtimex setrlimit chroot
sync acct settimeofday mount umount2 swapon swapoff reboot sethostname setdomainname
iopl ioperm create_module init_module delete_module get_kernel_syms query_module
quotactl nfsservctl getpmsg putpmsg afs_syscall tuxcall security gettid readahead
setxattr lsetxattr fsetxattr getxattr lgetxattr fgetxattr listxattr llistxattr
flistxattr removexattr lremovexattr fremovexattr tkill time futex sched_setaffinity
sched_getaffinity set_thread_area io_setup io_destroy io_getevents io_submit
io_cancel get_thread_area lookup_dcookie epoll_create epoll_ctl_old epoll_wait_old
remap_file_pages getdents64 set_tid_address restart_syscall semtimedop fadvise64
timer_create timer_settime timer_gettime timer_getoverrun timer_delete clock_settime
clock_gettime clock_getres clock_nanosleep exit_group epoll_wait epoll_ctl tgkill
utimes vserver mbind set_mempolicy get_mempolicy mq_open mq_unlink mq_timedsend
mq_timedreceive mq_notify mq_getsetattr kexec_load waitid add_key request_key keyctl
ioprio_set ioprio_get inotify_init inotify_add_watch inotify_rm_watch migrate_pages
openat mkdirat mknodat fchownat futimesat newfstatat unlinkat renameat linkat
symlinkat readlinkat fchmodat faccessat pselect6 ppoll unshare set_robust_list
get_robust_list splice tee sync_file_range vmsplice move_pages utimensat
epoll_pwait signalfd timerfd_create eventfd fallocate timerfd_settime
timerfd_gettime accept4 signalfd4 eventfd2 epoll_create1 dup3 pipe2 inotify_init1
preadv pwritev rt_tgsigqueueinfo perf_event_open recvmmsg fanotify_init
fanotify_mark prlimit64 name_to_handle_at open_by_handle_at clock_adjtime syncfs
sendmmsg setns getcpu process_vm_readv process_vm_writev kcmp finit_module
sched_setattr sched_getattr renameat2 seccomp getrandom memfd_create kexec_file_load
bpf execveat userfaultfd membarrier mlock2 copy_file_range preadv2 pwritev2
pkey_mprotect pkey_alloc pkey_free statx io_pgetevents rseq

""".split()

SYSCALL_NAMES = {number: name for number, name in enumerate(_SYSCALL_SEQUENCE)}
SYSCALL_NAMES.update(
    {
    
        424: "pidfd_send_signal", 425: "io_uring_setup", 426: "io_uring_enter",
        427: "io_uring_register", 428: "open_tree", 429: "move_mount",
        430: "fsopen", 431: "fsconfig", 432: "fsmount", 433: "fspick",
        434: "pidfd_open", 435: "clone3", 436: "close_range", 437: "openat2",
        438: "pidfd_getfd", 439: "faccessat2", 440: "process_madvise",
        441: "epoll_pwait2", 442: "mount_setattr", 443: "quotactl_fd",
        444: "landlock_create_ruleset", 445: "landlock_add_rule",
        446: "landlock_restrict_self", 447: "memfd_secret",
        448: "process_mrelease", 449: "futex_waitv",
        450: "set_mempolicy_home_node",

    }
)

FILE_SYSCALLS = {

    "access", "chdir", "chmod", "chown", "close", "creat", "dup", "dup2",
    "dup3", "faccessat", "faccessat2", "fchmod", "fchmodat", "fchown",
    "fchownat", "fcntl", "fdatasync", "flock", "fstat", "fstatfs", "fsync",
    "ftruncate", "getcwd", "getdents", "getdents64", "inotify_add_watch",
    "inotify_init", "inotify_init1", "inotify_rm_watch", "ioctl", "link",
    "linkat", "lseek", "lstat", "mkdir", "mkdirat", "mknod", "mknodat",
    "newfstatat", "open", "openat", "openat2", "pipe", "pipe2", "pread64",
    "preadv", "preadv2", "pwrite64", "pwritev", "pwritev2", "read", "readahead",
    "readlink", "readlinkat", "readv", "rename", "renameat", "renameat2",
    "rmdir", "sendfile", "splice", "stat", "statx", "symlink", "symlinkat",
    "sync", "sync_file_range", "syncfs", "tee", "truncate", "unlink",
    "unlinkat", "write", "writev",

}

PROCESS_SYSCALLS = {

    "arch_prctl", "clone", "clone3", "execve", "execveat", "exit", "exit_group",
    "fork", "getgid", "getpgid", "getpgrp", "getpid", "getppid", "getpriority",
    "getresgid", "getresuid", "getsid", "gettid", "getuid", "kill", "prctl",
    "ptrace", "sched_getaffinity", "sched_setaffinity", "setgid", "setpgid",
    "setpriority", "setresgid", "setresuid", "setsid", "setuid", "tgkill",
    "tkill", "vfork", "wait4", "waitid",

}

MEMORY_SYSCALLS = {

    "brk", "futex", "futex_waitv", "get_mempolicy", "madvise", "mbind",
    "membarrier", "memfd_create", "mincore", "mlock", "mlock2", "mlockall",
    "mmap", "mprotect", "mremap", "msync", "munlock",
    "munlockall", "munmap", "process_madvise", "process_mrelease",
    "process_vm_readv", "process_vm_writev", "set_mempolicy", "shmat", "shmctl",
    "shmdt", "shmget", "userfaultfd",

}

NETWORK_SYSCALLS = {

    "accept", "accept4", "bind", "connect", "getpeername", "getsockname",
    "getsockopt", "listen", "recvfrom", "recvmmsg", "recvmsg", "sendmmsg",
    "sendmsg", "sendto", "setsockopt", "shutdown", "socket", "socketpair",
    
}

CATEGORY_SYSCALLS = {

    "File I/O": FILE_SYSCALLS,
    "Process": PROCESS_SYSCALLS,
    "Memory": MEMORY_SYSCALLS,
    "Network": NETWORK_SYSCALLS,
    
}

TRACE_LINE = re.compile(

    r"^\s*(?P<task>.+)-(?P<pid>\d+)\s+"
    r"(?:\(\s*(?P<tgid>\d+)\)\s+)?"
    r"\[(?P<cpu>\d+)\].*?\s(?P<timestamp>\d+\.\d+):\s+"
    r"sys_(?P<kind>enter|exit):\s+NR\s+(?P<number>-?\d+)\s*(?P<data>.*)$"
    
)

PATH_LINE = re.compile(

    r"^\s*(?P<task>.+)-(?P<pid>\d+)\s+"
    r"(?:\(\s*(?P<tgid>\d+)\)\s+)?"
    r"\[(?P<cpu>\d+)\].*?\s(?P<timestamp>\d+\.\d+):\s+"
    r"pathname:(?P<data>.*)$"
    
)

SOCKADDR_LINE = re.compile(

    r"^\s*(?P<task>.+)-(?P<pid>\d+)\s+"
    r"(?:\(\s*(?P<tgid>\d+)\)\s+)?"
    r"\[(?P<cpu>\d+)\].*?\s(?P<timestamp>\d+\.\d+):\s+"
    r"sockaddr_(?P<operation>connect|bind|sendto):(?P<data>.*)$"
    
)

USER_STRING_LINE = re.compile(

    r"^\s*(?P<task>.+)-(?P<pid>\d+)\s+"
    r"(?:\(\s*(?P<tgid>\d+)\)\s+)?"
    r"\[(?P<cpu>\d+)\].*?\s(?P<timestamp>\d+\.\d+):\s+"
    r"user_string_(?:dup|copy):(?P<data>.*)$"
    
)

@dataclass(slots=True)
class SyscallEvent:
    timestamp: float
    process: str
    pid: int
    tid: int
    cpu: int
    number: int
    name: str
    arguments: tuple[int, ...]
    pathnames: list[str] = field(default_factory=list)
    details: dict[str, str] = field(default_factory=dict)
    result: int | None = None
    duration_us: float | None = None

    def arguments_text(self) -> str:
        return decode_arguments(self.name, self.arguments, tuple(self.pathnames), self.details)

    def raw_arguments_text(self) -> str:
        return ", ".join(f"0x{value:x}" for value in self.arguments)

    def result_text(self) -> str:
        return decode_result(self.name, self.result)


@dataclass(frozen=True, slots=True)
class TraceSnapshot:
    state: str
    events: tuple[SyscallEvent, ...]
    received: int
    dropped: int
    error: str


def syscall_name(number: int) -> str:
    return SYSCALL_NAMES.get(number, f"syscall_{number}")


def syscall_in_category(name: str, category: str) -> bool:
    return category == "All syscalls" or name in CATEGORY_SYSCALLS.get(category, set())


class TraceLineParser:
    def __init__(self) -> None:
        self._pending: dict[int, SyscallEvent] = {}

    @staticmethod
    def _parse_arguments(data: str) -> tuple[int, ...]:
    
        match = re.search(r"\((.*)\)", data)
        
        if not match:
            return ()

        values: list[int] = []
        for value in match.group(1).split(","):
            value = value.strip()
            try:
                values.append(int(value, 16))
            except ValueError:
                return ()

        return tuple(values)

    def feed(self, line: str) -> tuple[str, SyscallEvent] | None:

        string_match = USER_STRING_LINE.match(line)

        if string_match:

            event = self._pending.get(int(string_match.group("pid")))
            if event is None:
                return None

            address_match = re.search(r"address=(0x[0-9a-fA-F]+)", string_match.group("data"))
            value_match = re.search(r'value="(.*)"$', string_match.group("data"))
            if address_match is None or value_match is None:
                return None

            event.details[f"pointer:{int(address_match.group(1), 16):x}"] = self._decode_trace_string(value_match.group(1))

            return "enrich", event

        sockaddr_match = SOCKADDR_LINE.match(line)
        if sockaddr_match:

            event = self._pending.get(int(sockaddr_match.group("pid")))
            if event is None or event.name != sockaddr_match.group("operation"):
                return None

            values = {
            
                name: int(value, 0)
                for name, value in re.findall(r"(family|port|address|v6a|v6b|v6c|v6d)=(0x[0-9a-fA-F]+|\d+)", sockaddr_match.group("data"))

            }

            event.details["address"] = self._format_sockaddr(values)

            return "enrich", event

        path_match = PATH_LINE.match(line)
        if path_match:
            event = self._pending.get(int(path_match.group("pid")))
            if event is None:
                return None

            filename_match = re.search(r'filename="(.*)"$', path_match.group("data"))
            if filename_match is None:
                return None

            filename = self._decode_trace_string(filename_match.group(1))
            
            address_match = re.search(r"address=(0x[0-9a-fA-F]+)", path_match.group("data"))
            if address_match is not None:
                event.details[f"pointer:{int(address_match.group(1), 16):x}"] = filename

            event.pathnames.append(filename)

            return "enrich", event

        match = TRACE_LINE.match(line)
        if not match:
            return None

        tid = int(match.group("pid"))
        tgid = int(match.group("tgid") or tid)
        timestamp = float(match.group("timestamp"))
        number = int(match.group("number"))

        if match.group("kind") == "enter":
            event = SyscallEvent(
            
                timestamp=timestamp,
                process=match.group("task").strip(),
                pid=tgid,
                tid=tid,
                cpu=int(match.group("cpu")),
                number=number,
                name=syscall_name(number),
                arguments=self._parse_arguments(match.group("data")),
                
            )
            self._pending[tid] = event

            return "enter", event

        event = self._pending.pop(tid, None)
        if event is None or event.number != number:
            return None

        result_match = re.search(r"=\s*(-?\d+)", match.group("data"))
        if result_match:
            event.result = int(result_match.group(1))

        event.duration_us = max(0.0, (timestamp - event.timestamp) * 1_000_000.0)

        return "exit", event

    @staticmethod
    def _decode_trace_string(value: str) -> str:

        def hexadecimal(match: re.Match[str]) -> str:
            return chr(int(match.group(1), 16))

        value = re.sub(r"\\x([0-9a-fA-F]{2})", hexadecimal, value)
        return value.replace(r"\n", "\n").replace(r"\t", "\t").replace(r'\"', '"').replace(r"\\", "\\")

    @staticmethod
    def _format_sockaddr(values: dict[str, int]) -> str:

        family = values.get("family", 0)
        if family == 1:
            packed = values.get("port", 0).to_bytes(2, "little")
            packed += values.get("address", 0).to_bytes(4, "little")
            packed += b"".join(values.get(name, 0).to_bytes(4, "little") for name in ("v6a", "v6b", "v6c", "v6d"))
            terminated = b"\0" in packed
            pathname = packed.split(b"\0", 1)[0].decode("utf-8", errors="replace")
            suffix = "" if terminated else "..."
            return f'AF_UNIX "{pathname}{suffix}"'

        port_value = values.get("port", 0)
        port = ((port_value & 0xff) << 8) | ((port_value >> 8) & 0xff)
        if family == 2:
            packed = values.get("address", 0).to_bytes(4, "little")
            return f"AF_INET {ipaddress.IPv4Address(packed)}:{port}"

        if family == 10:
            packed = b"".join(values.get(name, 0).to_bytes(4, "little") for name in ("v6a", "v6b", "v6c", "v6d"))
            return f"AF_INET6 [{ipaddress.IPv6Address(packed)}]:{port}"

        return f"family={family}"

    def clear(self) -> None:
        self._pending.clear()


class TracefsProvider:

    def __init__(self, binary: Path, port: int, capacity: int = 20_000, on_change: Callable[[], None] | None = None) -> None:
        self.binary = binary
        self.port = port
        self.capacity = max(100, capacity)
        self.on_change = on_change
        self._events: deque[SyscallEvent] = deque(maxlen=self.capacity)
        self._parser = TraceLineParser()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._worker: threading.Thread | None = None
        self._stream: subprocess.Popen[str] | None = None
        self._state = "Stopped"
        self._error = ""
        self._received = 0
        self._dropped = 0
        self._category = "All syscalls"
        self._process_filter = ""
        self._filter_pids: tuple[int, ...] = ()

    def start(self, process_filter: str = "", category: str = "All syscalls") -> None:

        with self._lock:
            if self._state not in {"Stopped", "Failed"}:
                raise RuntimeError("A syscall tracing session is already active")

            self._state = "Starting"
            self._error = ""
            self._category = category
            self._process_filter = process_filter.strip()
            self._filter_pids = ()
            self._stop.clear()
            self._pause.clear()
            self._parser.clear()
            self._worker = threading.Thread(target=self._run, name="harmony-syscalls", daemon=True)
            self._worker.start()

        self._notify()

    def pause(self) -> None:

        self._pause.set()
        self._parser.clear()
        with self._lock:
            if self._state == "Running":
                self._state = "Paused"

        self._notify()

    def resume(self) -> None:

        self._parser.clear()
        self._pause.clear()
        with self._lock:
            if self._state == "Paused":
                self._state = "Running"

        self._notify()

    def stop(self) -> None:

        with self._lock:
            if self._state == "Stopped":
                return
            self._state = "Stopping"
            stream = self._stream

        self._stop.set()

        if stream is not None:
            self._terminate_stream(stream)

        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3)

        self._cleanup_tracefs()

        with self._lock:
            self._stream = None
            self._worker = None
            self._state = "Stopped"

        self._notify()

    def clear(self) -> None:

        with self._lock:
            self._events.clear()
            self._parser.clear()
            self._received = 0
            self._dropped = 0

        self._notify()

    def snapshot(self) -> TraceSnapshot:

        with self._lock:
            return TraceSnapshot(self._state, tuple(self._events), self._received, self._dropped, self._error)

    def export_csv(self, destination: Path, events: Iterable[SyscallEvent] | None = None) -> None:

        rows = tuple(events) if events is not None else self.snapshot().events
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("timestamp", "process", "pid", "tid", "cpu", "syscall", "arguments", "raw_arguments", "result", "duration_us"))
            for event in rows:
                writer.writerow((f"{event.timestamp:.6f}", event.process, event.pid, event.tid, event.cpu, event.name, event.arguments_text(), event.raw_arguments_text(), event.result_text(), "" if event.duration_us is None else f"{event.duration_us:.3f}"))

    def _run(self) -> None:

        try:
            connect_hdc(self.binary, self.port)
            pids = self._resolve_filter_pids()
            self._filter_pids = pids
            self._prepare_tracefs(pids)
            command = f"cat {TRACE_ROOT}/trace_pipe"
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            stream = subprocess.Popen(

                [str(self.binary), "-t", hdc_target(self.port), "shell", command],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,

            )

            with self._lock:
                self._stream = stream
                self._state = "Running"

            self._notify()

            assert stream.stdout is not None

            for line in stream.stdout:
                if self._stop.is_set():
                    break

                if self._pause.is_set():
                    continue

                parsed = self._parser.feed(line)
                if parsed is None:
                    continue

                kind, event = parsed
                if kind == "enter":
                    if not self._matches(event):
                        continue

                    with self._lock:
                        if len(self._events) == self.capacity:
                            self._dropped += 1

                        self._events.append(event)
                        self._received += 1

                self._notify()

            if not self._stop.is_set() and stream.poll() not in {None, 0}:
                raise RuntimeError(f"HDC trace stream stopped with exit code {stream.returncode}")

        except Exception as error:
            if not self._stop.is_set():
                with self._lock:
                    self._state = "Failed"
                    self._error = str(error)

                self._notify()
        finally:
            self._cleanup_tracefs()
            with self._lock:
                self._stream = None
                if self._state not in {"Failed", "Stopped"}:
                    self._state = "Stopped"

            self._notify()

    def _resolve_filter_pids(self) -> tuple[int, ...]:

        value = self._process_filter.strip()
        if not value:
            return ()

        if value.isdecimal():
            result = open_hdc_shell(

                self.binary,
                self.port,
                [f"ls /proc/{int(value)}/task 2>/dev/null || true"],

            )

            threads = tuple(int(item) for item in result.stdout.split() if item.isdecimal())
            return threads or (int(value),)

        # Um nome pode representar várias tarefas e novos threads podem surgir
        # durante a captura. Nesse caso o filtro permanece no host para não
        # congelar a relação inicial em set_event_pid.
        return ()

    def _prepare_tracefs(self, pids: tuple[int, ...]) -> None:

        pid_filter = ""
        if pids:
            pid_filter = f"printf '%s' '{' '.join(str(pid) for pid in pids)}' > {TRACE_ROOT}/set_event_pid;"

        command = (
        
            "echo '-:harmony_syscalls/pathname' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo '-:harmony_syscalls/sockaddr_connect' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo '-:harmony_syscalls/sockaddr_bind' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo '-:harmony_syscalls/sockaddr_sendto' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo '-:harmony_syscalls/user_string_dup' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo '-:harmony_syscalls/user_string_copy' >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; "
            "echo 'p:harmony_syscalls/pathname getname_flags address=$arg1:x64 filename=+0($arg1):ustring' >> /sys/kernel/tracing/kprobe_events; "
            "echo 'p:harmony_syscalls/sockaddr_connect __sys_connect family=+0($arg2):u16 port=+2($arg2):x16 address=+4($arg2):x32 v6a=+8($arg2):x32 v6b=+12($arg2):x32 v6c=+16($arg2):x32 v6d=+20($arg2):x32' >> /sys/kernel/tracing/kprobe_events; "
            "echo 'p:harmony_syscalls/sockaddr_bind __sys_bind family=+0($arg2):u16 port=+2($arg2):x16 address=+4($arg2):x32 v6a=+8($arg2):x32 v6b=+12($arg2):x32 v6c=+16($arg2):x32 v6d=+20($arg2):x32' >> /sys/kernel/tracing/kprobe_events; "
            "echo 'p:harmony_syscalls/sockaddr_sendto __sys_sendto family=+0($arg5):u16 port=+2($arg5):x16 address=+4($arg5):x32 v6a=+8($arg5):x32 v6b=+12($arg5):x32 v6c=+16($arg5):x32 v6d=+20($arg5):x32' >> /sys/kernel/tracing/kprobe_events; "
            "echo 'p:harmony_syscalls/user_string_dup strndup_user address=$arg1:x64 value=+0($arg1):ustring' >> /sys/kernel/tracing/kprobe_events; "
            "echo 'p:harmony_syscalls/user_string_copy strncpy_from_user address=$arg2:x64 value=+0($arg2):ustring' >> /sys/kernel/tracing/kprobe_events; "
            f"mkdir -p {TRACE_ROOT}; "
            f"echo 0 > {TRACE_ROOT}/tracing_on; "
            f"echo > {TRACE_ROOT}/trace; "
            f"echo > {TRACE_ROOT}/set_event_pid; "
            f"{pid_filter} "
            f"echo 1 > {TRACE_ROOT}/options/record-tgid; "
            f"echo 1 > {TRACE_ROOT}/events/raw_syscalls/sys_enter/enable; "
            f"echo 1 > {TRACE_ROOT}/events/raw_syscalls/sys_exit/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/pathname/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/sockaddr_connect/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/sockaddr_bind/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/sockaddr_sendto/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/user_string_dup/enable; "
            f"echo 1 > {TRACE_ROOT}/events/harmony_syscalls/user_string_copy/enable; "
            f"echo 1 > {TRACE_ROOT}/tracing_on"

        )
        open_hdc_shell(self.binary, self.port, [command])

    def _cleanup_tracefs(self) -> None:

        try:
            command = (

                f"if [ -d {TRACE_ROOT} ]; then "
                f"echo 0 > {TRACE_ROOT}/tracing_on; "
                f"echo 0 > {TRACE_ROOT}/events/raw_syscalls/sys_enter/enable; "
                f"echo 0 > {TRACE_ROOT}/events/raw_syscalls/sys_exit/enable; "
                f"if [ -e {TRACE_ROOT}/events/harmony_syscalls/pathname/enable ]; then echo 0 > {TRACE_ROOT}/events/harmony_syscalls/pathname/enable; fi; "
                f"for E in sockaddr_connect sockaddr_bind sockaddr_sendto user_string_dup user_string_copy; do if [ -e {TRACE_ROOT}/events/harmony_syscalls/$E/enable ]; then echo 0 > {TRACE_ROOT}/events/harmony_syscalls/$E/enable; fi; done; "
                f"echo > {TRACE_ROOT}/set_event_pid; "
                f"rmdir {TRACE_ROOT} 2>/dev/null || true; fi; "
                "for E in pathname sockaddr_connect sockaddr_bind sockaddr_sendto user_string_dup user_string_copy; do echo \"-:harmony_syscalls/$E\" >> /sys/kernel/tracing/kprobe_events 2>/dev/null || true; done"

            )
            open_hdc_shell(self.binary, self.port, [command])
        except Exception:
            pass

    def _matches(self, event: SyscallEvent) -> bool:

        if not syscall_in_category(event.name, self._category):
            return False

        value = self._process_filter.casefold()
        return (

            not value
            or event.pid in self._filter_pids
            or event.tid in self._filter_pids
            or value in {str(event.pid), str(event.tid)}
            or value in event.process.casefold()

        )

    @staticmethod
    def _terminate_stream(stream: subprocess.Popen[str]) -> None:

        if stream.poll() is not None:
            return

        stream.terminate()

        try:
            stream.wait(timeout=1)
        except subprocess.TimeoutExpired:
            stream.kill()
            stream.wait(timeout=1)

    def _notify(self) -> None:

        if self.on_change is not None:
            self.on_change()
