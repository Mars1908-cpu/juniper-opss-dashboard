import logging
import os
import re
from datetime import datetime

from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

logger = logging.getLogger("juniper_ops.collector")

COMMANDS = {
    "uptime": "show system uptime",
    "chassis_hardware": "show chassis hardware",
    "chassis_alarms": "show chassis alarms",
    "system_alarms": "show system alarms",
    "routing_engine": "show chassis routing-engine",
    "chassis_environment": "show chassis environment",
    "system_storage": "show system storage",
    "ntp_status": "show ntp status",
    "ntp_associations": "show ntp associations",
    "interfaces_terse": "show interfaces terse",
    "bgp_summary": "show bgp summary",
}

# Alert thresholds (override with environment variables if needed)
STORAGE_WARN_PCT = int(os.environ.get("JOPS_STORAGE_WARN_PCT", "85"))
RE_CPU_WARN_PCT = int(os.environ.get("JOPS_RE_CPU_WARN_PCT", "85"))
RE_MEM_WARN_PCT = int(os.environ.get("JOPS_RE_MEM_WARN_PCT", "90"))
RE_TEMP_WARN_C = int(os.environ.get("JOPS_RE_TEMP_WARN_C", "70"))


class CollectionError(Exception):
    pass


def _connect(switch: dict):
    return ConnectHandler(
        device_type="juniper_junos",
        host=switch["host"],
        port=switch.get("port", 22),
        username=switch["username"],
        password=switch["password"],
        timeout=20,
        session_timeout=60,
        fast_cli=False,
    )


def collect_raw(switch: dict) -> dict:
    """SSH into the switch and run the configured show commands."""
    raw = {}
    try:
        conn = _connect(switch)
    except NetmikoAuthenticationException as e:
        raise CollectionError(f"Authentication failed: {e}")
    except NetmikoTimeoutException as e:
        raise CollectionError(f"Connection timed out: {e}")
    except Exception as e:
        raise CollectionError(f"Connection failed: {e}")

    try:
        for key, cmd in COMMANDS.items():
            try:
                raw[key] = conn.send_command(cmd, read_timeout=60 if "interfaces" in cmd else 30)
            except Exception as e:
                raw[key] = f"<error running '{cmd}': {e}>"
                logger.warning("Command %s failed on %s: %s", cmd, switch["host"], e)
    finally:
        conn.disconnect()

    return raw


# ---- parsing helpers ----------------------------------------------------

def _search(pattern, text, group=1, flags=re.IGNORECASE):
    m = re.search(pattern, text or "", flags)
    return m.group(group) if m else None


def parse_uptime(text):
    uptime_str = _search(r"^\s*\d+:\d+(?:AM|PM)?\s+up\s+(.+?),\s*\d+\s*user", text, flags=re.IGNORECASE | re.MULTILINE)
    if not uptime_str:
        uptime_str = _search(r"up\s+(\d+\s*days?,\s*[\d:]+)", text)
    booted = _search(r"System booted:\s*(.+?)\s*\(", text)
    load_avgs = _search(r"load averages?:\s*([\d.,\s]+)", text)
    uptime_days = None
    m = re.search(r"(\d+)\s*days?,\s*(\d+):(\d+)", text or "", re.IGNORECASE)
    if m:
        days, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3))
        uptime_days = round(days + hh / 24 + mm / 1440, 3)
    load1 = None
    if load_avgs:
        parts = [p.strip() for p in load_avgs.split(",")]
        if parts:
            try:
                load1 = float(parts[0])
            except ValueError:
                load1 = None
    return {
        "uptime_text": uptime_str,
        "booted_text": booted,
        "load_average_1m": load1,
        "uptime_days": uptime_days,
    }


def parse_chassis_alarms(text):
    text = text or ""
    if re.search(r"no\s+alarms\s+currently\s+active", text, re.IGNORECASE):
        return {"alarm_count": 0, "alarms": []}
    m = re.search(r"(\d+)\s+alarms?\s+currently\s+active", text, re.IGNORECASE)
    count = int(m.group(1)) if m else 0
    alarms = []
    for line in text.splitlines():
        if re.match(r"^\d{4}-\d{2}-\d{2}", line.strip()) or re.match(r"^[A-Za-z]{3}\s+\d+\s+\d{2}:\d{2}:\d{2}", line.strip()):
            alarms.append(line.strip())
    if not alarms and count:
        # Fallback: keep any non-header lines as the raw alarm text
        alarms = [l.strip() for l in text.splitlines() if l.strip() and "currently active" not in l.lower() and "Alarm time" not in l]
    return {"alarm_count": count if count else len(alarms), "alarms": alarms}


def parse_ntp_status(text):
    text = text or ""
    synchronized = bool(re.search(r"sync_ntp", text, re.IGNORECASE))
    stratum = _search(r"stratum=(\d+)", text)
    offset = _search(r"offset=(-?[\d.]+)", text)
    refid = _search(r"refid=([^\s,]+)", text)
    return {
        "synchronized": synchronized,
        "stratum": int(stratum) if stratum is not None else None,
        "offset_ms": float(offset) if offset is not None else None,
        "refid": refid,
    }


PEER_ROW_RE = re.compile(
    r"^([*+#o x\-]?)\s*([\w.:\-]+)\s+([\w.\-]+)\s+(\d+)\s+(\w)\s+(\S+)\s+(\S+)\s+(\d+)\s+([\d.\-]+)\s+([\d.\-]+)\s+([\d.\-]+)"
)


def parse_ntp_associations(text):
    text = text or ""
    peers = []
    for line in text.splitlines():
        if not line.strip() or line.strip().startswith("="):
            continue
        m = PEER_ROW_RE.match(line)
        if not m:
            continue
        flag, remote, refid, stratum, type_, when, poll, reach, delay, offset, jitter = m.groups()
        peers.append({
            "selected": flag.strip() in ("*", "+"),
            "remote": remote,
            "refid": refid,
            "stratum": int(stratum),
            "reach": int(reach),
            "delay": float(delay),
            "offset": float(offset),
            "jitter": float(jitter),
        })
    return {
        "peer_count": len(peers),
        "selected_present": any(p["selected"] for p in peers),
        "peers": peers,
    }


HARDWARE_COLUMNS = ["Item", "Version", "Part number", "Serial number", "Description"]


def parse_chassis_hardware(text):
    """Junos prints this table in fixed-width columns, and some cells (e.g. an
    empty Version on a Chassis row) are blank. Slicing by the header's column
    start offsets handles blank cells correctly; a naive split on whitespace
    would shift later columns into the wrong place."""
    text = text or ""
    rows = []
    offsets = None
    for line in text.splitlines():
        header_match = re.match(r"^\s*Item\s+Version\s+Part number\s+Serial number\s+Description", line, re.IGNORECASE)
        if header_match:
            offsets = [line.index(col) for col in HARDWARE_COLUMNS]
            continue
        if offsets is None:
            continue
        if not line.strip():
            continue
        bounds = offsets + [len(line) + 1]
        cols = [line[bounds[i]:bounds[i + 1]].strip() for i in range(len(offsets))]
        rows.append(cols)
    return {"rows": rows}


def parse_bgp_summary(text):
    text = text or ""
    groups = _search(r"Groups:\s*(\d+)", text)
    peers_total = _search(r"Peers:\s*(\d+)", text)
    peers_down = _search(r"Down peers:\s*(\d+)", text)
    peers = []
    in_peer_section = False
    for line in text.splitlines():
        if re.match(r"^\s*Peer\s+AS\s+InPkt", line, re.IGNORECASE):
            in_peer_section = True
            continue
        if not in_peer_section or not line.strip():
            continue
        parts = line.split()
        if len(parts) < 7:
            continue
        peer_ip, asn, inpkt, outpkt, outq, flaps = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]
        state = " ".join(parts[7:]) if len(parts) > 7 else parts[6]
        established = state.lower().startswith("establ") or bool(re.match(r"^\d+/\d+/\d+/\d+", state))
        peers.append({
            "peer": peer_ip,
            "asn": asn,
            "state": state,
            "established": established,
        })
    established_count = sum(1 for p in peers if p["established"])
    return {
        "groups": int(groups) if groups else 0,
        "peers_total": int(peers_total) if peers_total else len(peers),
        "peers_down": int(peers_down) if peers_down else max(0, len(peers) - established_count),
        "peers_established": established_count,
        "peers": peers,
    }


def parse_system_alarms(text):
    """Same output layout as 'show chassis alarms'."""
    return parse_chassis_alarms(text)


def parse_routing_engine(text):
    """Parses 'show chassis routing-engine' for one or more REs (Slot 0 / Slot 1)."""
    text = text or ""
    engines = []
    chunks = re.split(r"^\s*Slot\s+(\d+):\s*$", text, flags=re.MULTILINE | re.IGNORECASE)
    # chunks = [preamble, slot, body, slot, body, ...]
    for i in range(1, len(chunks) - 1, 2):
        slot, body = chunks[i], chunks[i + 1]
        state = _search(r"Current state\s+(\S+)", body)
        temp = _search(r"^\s*Temperature\s+(\d+)\s+degrees", body, flags=re.IGNORECASE | re.MULTILINE)
        cpu_temp = _search(r"CPU temperature\s+(\d+)\s+degrees", body)
        mem = _search(r"Memory utilization\s+(\d+)\s+percent", body)
        dram = _search(r"DRAM\s+(\d+)\s*MB", body)
        # Prefer the 1-minute CPU block; fall back to the first Idle line.
        one_min = re.search(r"1 min CPU utilization:(.*?)(?:5 min CPU|15 min CPU|Start time|Model|$)", body, re.S | re.I)
        idle = _search(r"Idle\s+(\d+)\s+percent", one_min.group(1)) if one_min else None
        if idle is None:
            idle = _search(r"Idle\s+(\d+)\s+percent", body)
        load = _search(r"Load averages:.*?\n\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)", body, group=1, flags=re.S)
        uptime = _search(r"^\s*Uptime\s+(.+)$", body, flags=re.IGNORECASE | re.MULTILINE)
        reboot = _search(r"Last reboot reason\s+(.+)$", body, flags=re.IGNORECASE | re.MULTILINE)
        engines.append({
            "slot": int(slot),
            "state": state,
            "temp_c": int(temp) if temp else None,
            "cpu_temp_c": int(cpu_temp) if cpu_temp else None,
            "memory_pct": int(mem) if mem else None,
            "dram_mb": int(dram) if dram else None,
            "cpu_pct": (100 - int(idle)) if idle is not None else None,
            "load_1m": float(load) if load else None,
            "uptime": uptime.strip() if uptime else None,
            "last_reboot_reason": reboot.strip() if reboot else None,
        })
    return {"engines": engines}


ENV_ROW_RE = re.compile(r"^(Power|Temp|Fans?|Misc)\s+(.+?)\s{2,}(\S+)(?:\s{2,}(.*))?$")
ENV_OK_STATES = {"ok", "absent", "present", "online", "empty"}


def parse_chassis_environment(text):
    text = text or ""
    items = []
    for line in text.splitlines():
        m = ENV_ROW_RE.match(line.rstrip())
        if not m:
            continue
        cls, name, status, measurement = m.groups()
        items.append({
            "class": cls,
            "item": name.strip(),
            "status": status,
            "measurement": (measurement or "").strip(),
            "ok": status.lower() in ENV_OK_STATES,
        })
    faults = [i for i in items if not i["ok"]]
    return {"items": items, "fault_count": len(faults)}


STORAGE_SKIP_MOUNT_RE = re.compile(r"^(/dev(/|$)|/packages/|/junos(/|$)|/proc|/sys|/\.mount/(packages|jbundle|junos))")
STORAGE_SKIP_FS_RE = re.compile(r"^(devfs|procfs|fdescfs|tmpfs$|mfs:)")


def parse_system_storage(text):
    text = text or ""
    filesystems = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 6 or not parts[4].endswith("%"):
            continue
        fs, size, used, avail, cap, mount = parts[0], parts[1], parts[2], parts[3], parts[4], " ".join(parts[5:])
        try:
            cap_pct = int(cap.rstrip("%"))
        except ValueError:
            continue
        ignored = bool(STORAGE_SKIP_FS_RE.match(fs) or STORAGE_SKIP_MOUNT_RE.match(mount))
        filesystems.append({
            "filesystem": fs, "size": size, "used": used, "avail": avail,
            "capacity_pct": cap_pct, "mount": mount, "ignored": ignored,
        })
    considered = [f for f in filesystems if not f["ignored"]]
    return {
        "filesystems": filesystems,
        "max_capacity_pct": max((f["capacity_pct"] for f in considered), default=None),
    }


IFACE_PHY_RE = re.compile(r"^(\S+)\s+(up|down)\s+(up|down)\s*$", re.IGNORECASE)
IFACE_PHY_PREFIXES = ("ge-", "xe-", "et-", "mge-", "ae", "fxp", "em", "me", "irb", "vme", "reth", "fab")


def parse_interfaces_terse(text):
    """Physical interfaces only (units like ge-0/0/0.0 are skipped); records
    admin/link state plus the first IPv4 address seen on any logical unit."""
    text = text or ""
    interfaces = []
    current = None
    for line in text.splitlines():
        m = IFACE_PHY_RE.match(line.strip()) if line and not line[0].isspace() else None
        if m and "." not in m.group(1) and m.group(1).startswith(IFACE_PHY_PREFIXES):
            current = {"name": m.group(1), "admin": m.group(2).lower(), "link": m.group(3).lower(), "ip": ""}
            interfaces.append(current)
            continue
        # logical unit line: pick up inet address for the parent interface
        lm = re.match(r"^(\S+)\.\d+\s+(?:up|down)\s+(?:up|down)\s+inet\s+(\S+)", line)
        if lm:
            for itf in interfaces:
                if itf["name"] == lm.group(1) and not itf["ip"]:
                    itf["ip"] = lm.group(2)
    up = sum(1 for i in interfaces if i["admin"] == "up" and i["link"] == "up")
    admin_down = sum(1 for i in interfaces if i["admin"] == "down")
    link_down = sum(1 for i in interfaces if i["admin"] == "up" and i["link"] == "down")
    return {
        "total": len(interfaces),
        "up": up,
        "link_down": link_down,
        "admin_down": admin_down,
        "interfaces": interfaces,
    }


def evaluate_issues(summary: dict) -> list:
    """Return a list of human-readable issue strings for alert emails."""
    issues = []
    alarms = summary.get("chassis_alarms", {})
    if alarms.get("alarm_count", 0) > 0:
        issues.append(f"{alarms['alarm_count']} chassis alarm(s) currently active")

    ntp = summary.get("ntp_status", {})
    if ntp.get("synchronized") is False:
        issues.append("NTP is not synchronized")

    bgp = summary.get("bgp_summary", {})
    if bgp.get("peers_down", 0) > 0:
        down_peers = [p["peer"] for p in bgp.get("peers", []) if not p["established"]]
        if down_peers:
            issues.append(f"{bgp['peers_down']} BGP peer(s) down: {', '.join(down_peers)}")
        else:
            issues.append(f"{bgp['peers_down']} BGP peer(s) down")

    sys_alarms = summary.get("system_alarms", {})
    if sys_alarms.get("alarm_count", 0) > 0:
        issues.append(f"{sys_alarms['alarm_count']} system alarm(s) currently active")

    for eng in summary.get("routing_engine", {}).get("engines", []):
        tag = f"RE{eng['slot']}"
        if eng.get("cpu_pct") is not None and eng["cpu_pct"] >= RE_CPU_WARN_PCT:
            issues.append(f"{tag} CPU high: {eng['cpu_pct']}%")
        if eng.get("memory_pct") is not None and eng["memory_pct"] >= RE_MEM_WARN_PCT:
            issues.append(f"{tag} memory high: {eng['memory_pct']}%")
        if eng.get("temp_c") is not None and eng["temp_c"] >= RE_TEMP_WARN_C:
            issues.append(f"{tag} temperature high: {eng['temp_c']} C")

    env = summary.get("chassis_environment", {})
    for item in env.get("items", []):
        if not item["ok"]:
            issues.append(f"Environment fault: {item['class']} {item['item']} is {item['status']}")

    for fs in summary.get("system_storage", {}).get("filesystems", []):
        if not fs["ignored"] and fs["capacity_pct"] >= STORAGE_WARN_PCT:
            issues.append(f"Storage {fs['mount']} at {fs['capacity_pct']}% ({fs['avail']} free)")

    for itf in summary.get("interfaces_terse", {}).get("interfaces", []):
        # Unused access ports are normally admin-up/link-down, so only alert on LAG bundles.
        if itf["name"].startswith("ae") and itf["admin"] == "up" and itf["link"] == "down":
            issues.append(f"Aggregated interface {itf['name']} is down")

    return issues


def parse_all(raw: dict):
    uptime = parse_uptime(raw.get("uptime", ""))
    chassis_alarms = parse_chassis_alarms(raw.get("chassis_alarms", ""))
    ntp_status = parse_ntp_status(raw.get("ntp_status", ""))
    ntp_associations = parse_ntp_associations(raw.get("ntp_associations", ""))
    chassis_hardware = parse_chassis_hardware(raw.get("chassis_hardware", ""))
    bgp_summary = parse_bgp_summary(raw.get("bgp_summary", ""))
    system_alarms = parse_system_alarms(raw.get("system_alarms", ""))
    routing_engine = parse_routing_engine(raw.get("routing_engine", ""))
    chassis_environment = parse_chassis_environment(raw.get("chassis_environment", ""))
    system_storage = parse_system_storage(raw.get("system_storage", ""))
    interfaces_terse = parse_interfaces_terse(raw.get("interfaces_terse", ""))

    summary = {
        "collected_at": datetime.utcnow().isoformat() + "Z",
        "uptime": uptime,
        "chassis_alarms": chassis_alarms,
        "ntp_status": ntp_status,
        "ntp_associations": ntp_associations,
        "chassis_hardware": chassis_hardware,
        "bgp_summary": bgp_summary,
        "system_alarms": system_alarms,
        "routing_engine": routing_engine,
        "chassis_environment": chassis_environment,
        "system_storage": system_storage,
        "interfaces_terse": interfaces_terse,
    }

    engines = routing_engine.get("engines", [])
    def _max(key):
        vals = [e[key] for e in engines if e.get(key) is not None]
        return max(vals) if vals else None

    metrics = {
        "uptime_days": uptime.get("uptime_days"),
        "alarm_count": chassis_alarms.get("alarm_count"),
        "ntp_synchronized": 1.0 if ntp_status.get("synchronized") else 0.0,
        "ntp_stratum": ntp_status.get("stratum"),
        "ntp_offset_ms": ntp_status.get("offset_ms"),
        "ntp_peer_count": ntp_associations.get("peer_count"),
        "bgp_peers_total": bgp_summary.get("peers_total"),
        "bgp_peers_established": bgp_summary.get("peers_established"),
        "bgp_peers_down": bgp_summary.get("peers_down"),
        "system_alarm_count": system_alarms.get("alarm_count"),
        "re_cpu_pct": _max("cpu_pct"),
        "re_memory_pct": _max("memory_pct"),
        "re_temp_c": _max("temp_c"),
        "env_fault_count": chassis_environment.get("fault_count"),
        "storage_max_pct": system_storage.get("max_capacity_pct"),
        "interfaces_up": interfaces_terse.get("up"),
        "interfaces_link_down": interfaces_terse.get("link_down"),
    }

    issues = evaluate_issues(summary)
    return summary, metrics, issues


def collect_and_parse(switch: dict):
    raw = collect_raw(switch)
    summary, metrics, issues = parse_all(raw)
    return summary, metrics, issues, raw
