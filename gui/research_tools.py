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
        "Filter by name, PID, user or command",
        "State",
        ("All states", "Running", "Sleeping", "Stopped", "Zombie"),
        "Refresh",
        ("PID", "USER", "PROCESS", "CPU", "MEMORY", "THREADS", "STATE"),
        "No processes loaded",
        "Start the instance to enumerate processes through HDC.",

    ),
    ResearchToolSpec(

        "filesystem",
        "File System Explorer",
        "Runtime",
        "Browse, inspect and receive files through the device bridge.",
        "Name",
        "Filter entries",
        "View",
        ("All entries", "Files", "Directories", "Links"),
        "Open Path",
        ("NAME", "TYPE", "PERMISSIONS", "OWNER", "SIZE", "MODIFIED"),
        "No directory loaded",
        "Open a readable guest directory to inspect its entries.",

    ),
    ResearchToolSpec(

        "applications",
        "Application Manager",
        "Runtime",
        "Inspect and control installed HarmonyOS bundles through Bundle Manager.",
        "Application",
        "Filter bundle, version, UID or vendor",
        "View",
        ("All applications", "Running", "Stopped", "System", "User", "Disabled"),
        "Refresh",
        ("BUNDLE", "VERSION", "UID", "TYPE", "STATE", "SIZE"),
        "No applications loaded",
        "Refresh the installed bundle index through the active HDC endpoint.",

    ),
    ResearchToolSpec(

        "logs",
        "Harmony Logs",
        "Runtime",
        "Stream and filter hilog, kernel and service messages.",
        "Query",
        "Search messages, tags, PIDs or domains",
        "Source",
        ("Hilog", "Kernel", "Services", "All sources"),
        "Start Stream",
        ("TIME", "LEVEL", "PID", "TAG", "MESSAGE"),
        "No log stream",
        "Start a source to collect live HarmonyOS messages.",

    ),
    ResearchToolSpec(

        "network",
        "Network Monitor",
        "Runtime",
        "Inspect guest sockets, endpoints, queues and process ownership.",
        "Endpoint",
        "Filter address, port, PID or process",
        "Protocol",
        ("All protocols", "TCP", "UDP", "UNIX"),
        "Refresh",
        ("PROTOCOL", "LOCAL", "REMOTE", "PROCESS", "STATE", "QUEUED"),
        "No network sockets",
        "Refresh the guest socket tables through the active HDC endpoint.",

    ),
    ResearchToolSpec(

        "http-proxy",
        "HTTP Proxy",
        "Runtime",
        "Capture and inspect HTTP and HTTPS requests from the emulated system.",
        "Request",
        "Filter method, host, path, status or content type",
        "Protocol",
        ("All traffic", "HTTP", "HTTPS"),
        "Start Proxy",
        ("TIME", "METHOD", "HOST", "PATH", "STATUS", "TYPE", "SIZE", "DURATION"),
        "No HTTP traffic",
        "Start the proxy and route guest traffic through its displayed endpoint.",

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
        "Create a checkpoint to preserve disk state and the foreground application.",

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

        "arkui",
        "ArkUI Inspector",
        "Analysis",
        "Inspect the active HarmonyOS component hierarchy and interact with selected nodes.",
        "Component",
        "Filter type, ID, text, bundle or window",
        "View",
        ("All nodes", "Clickable", "Enabled", "Visible", "Text inputs"),
        "Refresh",
        ("COMPONENT", "ID", "TEXT", "BOUNDS", "STATE"),
        "No ArkUI hierarchy",
        "Refresh the active guest hierarchy through the uitest service.",

    ),
    ResearchToolSpec(

        "crashes",
        "Crash Analyzer",
        "Analysis",
        "Collect and inspect FaultLogger, application and kernel crash artifacts.",
        "Process",
        "Filter process, PID, signal or artifact",
        "Artifact",
        ("All artifacts", "Tombstone", "Kernel", "Application"),
        "Scan Crashes",
        ("TIME", "PROCESS", "PID", "SIGNAL", "THREAD", "ARTIFACT"),
        "No crash reports",
        "No crash artifacts were found in the HarmonyOS fault directories.",

    ),
    ResearchToolSpec(

        "kernel-events",
        "Kernel Event Monitor",
        "Analysis",
        "Stream process, memory, Binder IPC and driver tracepoints from the guest kernel.",
        "Event",
        "Filter event, process or PID",
        "Category",
        ("All events", "Process", "Memory", "IPC", "Driver"),
        "Start Monitor",
        ("TIME", "CPU", "PID", "CATEGORY", "EVENT", "DETAIL"),
        "No kernel events",
        "Start a tracefs monitoring session to collect kernel events.",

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
        "No system properties were returned by the active guest.",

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
        ("ORDER", "TYPE", "ACTION", "COORDINATES", "DURATION", "STATE"),
        "No recording session",
        "Start the instance to record its display or capture input events.",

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
        "Create a profile to apply repeatable guest configuration.",

    ),
    ResearchToolSpec(

        "workspace",
        "Research Workspace",
        "Workflow",
        "Group logs, dumps, captures, screenshots and notes.",
        "Artifact",
        "Search workspace artifacts",
        "Type",
        ("All artifacts", "Logs", "Dumps", "Captures", "Screenshots", "Notes"),
        "New Session",
        ("ARTIFACT", "TYPE", "SOURCE", "SIZE", "CREATED", "TAGS"),
        "No research session",
        "Create a session to organize local research artifacts.",

    ),

)


RESEARCH_TOOL_BY_KEY = {tool.key: tool for tool in RESEARCH_TOOLS}
