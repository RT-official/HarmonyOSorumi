from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResearchToolSpec:
    """Descreve uma tela de pesquisa sem afirmar que o seu provider já existe."""

    key: str
    title: str
    category: str
    description: str
    filter_label: str
    filter_hint: str
    option_label: str
    options: tuple[str, ...]
    action: str
    columns: tuple[str, ...]
    empty_title: str
    empty_detail: str


RESEARCH_TOOLS: tuple[ResearchToolSpec, ...] = (

    ResearchToolSpec(

        "processes",
        "Process Explorer",
        "Runtime",
        "Inspect processes, threads, users and resource usage.",
        "Process",
        "Filter by name or PID",
        "State",
        ("All states", "Running", "Sleeping", "Stopped"),
        "Refresh",
        ("PID", "USER", "PROCESS", "CPU", "MEMORY", "THREADS", "STATE"),
        "No processes loaded",
        "Process enumeration is not connected in this preview.",

    ),
    ResearchToolSpec(

        "filesystem",
        "File System Explorer",
        "Runtime",
        "Browse, inspect and transfer files through the device bridge.",
        "Path",
        "/system",
        "View",
        ("All entries", "Files", "Directories", "Links"),
        "Open Path",
        ("NAME", "TYPE", "PERMISSIONS", "OWNER", "SIZE", "MODIFIED"),
        "No directory loaded",
        "Filesystem access is not connected in this preview.",

    ),
    ResearchToolSpec(

        "applications",
        "Application Manager",
        "Runtime",
        "Inspect bundles, versions, UIDs and application state.",
        "Application",
        "Filter bundles",
        "State",
        ("All applications", "Running", "Stopped", "System"),
        "Refresh",
        ("BUNDLE", "VERSION", "UID", "TYPE", "STATE", "SIZE"),
        "No applications loaded",
        "Bundle management is not connected in this preview.",

    ),
    ResearchToolSpec(

        "logs",
        "Harmony Logs",
        "Runtime",
        "Stream and filter hilog, kernel and service messages.",
        "Query",
        "Search messages or tags",
        "Source",
        ("Hilog", "Kernel", "Services", "All sources"),
        "Start Stream",
        ("TIME", "LEVEL", "PID", "TAG", "MESSAGE"),
        "No log stream",
        "Live HarmonyOS logs are not connected in this preview.",

    ),
    ResearchToolSpec(

        "network",
        "Network Monitor",
        "Runtime",
        "Inspect sockets, endpoints, traffic and process ownership.",
        "Endpoint",
        "Filter address, port or PID",
        "Protocol",
        ("All protocols", "TCP", "UDP", "UNIX"),
        "Start Capture",
        ("PROTOCOL", "LOCAL", "REMOTE", "PID", "STATE", "BYTES"),
        "No network activity",
        "Socket monitoring and PCAP capture are not connected in this preview.",

    ),
    ResearchToolSpec(

        "snapshots",
        "Snapshots",
        "Runtime",
        "Create and restore named instance checkpoints.",
        "Snapshot",
        "Filter snapshots",
        "State",
        ("All snapshots", "Ready", "Creating", "Invalid"),
        "Create Snapshot",
        ("NAME", "CREATED", "SIZE", "STATE", "DESCRIPTION"),
        "No snapshots",
        "Snapshot management is not connected in this preview.",

    ),
    ResearchToolSpec(

        "syscalls",
        "Syscall Tracing",
        "Analysis",
        "Capture and decode Linux syscalls from the running HarmonyOS instance.",
        "Process",
        "All processes",
        "Category",
        ("All syscalls", "File I/O", "Process", "Memory", "Network"),
        "Start Trace",
        ("TIMESTAMP", "PID / TID", "SYSCALL", "ARGUMENTS", "RESULT"),
        "No syscall events",
        "The tracing backend is not connected in this preview.",

    ),
    ResearchToolSpec(

        "memory",
        "Memory Inspector",
        "Analysis",
        "Inspect process address spaces and extract readable memory regions.",
        "Process",
        "Process name or PID",
        "Permissions",
        ("All mappings", "Readable", "Writable", "Executable"),
        "Load Maps",
        ("START", "END", "PERMS", "SIZE", "OFFSET", "MODULE"),
        "No memory mappings",
        "Select a running process to inspect its address space.",

    ),
    ResearchToolSpec(

        "modules",
        "Module Explorer",
        "Analysis",
        "Inspect loaded libraries, addresses and mapping permissions.",
        "Process",
        "Process name or PID",
        "Type",
        ("All modules", "Native", "Ark", "Anonymous"),
        "Load Modules",
        ("BASE", "END", "SIZE", "PERMS", "MODULE", "PATH"),
        "No modules loaded",
        "Module enumeration is not connected in this preview.",

    ),
    ResearchToolSpec(

        "crashes",
        "Crash Analyzer",
        "Analysis",
        "Collect and correlate crashes, tombstones and stack traces.",
        "Process",
        "Filter crash reports",
        "Artifact",
        ("All artifacts", "Tombstone", "Kernel", "Application"),
        "Scan Crashes",
        ("TIME", "PROCESS", "PID", "SIGNAL", "THREAD", "ARTIFACT"),
        "No crash reports",
        "Crash artifact collection is not connected in this preview.",

    ),
    ResearchToolSpec(

        "kernel-events",
        "Kernel Event Monitor",
        "Analysis",
        "Observe process, memory, IPC and driver-related events.",
        "Event",
        "Filter events or PIDs",
        "Category",
        ("All events", "Process", "Memory", "IPC", "Driver"),
        "Start Monitor",
        ("TIME", "CPU", "PID", "CATEGORY", "EVENT", "DETAIL"),
        "No kernel events",
        "Kernel event collection is not connected in this preview.",

    ),
    ResearchToolSpec(

        "qemu-devices",
        "QEMU Device Inspector",
        "Analysis",
        "Review emulated devices, queues, interrupts and activity.",
        "Device",
        "Filter device names",
        "Bus",
        ("All buses", "PCI", "VirtIO", "Platform"),
        "Refresh",
        ("DEVICE", "BUS", "STATE", "QUEUES", "IRQS", "ACTIVITY"),
        "No device data",
        "QEMU device introspection is not connected in this preview.",

    ),
    ResearchToolSpec(

        "properties",
        "System Property Explorer",
        "Analysis",
        "Inspect system parameters, services, mounts and namespaces.",
        "Property",
        "Search keys or values",
        "Namespace",
        ("All namespaces", "System", "Services", "Mounts", "Security"),
        "Load Properties",
        ("NAMESPACE", "KEY", "VALUE", "SOURCE"),
        "No properties loaded",
        "System property enumeration is not connected in this preview.",

    ),
    ResearchToolSpec(

        "recording",
        "Screen Recording and Input",
        "Workflow",
        "Record the display and prepare repeatable input sequences.",
        "Event",
        "Filter recorded input",
        "Mode",
        ("Touch and keyboard", "Touch only", "Keyboard only"),
        "Start Recording",
        ("TIME", "TYPE", "ACTION", "COORDINATES", "STATE"),
        "No recording session",
        "Display recording and input capture are not connected in this preview.",

    ),
    ResearchToolSpec(

        "provisioning",
        "Provisioning Profiles",
        "Workflow",
        "Prepare reusable locale, Ark, network and wallpaper setup.",
        "Profile",
        "Filter profiles",
        "State",
        ("All profiles", "Ready", "Draft", "Invalid"),
        "New Profile",
        ("PROFILE", "LOCALE", "RESOLUTION", "NETWORK", "ARK", "WALLPAPER"),
        "No provisioning profiles",
        "Profile creation and application are not connected in this preview.",

    ),
    ResearchToolSpec(

        "workspace",
        "Research Workspace",
        "Workflow",
        "Group logs, dumps, captures, screenshots and notes.",
        "Artifact",
        "Search workspace artifacts",
        "Type",
        ("All artifacts", "Logs", "Dumps", "Captures", "Notes"),
        "New Session",
        ("ARTIFACT", "TYPE", "SOURCE", "SIZE", "CREATED", "TAGS"),
        "No research session",
        "Workspace artifact management is not connected in this preview.",

    ),

)


RESEARCH_TOOL_BY_KEY = {tool.key: tool for tool in RESEARCH_TOOLS}
