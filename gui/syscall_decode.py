from __future__ import annotations

import errno
import signal
from dataclasses import dataclass

from gui.syscall_signatures import SIGNATURE_DEFINITIONS


@dataclass(frozen=True, slots=True)
class Argument:
    name: str
    kind: str = "hex"

def _arguments(definition: str) -> tuple[Argument, ...]:
    values: list[Argument] = []
    for item in definition.split():
        name, _, kind = item.partition(":")
        values.append(Argument(name, kind or "hex"))
    return tuple(values)

# As assinaturas descrevem a ABI Linux x86_64 observada pelo raw_syscalls.
# Estruturas apontadas continuam representadas pelo endereço, pathnames são
# preenchidos pelo probe getname_flags enquanto a syscall está em andamento.
DETAILED_SIGNATURES = {

    "read": _arguments("fd:fd buf:ptr count:size"),
    "write": _arguments("fd:fd buf:ptr count:size"),
    "open": _arguments("filename:path flags:open mode:mode"),
    "close": _arguments("fd:fd"),
    "stat": _arguments("filename:path statbuf:ptr"),
    "fstat": _arguments("fd:fd statbuf:ptr"),
    "lstat": _arguments("filename:path statbuf:ptr"),
    "poll": _arguments("fds:ptr nfds:uint timeout_ms:int"),
    "lseek": _arguments("fd:fd offset:int whence:whence"),
    "mmap": _arguments("addr:ptr length:size prot:prot flags:map fd:fd offset:hex"),
    "mprotect": _arguments("addr:ptr length:size prot:prot"),
    "munmap": _arguments("addr:ptr length:size"),
    "brk": _arguments("addr:ptr"),
    "rt_sigaction": _arguments("signal:signal action:ptr old_action:ptr sigset_size:size"),
    "rt_sigprocmask": _arguments("how:int set:ptr old_set:ptr sigset_size:size"),
    "ioctl": _arguments("fd:fd request:hex argument:hex"),
    "pread64": _arguments("fd:fd buf:ptr count:size offset:int"),
    "pwrite64": _arguments("fd:fd buf:ptr count:size offset:int"),
    "readv": _arguments("fd:fd iov:ptr iov_count:uint"),
    "writev": _arguments("fd:fd iov:ptr iov_count:uint"),
    "access": _arguments("filename:path mode:access"),
    "pipe": _arguments("pipefd:ptr"),
    "select": _arguments("nfds:int readfds:ptr writefds:ptr exceptfds:ptr timeout:ptr"),
    "mremap": _arguments("old_addr:ptr old_size:size new_size:size flags:hex new_addr:ptr"),
    "msync": _arguments("addr:ptr length:size flags:hex"),
    "mincore": _arguments("addr:ptr length:size vector:ptr"),
    "madvise": _arguments("addr:ptr length:size advice:advice"),
    "dup": _arguments("old_fd:fd"),
    "dup2": _arguments("old_fd:fd new_fd:fd"),
    "nanosleep": _arguments("request:ptr remaining:ptr"),
    "sendfile": _arguments("out_fd:fd in_fd:fd offset:ptr count:size"),
    "socket": _arguments("domain:domain type:socktype protocol:int"),
    "connect": _arguments("fd:fd address:sockaddr address_length:size"),
    "accept": _arguments("fd:fd address:ptr address_length:ptr"),
    "sendto": _arguments("fd:fd buffer:ptr length:size flags:msg address:sockaddr address_length:size"),
    "recvfrom": _arguments("fd:fd buffer:ptr length:size flags:msg address:ptr address_length:ptr"),
    "sendmsg": _arguments("fd:fd message:ptr flags:msg"),
    "recvmsg": _arguments("fd:fd message:ptr flags:msg"),
    "shutdown": _arguments("fd:fd how:shutdown"),
    "bind": _arguments("fd:fd address:sockaddr address_length:size"),
    "listen": _arguments("fd:fd backlog:int"),
    "getsockname": _arguments("fd:fd address:ptr address_length:ptr"),
    "getpeername": _arguments("fd:fd address:ptr address_length:ptr"),
    "socketpair": _arguments("domain:domain type:socktype protocol:int sockets:ptr"),
    "setsockopt": _arguments("fd:fd level:int option:int value:ptr value_length:size"),
    "getsockopt": _arguments("fd:fd level:int option:int value:ptr value_length:ptr"),
    "clone": _arguments("flags:clone child_stack:ptr parent_tid:ptr child_tid:ptr tls:ptr"),
    "execve": _arguments("filename:path argv:ptr envp:ptr"),
    "wait4": _arguments("pid:pid status:ptr options:hex usage:ptr"),
    "kill": _arguments("pid:pid signal:signal"),
    "fcntl": _arguments("fd:fd command:fcntl argument:hex"),
    "flock": _arguments("fd:fd operation:hex"),
    "truncate": _arguments("filename:path length:size"),
    "ftruncate": _arguments("fd:fd length:size"),
    "getdents": _arguments("fd:fd directory_entries:ptr count:size"),
    "getcwd": _arguments("buffer:ptr size:size"),
    "chdir": _arguments("path:path"),
    "fchdir": _arguments("fd:fd"),
    "rename": _arguments("old_path:path new_path:path"),
    "mkdir": _arguments("path:path mode:mode"),
    "rmdir": _arguments("path:path"),
    "creat": _arguments("path:path mode:mode"),
    "link": _arguments("old_path:path new_path:path"),
    "unlink": _arguments("path:path"),
    "symlink": _arguments("target:path link_path:path"),
    "readlink": _arguments("path:path buffer:ptr buffer_size:size"),
    "chmod": _arguments("path:path mode:mode"),
    "fchmod": _arguments("fd:fd mode:mode"),
    "chown": _arguments("path:path uid:uint gid:uint"),
    "fchown": _arguments("fd:fd uid:uint gid:uint"),
    "gettimeofday": _arguments("timeval:ptr timezone:ptr"),
    "ptrace": _arguments("request:hex pid:pid address:ptr data:hex"),
    "futex": _arguments("address:ptr operation:futex value:uint timeout:ptr address2:ptr value3:uint"),
    "getdents64": _arguments("fd:fd directory_entries:ptr count:size"),
    "clock_gettime": _arguments("clock:clock timespec:ptr"),
    "clock_nanosleep": _arguments("clock:clock flags:hex request:ptr remaining:ptr"),
    "epoll_wait": _arguments("epoll_fd:fd events:ptr max_events:int timeout_ms:int"),
    "epoll_ctl": _arguments("epoll_fd:fd operation:int fd:fd event:ptr"),
    "tgkill": _arguments("tgid:pid tid:pid signal:signal"),
    "openat": _arguments("dir_fd:dirfd filename:path flags:open mode:mode"),
    "mkdirat": _arguments("dir_fd:dirfd path:path mode:mode"),
    "mknodat": _arguments("dir_fd:dirfd path:path mode:mode device:hex"),
    "fchownat": _arguments("dir_fd:dirfd path:path uid:uint gid:uint flags:at"),
    "newfstatat": _arguments("dir_fd:dirfd path:path statbuf:ptr flags:at"),
    "unlinkat": _arguments("dir_fd:dirfd path:path flags:at"),
    "renameat": _arguments("old_dir_fd:dirfd old_path:path new_dir_fd:dirfd new_path:path"),
    "linkat": _arguments("old_dir_fd:dirfd old_path:path new_dir_fd:dirfd new_path:path flags:at"),
    "symlinkat": _arguments("target:path new_dir_fd:dirfd link_path:path"),
    "readlinkat": _arguments("dir_fd:dirfd path:path buffer:ptr buffer_size:size"),
    "fchmodat": _arguments("dir_fd:dirfd path:path mode:mode"),
    "faccessat": _arguments("dir_fd:dirfd path:path mode:access"),
    "ppoll": _arguments("fds:ptr nfds:uint timeout:ptr signal_mask:ptr sigset_size:size"),
    "splice": _arguments("in_fd:fd in_offset:ptr out_fd:fd out_offset:ptr length:size flags:hex"),
    "utimensat": _arguments("dir_fd:dirfd path:path times:ptr flags:at"),
    "epoll_pwait": _arguments("epoll_fd:fd events:ptr max_events:int timeout_ms:int signal_mask:ptr sigset_size:size"),
    "fallocate": _arguments("fd:fd mode:hex offset:int length:size"),
    "accept4": _arguments("fd:fd address:ptr address_length:ptr flags:socktype"),
    "epoll_create1": _arguments("flags:hex"),
    "dup3": _arguments("old_fd:fd new_fd:fd flags:open"),
    "pipe2": _arguments("pipefd:ptr flags:open"),
    "preadv": _arguments("fd:fd iov:ptr iov_count:uint offset_low:hex offset_high:hex"),
    "pwritev": _arguments("fd:fd iov:ptr iov_count:uint offset_low:hex offset_high:hex"),
    "prlimit64": _arguments("pid:pid resource:int new_limit:ptr old_limit:ptr"),
    "sendmmsg": _arguments("fd:fd messages:ptr count:uint flags:msg"),
    "getcpu": _arguments("cpu:ptr node:ptr cache:ptr"),
    "process_vm_readv": _arguments("pid:pid local_iov:ptr local_count:uint remote_iov:ptr remote_count:uint flags:hex"),
    "process_vm_writev": _arguments("pid:pid local_iov:ptr local_count:uint remote_iov:ptr remote_count:uint flags:hex"),
    "renameat2": _arguments("old_dir_fd:dirfd old_path:path new_dir_fd:dirfd new_path:path flags:rename"),
    "getrandom": _arguments("buffer:ptr length:size flags:hex"),
    "memfd_create": _arguments("name:path flags:hex"),
    "execveat": _arguments("dir_fd:dirfd filename:path argv:ptr envp:ptr flags:at"),
    "copy_file_range": _arguments("in_fd:fd in_offset:ptr out_fd:fd out_offset:ptr length:size flags:hex"),
    "statx": _arguments("dir_fd:dirfd path:path flags:at mask:hex statxbuf:ptr"),
    "pidfd_send_signal": _arguments("pidfd:fd signal:signal info:ptr flags:hex"),
    "pidfd_open": _arguments("pid:pid flags:hex"),
    "close_range": _arguments("first_fd:fd last_fd:fd flags:hex"),
    "openat2": _arguments("dir_fd:dirfd filename:path how:ptr size:size"),
    "faccessat2": _arguments("dir_fd:dirfd path:path mode:access flags:at"),

}

SIGNATURES = {

    name: _arguments(definition)
    for name, definition in SIGNATURE_DEFINITIONS.items()

}
SIGNATURES.update(DETAILED_SIGNATURES)

for syscall, arguments in tuple(SIGNATURES.items()):

    if syscall in DETAILED_SIGNATURES:
        continue

    typed: list[Argument] = []
    
    for argument in arguments:
    
        normalized = argument.name.strip("_").casefold()
        kind = argument.kind

        if "flag" in normalized or normalized.endswith("mask") or normalized == "mask":
            kind = "bitmask"
        elif normalized in {"cmd", "command", "op", "operation", "option", "options", "request", "which", "how", "behavior", "advice", "resource"}:
            kind = "enum"
        elif normalized in {"sig", "signal"}:
            kind = "signal"

        typed.append(Argument(argument.name, kind))
    SIGNATURES[syscall] = tuple(typed)

PATH_ARGUMENTS = {

    "access": (0,), "acct": (0,), "chdir": (0,), "chmod": (0,),
    "chown": (0,), "chroot": (0,), "creat": (0,), "execve": (0,),
    "execveat": (1,), "faccessat": (1,), "faccessat2": (1,),
    "fanotify_mark": (4,), "fchmodat": (1,), "fchownat": (1,),
    "fspick": (1,), "futimesat": (1,), "getxattr": (0,),
    "inotify_add_watch": (1,), "lchown": (0,), "lgetxattr": (0,),
    "link": (0, 1), "linkat": (1, 3), "listxattr": (0,),
    "llistxattr": (0,), "lremovexattr": (0,), "lsetxattr": (0,),
    "lstat": (0,), "mkdir": (0,), "mkdirat": (1,), "mknod": (0,),
    "mknodat": (1,), "mount": (0, 1), "mount_setattr": (1,),
    "move_mount": (1, 3), "mq_open": (0,), "mq_unlink": (0,),
    "name_to_handle_at": (1,), "newfstatat": (1,), "open": (0,),
    "open_tree": (1,), "openat": (1,), "openat2": (1,),
    "pivot_root": (0, 1), "quotactl": (1,), "readlink": (0,),
    "readlinkat": (1,), "removexattr": (0,), "rename": (0, 1),
    "renameat": (1, 3), "renameat2": (1, 3), "rmdir": (0,),
    "setxattr": (0,), "stat": (0,), "statfs": (0,), "statx": (1,),
    "swapoff": (0,), "swapon": (0,), "symlink": (0, 1),
    "symlinkat": (0, 2), "truncate": (0,), "umount2": (0,),
    "unlink": (0,), "unlinkat": (1,), "uselib": (0,), "utime": (0,),
    "utimensat": (1,), "utimes": (0,),

}

for syscall, indexes in PATH_ARGUMENTS.items():

    arguments = list(SIGNATURES[syscall])

    for index in indexes:
        arguments[index] = Argument(arguments[index].name, "path")
    
    SIGNATURES[syscall] = tuple(arguments)


OPEN_FLAGS = {

    0x40: "O_CREAT", 0x80: "O_EXCL", 0x100: "O_NOCTTY", 0x200: "O_TRUNC",
    0x400: "O_APPEND", 0x800: "O_NONBLOCK", 0x1000: "O_DSYNC",
    0x2000: "O_ASYNC", 0x4000: "O_DIRECT", 0x8000: "O_LARGEFILE",
    0x10000: "O_DIRECTORY", 0x20000: "O_NOFOLLOW", 0x40000: "O_NOATIME",
    0x80000: "O_CLOEXEC", 0x200000: "O_PATH", 0x400000: "O_TMPFILE",

}

PROT_FLAGS = {0x1: "PROT_READ", 0x2: "PROT_WRITE", 0x4: "PROT_EXEC", 0x1000000: "PROT_GROWSDOWN", 0x2000000: "PROT_GROWSUP"}
MAP_FLAGS = {0x1: "MAP_SHARED", 0x2: "MAP_PRIVATE", 0x10: "MAP_FIXED", 0x20: "MAP_ANONYMOUS", 0x100: "MAP_GROWSDOWN", 0x800: "MAP_DENYWRITE", 0x1000: "MAP_EXECUTABLE", 0x2000: "MAP_LOCKED", 0x4000: "MAP_NORESERVE", 0x8000: "MAP_POPULATE", 0x10000: "MAP_NONBLOCK", 0x20000: "MAP_STACK", 0x40000: "MAP_HUGETLB", 0x100000: "MAP_FIXED_NOREPLACE"}
CLONE_FLAGS = {0x100: "CLONE_VM", 0x200: "CLONE_FS", 0x400: "CLONE_FILES", 0x800: "CLONE_SIGHAND", 0x2000: "CLONE_PTRACE", 0x4000: "CLONE_VFORK", 0x8000: "CLONE_PARENT", 0x10000: "CLONE_THREAD", 0x20000: "CLONE_NEWNS", 0x40000: "CLONE_SYSVSEM", 0x80000: "CLONE_SETTLS", 0x100000: "CLONE_PARENT_SETTID", 0x200000: "CLONE_CHILD_CLEARTID", 0x400000: "CLONE_DETACHED", 0x800000: "CLONE_UNTRACED", 0x1000000: "CLONE_CHILD_SETTID", 0x20000000: "CLONE_NEWPID", 0x40000000: "CLONE_NEWNET"}
AT_FLAGS = {0x100: "AT_SYMLINK_NOFOLLOW", 0x200: "AT_REMOVEDIR", 0x400: "AT_SYMLINK_FOLLOW", 0x800: "AT_NO_AUTOMOUNT", 0x1000: "AT_EMPTY_PATH", 0x2000: "AT_STATX_SYNC_TYPE"}
MSG_FLAGS = {0x1: "MSG_OOB", 0x2: "MSG_PEEK", 0x4: "MSG_DONTROUTE", 0x40: "MSG_DONTWAIT", 0x100: "MSG_WAITALL", 0x4000: "MSG_NOSIGNAL", 0x8000: "MSG_MORE", 0x40000000: "MSG_CMSG_CLOEXEC"}

def _signed(value: int) -> int:
    return value - (1 << 64) if value & (1 << 63) else value

def _flags(value: int, names: dict[int, str], zero: str | None = None) -> str:

    remaining = value
    selected: list[str] = []
    for bit, name in names.items():
    
        if remaining & bit == bit:
            selected.append(name)
            remaining &= ~bit

    if remaining:
        selected.append(hex(remaining))
    
    if selected:
        return "|".join(selected)
    
    return zero or "0"

def _open_flags(value: int) -> str:

    access = {0: "O_RDONLY", 1: "O_WRONLY", 2: "O_RDWR"}.get(value & 3, hex(value & 3))
    extra = _flags(value & ~3, OPEN_FLAGS)

    return access if extra == "0" else f"{access}|{extra}"


def _format_value(kind: str, value: int, pathname: str | None) -> str:

    if kind == "path":
        return f'"{pathname}"' if pathname is not None else f"{hex(value)}"
    if kind in {"int", "pid"}:
        return str(_signed(value))
    if kind == "uint":
        return str(value)
    if kind == "bitmask":
        return hex(value)
    if kind == "enum":
        return f"{_signed(value)} ({hex(value)})"
    if kind == "size":
        return f"{value} (0x{value:x})" if value >= 4096 else str(value)
    if kind == "ptr":
        return "NULL" if value == 0 else hex(value)
    if kind == "fd":
        return str(_signed(value))
    if kind == "dirfd":
        return "AT_FDCWD" if _signed(value) == -100 else str(_signed(value))
    if kind == "mode":
        return f"0{value & 0o7777:o}"
    if kind == "open":
        return _open_flags(value)
    if kind == "prot":
        return _flags(value, PROT_FLAGS, "PROT_NONE")
    if kind == "map":
        return _flags(value, MAP_FLAGS)
    if kind == "clone":
        return _flags(value & ~0xff, CLONE_FLAGS) + (f"|signal={value & 0xff}" if value & 0xff else "")
    if kind == "at":
        return _flags(value, AT_FLAGS)
    if kind == "msg":
        return _flags(value, MSG_FLAGS)
    if kind == "access":
        return _flags(value, {0x1: "X_OK", 0x2: "W_OK", 0x4: "R_OK"}, "F_OK")
    if kind == "signal":
        try:
            return signal.Signals(_signed(value)).name
        except ValueError:
            return str(_signed(value))
    if kind == "whence":
        return {0: "SEEK_SET", 1: "SEEK_CUR", 2: "SEEK_END", 3: "SEEK_DATA", 4: "SEEK_HOLE"}.get(value, str(value))
    if kind == "domain":
        return {1: "AF_UNIX", 2: "AF_INET", 10: "AF_INET6", 16: "AF_NETLINK", 17: "AF_PACKET", 38: "AF_ALG"}.get(value, str(value))
    if kind == "socktype":
        base = {1: "SOCK_STREAM", 2: "SOCK_DGRAM", 3: "SOCK_RAW", 5: "SOCK_SEQPACKET"}.get(value & 0xf, str(value & 0xf))
        flags = _flags(value & ~0xf, {0x800: "SOCK_NONBLOCK", 0x80000: "SOCK_CLOEXEC"})
        return base if flags == "0" else f"{base}|{flags}"
    if kind == "shutdown":
        return {0: "SHUT_RD", 1: "SHUT_WR", 2: "SHUT_RDWR"}.get(value, str(value))
    if kind == "clock":
        return {0: "CLOCK_REALTIME", 1: "CLOCK_MONOTONIC", 2: "CLOCK_PROCESS_CPUTIME_ID", 3: "CLOCK_THREAD_CPUTIME_ID", 4: "CLOCK_MONOTONIC_RAW", 7: "CLOCK_BOOTTIME"}.get(value, str(value))
    if kind == "advice":
        return {0: "MADV_NORMAL", 1: "MADV_RANDOM", 2: "MADV_SEQUENTIAL", 3: "MADV_WILLNEED", 4: "MADV_DONTNEED", 14: "MADV_HUGEPAGE", 15: "MADV_NOHUGEPAGE", 16: "MADV_DONTDUMP", 17: "MADV_DODUMP", 18: "MADV_WIPEONFORK", 19: "MADV_KEEPONFORK", 21: "MADV_PAGEOUT"}.get(value, str(value))
    if kind == "futex":
        operation = value & 0x7f
        name = {0: "FUTEX_WAIT", 1: "FUTEX_WAKE", 3: "FUTEX_REQUEUE", 4: "FUTEX_CMP_REQUEUE", 5: "FUTEX_WAKE_OP", 6: "FUTEX_LOCK_PI", 7: "FUTEX_UNLOCK_PI", 9: "FUTEX_WAIT_BITSET", 10: "FUTEX_WAKE_BITSET"}.get(operation, str(operation))
        if value & 0x80:
            name += "|FUTEX_PRIVATE_FLAG"
        if value & 0x100:
            name += "|FUTEX_CLOCK_REALTIME"
        return name
    if kind == "fcntl":
        return {0: "F_DUPFD", 1: "F_GETFD", 2: "F_SETFD", 3: "F_GETFL", 4: "F_SETFL", 5: "F_GETLK", 6: "F_SETLK", 7: "F_SETLKW", 1030: "F_DUPFD_CLOEXEC"}.get(value, str(value))
    if kind == "rename":
        return _flags(value, {0x1: "RENAME_NOREPLACE", 0x2: "RENAME_EXCHANGE", 0x4: "RENAME_WHITEOUT"})

    return hex(value)


def decode_arguments(name: str, values: tuple[int, ...], pathnames: tuple[str, ...] = (), details: dict[str, str] | None = None) -> str:

    signature = SIGNATURES.get(name)
    
    if signature is None:
        return ", ".join(f"arg{index}={hex(value)}" for index, value in enumerate(values))
    
    path_index = 0
    details = details or {}
    rendered: list[str] = []
    for index, argument in enumerate(signature):
    
        if index >= len(values):
            break

        pathname = None
        if argument.kind == "path":
            pathname = details.get(f"pointer:{values[index]:x}")
            if pathname is None and path_index < len(pathnames):
                pathname = pathnames[path_index]
            path_index += 1

        pointer_text = details.get(f"pointer:{values[index]:x}")

        if argument.kind == "sockaddr" and argument.name in details:
            value = details[argument.name]
        elif argument.kind == "ptr" and pointer_text is not None:
            value = f'"{pointer_text}"'
        else:
            value = _format_value(argument.kind, values[index], pathname)

        rendered.append(f"{argument.name}={value}")

    return ", ".join(rendered)


def decode_result(name: str, result: int | None) -> str:

    if result is None:
        return "..."

    if result < 0:
        error = errno.errorcode.get(-result)
        return f"{result} ({error})" if error else str(result)

    if name in {"brk", "mmap", "mremap", "shmat"}:
        return hex(result)

    return str(result)
