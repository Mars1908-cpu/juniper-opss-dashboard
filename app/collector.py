import logging
import re
from datetime import datetime

from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

logger = logging.getLogger("juniper_ops.collector")

COMMANDS = {
    "uptime": "show system uptime",
    "chassis_alarms": "show chassis alarms",
    "ntp_status": "show ntp status",
    "ntp_associations": "show ntp associations",
    "chassis_hardware": "show chassis hardware",
    "bgp_summary": "show bgp summary",
}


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
    """SSH into the switch and run the 6 configured show commands."""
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
                raw[key] = conn.send_command(cmd, read_timeout=30)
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

    return issues


def parse_all(raw: dict):
    uptime = parse_uptime(raw.get("uptime", ""))
    chassis_alarms = parse_chassis_alarms(raw.get("chassis_alarms", ""))
    ntp_status = parse_ntp_status(raw.get("ntp_status", ""))
    ntp_associations = parse_ntp_associations(raw.get("ntp_associations", ""))
    chassis_hardware = parse_chassis_hardware(raw.get("chassis_hardware", ""))
    bgp_summary = parse_bgp_summary(raw.get("bgp_summary", ""))

    summary = {
        "collected_at": datetime.utcnow().isoformat() + "Z",
        "uptime": uptime,
        "chassis_alarms": chassis_alarms,
        "ntp_status": ntp_status,
        "ntp_associations": ntp_associations,
        "chassis_hardware": chassis_hardware,
        "bgp_summary": bgp_summary,
    }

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
    }

    issues = evaluate_issues(summary)
    return summary, metrics, issues


def collect_and_parse(switch: dict):
    raw = collect_raw(switch)
    summary, metrics, issues = parse_all(raw)
    return summary, metrics, issues, raw
