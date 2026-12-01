import random
from datetime import datetime, timedelta

from . import database, crypto
from .collector import evaluate_issues

DEMO_HOST = "198.51.100.10"  # TEST-NET-2 (RFC 5737) - reserved for documentation, never a real device
DEMO_HARDWARE_ROWS = [
    ["Chassis", "", "", "VC9999DEMO", "EX4300-48P"],
    ["Routing Engine 0", "", "BUILTIN", "BUILTIN", "RE-EX4300"],
    ["FPC 0", "REV 15", "750-000000", "DEMO00001", "EX4300-48P"],
    ["Power Supply 0", "REV 05", "740-000000", "DEMO00002", "PSU 715W AC"],
    ["Fan Tray", "", "", "", "Fan Tray"],
]
NTP_REMOTES = [("10.0.0.1", ".GPS."), ("10.0.0.2", ".GPS.")]
BGP_PEERS = [("10.0.0.21", "65001"), ("10.0.0.22", "65002"), ("10.0.0.23", "65003")]


def _build_point(day_index: int, incident: bool, rng: random.Random):
    uptime_days = round(32 + day_index + rng.uniform(0, 0.9), 3)
    stratum = 2 if not incident else 16
    synchronized = not incident
    offset_ms = round(rng.uniform(-0.05, 0.05) if not incident else rng.uniform(5, 25), 3)

    ntp_peers = []
    for i, (remote, refid) in enumerate(NTP_REMOTES):
        reach = 0 if incident else 377
        ntp_peers.append({
            "selected": (i == 0 and not incident),
            "remote": remote,
            "refid": refid,
            "stratum": 1 if not incident else 16,
            "reach": reach,
            "delay": round(rng.uniform(0.2, 0.8), 3),
            "offset": round(rng.uniform(-0.05, 0.05), 3),
            "jitter": round(rng.uniform(0.05, 0.2), 3),
        })

    alarm_count = 1 if incident else 0
    alarms = []
    if incident:
        ts = (datetime.utcnow() - timedelta(days=day_index)).strftime("%Y-%m-%d %H:%M:%S UTC")
        alarms = [f"{ts}  Major  Power Supply 1 Failure (simulated demo alarm)"]

    bgp_peers = []
    for i, (peer, asn) in enumerate(BGP_PEERS):
        down = incident and i == 1
        bgp_peers.append({
            "peer": peer,
            "asn": asn,
            "state": "Active" if down else "Establ",
            "established": not down,
        })
    peers_established = sum(1 for p in bgp_peers if p["established"])
    peers_down = len(bgp_peers) - peers_established

    summary = {
        "collected_at": (datetime.utcnow() - timedelta(days=day_index)).isoformat() + "Z",
        "uptime": {
            "uptime_text": f"{32 + day_index} days, {rng.randint(0,23)}:{rng.randint(0,59):02d}",
            "booted_text": "demo data - no real device contacted",
            "load_average_1m": round(rng.uniform(0.05, 0.3), 2),
            "uptime_days": uptime_days,
        },
        "chassis_alarms": {"alarm_count": alarm_count, "alarms": alarms},
        "ntp_status": {
            "synchronized": synchronized,
            "stratum": stratum,
            "offset_ms": offset_ms,
            "refid": "10.0.0.1" if not incident else None,
        },
        "ntp_associations": {
            "peer_count": len(ntp_peers),
            "selected_present": any(p["selected"] for p in ntp_peers),
            "peers": ntp_peers,
        },
        "chassis_hardware": {"rows": DEMO_HARDWARE_ROWS},
        "bgp_summary": {
            "groups": 1,
            "peers_total": len(bgp_peers),
            "peers_established": peers_established,
            "peers_down": peers_down,
            "peers": bgp_peers,
        },
    }

    metrics = {
        "uptime_days": uptime_days,
        "alarm_count": alarm_count,
        "ntp_synchronized": 1.0 if synchronized else 0.0,
        "ntp_stratum": stratum,
        "ntp_offset_ms": offset_ms,
        "ntp_peer_count": len(ntp_peers),
        "bgp_peers_total": len(bgp_peers),
        "bgp_peers_established": peers_established,
        "bgp_peers_down": peers_down,
    }

    issues = evaluate_issues(summary)
    raw = {k: "<simulated demo data - no real command was run>" for k in [
        "uptime", "chassis_alarms", "ntp_status", "ntp_associations", "chassis_hardware", "bgp_summary"
    ]}
    return summary, metrics, issues, raw


def _next_available_name(base: str = "demo-switch") -> str:
    n = 1
    while database.get_switch_by_name(f"{base}{n}"):
        n += 1
    return f"{base}{n}"


def seed_demo_switch(num_days: int = 14) -> int:
    """Creates a new demo switch with simulated history and returns its id.
    No real network connection is ever made for a demo switch."""
    name = _next_available_name()
    password_enc = crypto.encrypt("demo")
    switch_id = database.add_switch(name, DEMO_HOST, 22, "demo", password_enc, is_demo=True)

    rng = random.Random(switch_id * 7919)
    incident_days = set(rng.sample(range(1, num_days), k=min(2, max(0, num_days - 1))))

    for day_index in range(num_days - 1, -1, -1):
        incident = day_index in incident_days
        summary, metrics, issues, raw = _build_point(day_index, incident, rng)
        collected_at = (datetime.utcnow() - timedelta(days=day_index)).strftime("%Y-%m-%d %H:%M:%S")
        database.save_collection_at(switch_id, collected_at, "success", summary, raw, issues)
        database.save_metrics_at(switch_id, collected_at, metrics)

    return switch_id


def generate_live_point(switch_id: int):
    """Used instead of a real SSH collection whenever 'Execute Now' or the daily
    scheduler runs against a demo switch - appends one new simulated data point."""
    rng = random.Random()
    incident = rng.random() < 0.15
    summary, metrics, issues, raw = _build_point(0, incident, rng)
    return summary, metrics, issues, raw
