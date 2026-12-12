#!/usr/bin/env python3
"""
NagarKavach Local Development & Security Server
Features:
- Serves the Leaflet-powered Civic Resilience Dashboard
- Hardened Content-Security-Policy (no wildcard *, no unsafe-eval, script-src 'self')
- Thread-safe DB access via DB_LOCK across API, simulator, and timer audits
- UUID4 ticket IDs + single-alert resolution per ticket
- Real HMAC-SHA256 chained Proof-of-Fix ledger & public /verify/{hash} verification
- Weighted Dijkstra Safe Path Finder over cached Mumbai GraphML road network
- Config-driven seeded simulation (simulation_config.json) & computed impact metrics
- Mumbai-bounded search API (GET /search?q=...&limit=10)

Usage:
    python local_server.py [--port 8000]
"""

import datetime
import hashlib
import hmac
import html
import io
import json
import os
import random
import sys
import threading
import time
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from graph_router import get_mumbai_graph, search_mumbai_places

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_DIR = os.path.join(BASE_DIR, "dashboard")
CONFIG_FILE = os.path.join(BASE_DIR, "simulator", "nodes_config.json")
SIM_CONFIG_FILE = os.path.join(BASE_DIR, "simulation_config.json")
ENV_FILE = os.path.join(BASE_DIR, ".env")


def load_env_file(path: str = ENV_FILE) -> None:
    """Loads key=value pairs from .env into os.environ if not already set."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


load_env_file()


def load_simulation_config(path: str = SIM_CONFIG_FILE) -> Dict[str, Any]:
    """Loads simulation parameters from simulation_config.json."""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "sim_seed": 42,
        "simulation_enabled": True,
        "initial_simulated_tickets": 0,
        "audit_delay_min_sec": 10,
        "audit_delay_max_sec": 30,
        "ticket_probabilities": {
            "DRAIN_UNCLOGGING": 0.4,
            "FLOOD_WATERLOGGING": 0.3,
            "LIGHT_REPAIR": 0.3,
        },
        "resolution_probabilities": {"VERIFIED_FIXED": 0.65, "REOPENED": 0.2, "OPEN": 0.15},
        "sensor_rates": {
            "drain_blockage_rise_min_cm": 0.15,
            "drain_blockage_rise_max_cm": 0.35,
            "rain_water_offset_min_cm": 15.0,
            "rain_water_offset_max_cm": 22.0,
            "rain_intensity_min_mmhr": 35.0,
            "rain_intensity_max_mmhr": 60.0,
        },
        "zones": ["Zone-A", "Zone-B", "Zone-C", "Zone-D"],
        "mumbai_wards": [],
    }


SIM_CONFIG: Dict[str, Any] = load_simulation_config()

# In-Memory State Store — EVERY access must hold DB_LOCK
DB_LOCK = threading.Lock()
DB: Dict[str, Any] = {
    "nodes": [],
    "readings": {},        # node_id -> list of recent readings
    "alerts": [],
    "tickets": [],
    "zone_scores": {},
    "scenario_active": {}, # node_id -> scenario string
    "proof_chain": [],     # ordered list of HMAC-chained proof records
}

ALLOWED_SCENARIOS = {"normal", "blocked", "rain", "light_fault", "fix_real", "fix_fake"}


def get_proof_secret() -> str:
    """Reads PROOF_SECRET from environment; never hardcodes secrets in source code."""
    secret = os.environ.get("PROOF_SECRET", "").strip()
    if not secret:
        raise RuntimeError(
            "PROOF_SECRET environment variable is not set. "
            "Set it in .env or SSM/environment before signing or verifying proofs."
        )
    return secret


def compute_evidence_hash(evidence_payload: Dict[str, Any]) -> str:
    """Computes deterministic SHA-256 hash of canonical evidence JSON."""
    canonical = json.dumps(evidence_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_proof_hmac(
    secret: str,
    ticket_id: str,
    node_id: str,
    prev_hash: str,
    timestamp: int,
    evidence_hash: str,
    result: str,
) -> str:
    """Computes HMAC-SHA256 over chained proof fields."""
    message = f"{ticket_id}|{node_id}|{prev_hash}|{timestamp}|{evidence_hash}|{result}"
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def make_ticket_id() -> Tuple[str, str]:
    """Returns (full_uuid4, display_id) ensuring collision-free ticket IDs."""
    full_id = str(uuid.uuid4())
    return full_id, f"TKT-{full_id[:8].upper()}"


def _new_ticket_dict(
    node_id: str,
    t_type: str,
    summary: str,
    priority: str = "MEDIUM",
    alert_id: Optional[str] = None,
    created_at: Optional[int] = None,
    is_simulated: bool = False,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
) -> Dict[str, Any]:
    full_id, display_id = make_ticket_id()
    now_ts = int(created_at if created_at is not None else time.time())
    return {
        "ticket_id": full_id,
        "display_id": display_id,
        "node_id": node_id,
        "alert_id": alert_id,
        "type": t_type,
        "summary": summary,
        "status": "OPEN",
        "priority": priority,
        "created_at": now_ts,
        "first_response_at": None,
        "resolved_at": None,
        "is_simulated": is_simulated,
        "lat": lat,
        "lon": lon,
    }


def _append_proof_record_locked(
    ticket: Dict[str, Any],
    evidence_payload: Dict[str, Any],
    verified_at: int,
    secret: str,
) -> Dict[str, Any]:
    """Appends a chained HMAC proof record while DB_LOCK is held."""
    prev_hash = DB["proof_chain"][-1]["proof_hash"] if DB["proof_chain"] else "GENESIS"
    evidence_hash = compute_evidence_hash(evidence_payload)
    result = "PASS"
    proof_hash = compute_proof_hmac(
        secret=secret,
        ticket_id=ticket["ticket_id"],
        node_id=ticket["node_id"],
        prev_hash=prev_hash,
        timestamp=verified_at,
        evidence_hash=evidence_hash,
        result=result,
    )
    record = {
        "index": len(DB["proof_chain"]),
        "proof_hash": proof_hash,
        "prev_hash": prev_hash,
        "ticket_id": ticket["ticket_id"],
        "display_id": ticket.get("display_id", f"TKT-{ticket['ticket_id'][:8].upper()}"),
        "node_id": ticket["node_id"],
        "timestamp": verified_at,
        "evidence_hash": evidence_hash,
        "result": result,
        "evidence": evidence_payload,
    }
    DB["proof_chain"].append(record)
    ticket["proof_hash"] = proof_hash
    ticket["prev_hash"] = prev_hash
    ticket["evidence_hash"] = evidence_hash
    return record


def generate_ticket(rng: random.Random, config: Dict[str, Any], nodes: List[Dict[str, Any]], now_ts: int) -> Dict[str, Any]:
    """Generates a realistic ticket using simulation_config.json probabilities and Mumbai wards."""
    t_probs = config.get("ticket_probabilities", {"DRAIN_UNCLOGGING": 1.0})
    t_types = list(t_probs.keys())
    t_weights = [float(t_probs[k]) for k in t_types]
    t_type = rng.choices(t_types, weights=t_weights, k=1)[0]

    is_light = "LIGHT" in t_type or "POWER" in t_type
    matching_nodes = [n for n in nodes if (n["type"] == "light" if is_light else n["type"] == "drain")]
    node = rng.choice(matching_nodes or nodes)

    wards = config.get("mumbai_wards") or []
    ward_info = rng.choice(wards) if wards else {"ward": node.get("zone", "Zone-A"), "name": node.get("lane", "Mumbai")}
    created_offset = rng.randint(1800, 14400)
    created_at = now_ts - created_offset

    summary = f"[{ward_info.get('ward', 'Ward')}] {t_type.replace('_', ' ').title()} near {node.get('lane', ward_info.get('name', 'Mumbai'))}"
    return _new_ticket_dict(
        node_id=node["node_id"],
        t_type=t_type,
        summary=summary,
        priority="HIGH" if "FLOOD" in t_type or "DRAIN" in t_type else "MEDIUM",
        created_at=created_at,
        is_simulated=True,
        lat=node.get("lat"),
        lon=node.get("lon"),
    )


def seed_simulated_tickets(reset: bool = False) -> None:
    """Seeds initial tickets from simulation_config.json and SIM_SEED when enabled."""
    global SIM_CONFIG
    SIM_CONFIG = load_simulation_config()
    if not SIM_CONFIG.get("simulation_enabled", True):
        return

    count = int(SIM_CONFIG.get("initial_simulated_tickets", 0))
    if count <= 0:
        return

    seed_val = int(os.environ.get("SIM_SEED", SIM_CONFIG.get("sim_seed", 42)))
    rng = random.Random(seed_val)
    secret = os.environ.get("PROOF_SECRET", "").strip()

    with DB_LOCK:
        if reset:
            DB["tickets"].clear()
            DB["alerts"].clear()
            DB["proof_chain"].clear()
        elif DB["tickets"]:
            return

        nodes_copy = list(DB["nodes"])
        if not nodes_copy:
            return

        now_ts = int(time.time())
        r_probs = SIM_CONFIG.get("resolution_probabilities", {"VERIFIED_FIXED": 0.65, "REOPENED": 0.2, "OPEN": 0.15})
        statuses = list(r_probs.keys())
        s_weights = [float(r_probs[k]) for k in statuses]

        for _ in range(count):
            t = generate_ticket(rng, SIM_CONFIG, nodes_copy, now_ts)
            target_status = rng.choices(statuses, weights=s_weights, k=1)[0]

            if target_status == "VERIFIED_FIXED" and secret:
                resp_delay = rng.randint(600, 3600)
                fix_delay = resp_delay + rng.randint(900, 5400)
                t["first_response_at"] = t["created_at"] + resp_delay
                t["closed_at"] = t["first_response_at"]
                t["verified_at"] = min(now_ts, t["created_at"] + fix_delay)
                t["resolved_at"] = t["verified_at"]
                t["status"] = "VERIFIED_FIXED"
                t["closed_by"] = "SimContractor-BMC"
                evidence_payload = {
                    "proof_version": "2.0-NagarKavach-HMAC",
                    "ticket_id": t["ticket_id"],
                    "node_id": t["node_id"],
                    "contractor_id": t["closed_by"],
                    "verified_at": t["verified_at"],
                    "verification_result": "PASS",
                    "simulated": True,
                    "metrics": {"baseline_verified": True},
                }
                _append_proof_record_locked(t, evidence_payload, t["verified_at"], secret)
            elif target_status == "REOPENED":
                resp_delay = rng.randint(600, 3000)
                t["first_response_at"] = t["created_at"] + resp_delay
                t["reopened_at"] = t["first_response_at"] + 15
                t["status"] = "REOPENED"
                t["rejection_reason"] = "Sensor baseline verification failed (simulated audit)"
            else:
                t["status"] = "OPEN"

            DB["tickets"].append(t)

        DB["tickets"].sort(key=lambda x: x["created_at"], reverse=True)


def load_nodes() -> None:
    """Loads sensor nodes from simulator/nodes_config.json and initializes DB."""
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
    else:
        loaded = []

    with DB_LOCK:
        DB["nodes"] = loaded
        for n in DB["nodes"]:
            n["consecutive_blockage_hits"] = 0
            DB["readings"][n["node_id"]] = []

    # Warm up graph cache once at startup
    try:
        get_mumbai_graph()
    except Exception as e:
        print(f"[!] Warning: Could not preload Mumbai graph: {e}")

    seed_simulated_tickets(reset=False)


# ==============================================================================
# Embedded IoT Simulator & Background Hooks Engine
# ==============================================================================
def _evaluate_zone_scores_locked(is_night: bool) -> None:
    """Computes formula: 35·Water + 25·Blockage + 20·Dark + 10·Mosquito + 10·Rain (caller holds DB_LOCK)."""
    zones = SIM_CONFIG.get("zones", ["Zone-A", "Zone-B", "Zone-C", "Zone-D"])
    for z in zones:
        z_nodes = [n for n in DB["nodes"] if n["zone"] == z]
        drains = [n for n in z_nodes if n["type"] == "drain"]
        lights = [n for n in z_nodes if n["type"] == "light"]

        water_ratios = []
        block_count = 0
        rain_sum = 0.0

        for d in drains:
            r = DB["readings"].get(d["node_id"], [])
            if r:
                latest = r[-1]
                w = latest["water_cm"]
                base = d.get("baseline_cm", 12.0)
                crit = d.get("critical_cm", 55.0)
                water_ratios.append(max(0.0, min(1.0, (w - base) / max(1.0, (crit - base)))))
                if latest["is_raining"]:
                    rain_sum += 0.8
                if d.get("consecutive_blockage_hits", 0) >= 3:
                    block_count += 1

        norm_water = (sum(water_ratios) / len(water_ratios)) if water_ratios else 0.0
        norm_block = (block_count / len(drains)) if drains else 0.0
        norm_rain = (rain_sum / len(drains)) if drains else 0.0
        norm_mosquito = norm_water * 0.7

        outages = 0
        for l in lights:
            r = DB["readings"].get(l["node_id"], [])
            if r and (not r[-1]["lamp_on"] or r[-1]["lux"] < 15.0):
                outages += 1
        norm_dark = (outages / len(lights)) if lights else 0.0

        score = (35 * norm_water) + (25 * norm_block) + (20 * norm_dark) + (10 * norm_mosquito) + (10 * norm_rain)
        score = round(max(0.0, min(100.0, score)), 1)
        band = "GREEN" if score < 30.0 else "AMBER" if score <= 60.0 else "RED"

        DB["zone_scores"][z] = {
            "zone": z,
            "score": score,
            "band": band,
            "components": {
                "water_pct": round(norm_water * 100, 1),
                "blockage_pct": round(norm_block * 100, 1),
                "dark_pct": round(norm_dark * 100, 1),
            },
        }


def evaluate_zone_scores(is_night: bool) -> None:
    """Thread-safe zone hazard score recalculation."""
    with DB_LOCK:
        _evaluate_zone_scores_locked(is_night)


def step_simulation(evaluate_zones: bool = True) -> None:
    """Runs a single simulation tick across all nodes under DB_LOCK."""
    rates = SIM_CONFIG.get("sensor_rates", {})
    rise_min = float(rates.get("drain_blockage_rise_min_cm", 0.15))
    rise_max = float(rates.get("drain_blockage_rise_max_cm", 0.35))
    rain_off_min = float(rates.get("rain_water_offset_min_cm", 15.0))
    rain_off_max = float(rates.get("rain_water_offset_max_cm", 22.0))
    rain_int_min = float(rates.get("rain_intensity_min_mmhr", 35.0))
    rain_int_max = float(rates.get("rain_intensity_max_mmhr", 60.0))

    with DB_LOCK:
        now_ts = int(time.time())
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ist_hour = (now_utc.hour + 5 + ((now_utc.minute + 30) // 60)) % 24
        is_night = ist_hour >= 18 or ist_hour < 7

        for n in DB["nodes"]:
            nid = n["node_id"]
            ntype = n["type"]
            scenario = DB["scenario_active"].get(nid, "normal")

            if ntype == "drain":
                baseline = float(n.get("baseline_cm", 12.0))
                max_depth = float(n.get("max_depth_cm", 75.0))
                prev_readings = DB["readings"].get(nid, [])
                prev_water = prev_readings[-1]["water_cm"] if prev_readings else baseline

                is_rain = (scenario == "rain")
                rain_intensity = random.uniform(rain_int_min, rain_int_max) if is_rain else 0.0

                if scenario in ("blocked", "fix_fake"):
                    new_water = min(max_depth, prev_water + random.uniform(rise_min, rise_max))
                    flow_rate = max(0.5, 10.0 - (new_water / 5.0))
                elif scenario == "rain":
                    new_water = baseline + random.uniform(rain_off_min, rain_off_max)
                    flow_rate = 18.5
                elif scenario in ("normal", "fix_real"):
                    new_water = max(2.0, baseline + random.uniform(-0.3, 0.3))
                    flow_rate = 8.5
                else:
                    new_water = max(2.0, baseline + random.uniform(-0.2, 0.2))
                    flow_rate = 8.0

                status = "NORMAL"
                if new_water >= float(n.get("critical_cm", 55.0)):
                    status = "CRITICAL_OVERFLOW"
                elif new_water >= float(n.get("warning_cm", 35.0)):
                    status = "WARNING"
                elif scenario in ("blocked", "fix_fake"):
                    status = "BLOCKAGE_RISING"

                payload = {
                    "node_id": nid,
                    "type": "drain",
                    "zone": n["zone"],
                    "lane": n.get("lane", ""),
                    "water_cm": round(new_water, 2),
                    "baseline_cm": baseline,
                    "flow_rate_lps": round(flow_rate, 2),
                    "is_raining": is_rain,
                    "rain_intensity_mmhr": round(rain_intensity, 1),
                    "status": status,
                    "scenario": scenario,
                    "ts": now_ts,
                }
                DB["readings"].setdefault(nid, []).append(payload)
                if len(DB["readings"][nid]) > 30:
                    DB["readings"][nid].pop(0)

                if len(DB["readings"][nid]) >= 3:
                    r_new = DB["readings"][nid][-1]
                    r_old = DB["readings"][nid][-3]
                    d_time_min = max((r_new["ts"] - r_old["ts"]) / 60.0, 0.05)
                    slope = (r_new["water_cm"] - r_old["water_cm"]) / d_time_min

                    if slope > float(n.get("slope_threshold_cm_min", 0.8)) and not is_rain:
                        n["consecutive_blockage_hits"] = n.get("consecutive_blockage_hits", 0) + 1
                        if n["consecutive_blockage_hits"] >= 3:
                            existing = any(
                                a["node_id"] == nid and a["type"] == "DRAIN_BLOCKAGE" and a["status"] == "ACTIVE"
                                for a in DB["alerts"]
                            )
                            if not existing:
                                alert_id = f"ALT-{uuid.uuid4().hex[:10].upper()}"
                                alert_msg = f"Rapid rate of rise detected on {nid} ({slope:.2f} cm/min). Water at {new_water:.1f}cm."
                                DB["alerts"].insert(0, {
                                    "alert_id": alert_id,
                                    "node_id": nid,
                                    "type": "DRAIN_BLOCKAGE",
                                    "severity": "CRITICAL",
                                    "message": alert_msg,
                                    "status": "ACTIVE",
                                    "created_at": now_ts,
                                })
                                ticket = _new_ticket_dict(
                                    node_id=nid,
                                    t_type="DRAIN_UNCLOGGING",
                                    summary=f"Drain blockage reported at {n.get('lane', '')}",
                                    priority="HIGH",
                                    alert_id=alert_id,
                                    created_at=now_ts,
                                    is_simulated=True,
                                    lat=n.get("lat"),
                                    lon=n.get("lon"),
                                )
                                DB["tickets"].insert(0, ticket)
                                print(f"[HOOK-1 ALERT] Blockage detected on {nid}! Created ticket {ticket['display_id']}")
                    else:
                        n["consecutive_blockage_hits"] = 0

            elif ntype == "light":
                wattage = float(n.get("wattage", 90.0))
                is_fault = scenario in ("light_fault", "fix_fake")

                if is_fault:
                    lamp_on = False
                    lux = random.uniform(1.0, 4.5)
                    status = "OUTAGE"
                    existing = any(
                        a["node_id"] == nid and a["type"] == "LIGHT_OUTAGE" and a["status"] == "ACTIVE"
                        for a in DB["alerts"]
                    )
                    if not existing:
                        alert_id = f"ALT-{uuid.uuid4().hex[:10].upper()}"
                        DB["alerts"].insert(0, {
                            "alert_id": alert_id,
                            "node_id": nid,
                            "type": "LIGHT_OUTAGE",
                            "severity": "MEDIUM",
                            "message": f"Night streetlight outage detected on {nid} ({n.get('lane', '')}). Measured lux: {lux:.1f} lx.",
                            "status": "ACTIVE",
                            "created_at": now_ts,
                        })
                        ticket = _new_ticket_dict(
                            node_id=nid,
                            t_type="LIGHT_REPAIR",
                            summary=f"Streetlight outage at {n.get('lane', '')}",
                            priority="MEDIUM",
                            alert_id=alert_id,
                            created_at=now_ts,
                            is_simulated=True,
                            lat=n.get("lat"),
                            lon=n.get("lon"),
                        )
                        DB["tickets"].insert(0, ticket)
                else:
                    lamp_on = True
                    lux = random.uniform(50.0, 75.0)
                    status = "LAMP_ON"

                payload = {
                    "node_id": nid,
                    "type": "light",
                    "zone": n["zone"],
                    "lane": n.get("lane", ""),
                    "lamp_on": lamp_on,
                    "lux": round(lux, 1),
                    "power_watts": round(wattage if lamp_on else 0.0, 1),
                    "is_night": is_night,
                    "status": status,
                    "scenario": scenario,
                    "ts": now_ts,
                }
                DB["readings"].setdefault(nid, []).append(payload)
                if len(DB["readings"][nid]) > 30:
                    DB["readings"][nid].pop(0)

        if evaluate_zones:
            _evaluate_zone_scores_locked(is_night)


def simulation_worker() -> None:
    print("[*] NagarKavach Simulation Engine started. Generating live node telemetry...")
    step = 0
    while True:
        try:
            step += 1
            step_simulation(evaluate_zones=(step % 2 == 0))
            time.sleep(3.0)
        except Exception as e:
            print(f"[!] Simulator error: {e}")
            time.sleep(3.0)


# ==============================================================================
# Hardened CSP & Security Headers
# ==============================================================================
_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
    "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
    "img-src 'self' data: blob: https://api.maptiler.com https://*.basemaps.cartocdn.com https://tile.openstreetmap.org; "
    "connect-src 'self' https://api.maptiler.com https://*.basemaps.cartocdn.com https://tile.openstreetmap.org; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none';"
)

SECURITY_HEADERS = [
    ("Content-Security-Policy", _CSP_HEADER),
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
    ("Access-Control-Allow-Headers", "Content-Type, Authorization"),
]


# ==============================================================================
# Hook 3: Asynchronous Pending Audit + HMAC-Chained Proof Verification
# ==============================================================================
def verify_ticket(ticket_id: str) -> Optional[Dict[str, Any]]:
    """Timer callback (or direct audit): verifies sensor state, builds HMAC chain, resolves ONLY own alert."""
    with DB_LOCK:
        t = next((x for x in DB["tickets"] if x["ticket_id"] == ticket_id), None)
        if not t:
            return None
        nid = t["node_id"]
        node = dict(next((n for n in DB["nodes"] if n["node_id"] == nid), {}))
        readings = list(DB["readings"].get(nid, []))
        latest = dict(readings[-1]) if readings else {}
        ticket_snapshot = dict(t)

    # Evaluate physical telemetry outside DB_LOCK
    verified = False
    rejection_reason = ""
    if node.get("type") == "drain":
        baseline = float(node.get("baseline_cm", 12.0))
        current = float(latest.get("water_cm", baseline + 10.0))
        if current <= (baseline + 5.0):
            verified = True
        else:
            rejection_reason = f"Drain water level is still elevated at {current:.1f} cm (baseline: {baseline:.1f} cm)."
    elif node.get("type") == "light":
        lux_thresh = float(node.get("lux_threshold", 20.0))
        lux = float(latest.get("lux", 0.0))
        lamp = bool(latest.get("lamp_on", False))
        if lamp and lux >= lux_thresh:
            verified = True
        else:
            rejection_reason = f"Streetlight still reports outage (Lux: {lux:.1f} lx)."
    else:
        verified = True  # Generic citizen report

    now_ts = int(time.time())

    if verified:
        secret = get_proof_secret()
        evidence_payload = {
            "proof_version": "2.0-NagarKavach-HMAC",
            "ticket_id": ticket_id,
            "display_id": ticket_snapshot.get("display_id"),
            "node_id": nid,
            "contractor_id": ticket_snapshot.get("closed_by", "FieldContractor"),
            "verified_at": now_ts,
            "verification_result": "PASS",
            "metrics": latest or {"status": "CITIZEN_REPORT_CONFIRMED"},
        }
        with DB_LOCK:
            t_live = next((x for x in DB["tickets"] if x["ticket_id"] == ticket_id), None)
            if not t_live:
                return None
            t_live["status"] = "VERIFIED_FIXED"
            t_live["verified_at"] = now_ts
            t_live["resolved_at"] = now_ts
            t_live["verification_due_at"] = None
            record = _append_proof_record_locked(t_live, evidence_payload, now_ts, secret)

            # Resolve ONLY this ticket's own linked alert (never unrelated alerts on the same node)
            own_alert_id = t_live.get("alert_id")
            if own_alert_id:
                for a in DB["alerts"]:
                    if a.get("alert_id") == own_alert_id:
                        a["status"] = "RESOLVED"
                        a["resolved_at"] = now_ts
                        break

            print(f"[+] Ticket {t_live.get('display_id')} VERIFIED FIXED! Proof HMAC: {record['proof_hash'][:16]}...")
            return dict(t_live)
    else:
        with DB_LOCK:
            t_live = next((x for x in DB["tickets"] if x["ticket_id"] == ticket_id), None)
            if not t_live:
                return None
            t_live["status"] = "REOPENED"
            t_live["rejection_reason"] = rejection_reason
            t_live["reopened_at"] = now_ts
            t_live["verification_due_at"] = None
            DB["alerts"].insert(0, {
                "alert_id": f"ALT-FRAUD-{uuid.uuid4().hex[:10].upper()}",
                "node_id": nid,
                "ticket_id": ticket_id,
                "type": "TICKET_FRAUD_OR_UNRESOLVED",
                "severity": "CRITICAL",
                "message": f"PROOF-OF-FIX REJECTION: {rejection_reason}",
                "status": "ACTIVE",
                "created_at": now_ts,
            })
            print(f"[!] Ticket {t_live.get('display_id')} REOPENED due to verification failure!")
            return dict(t_live)


def start_pending_audit(ticket_id: str, closed_by: str = "FieldContractor", delay_override: Optional[int] = None) -> Tuple[int, Dict[str, Any]]:
    """Moves ticket to PENDING_VERIFICATION immediately and schedules non-blocking Timer audit."""
    min_delay = int(SIM_CONFIG.get("audit_delay_min_sec", 10))
    max_delay = int(SIM_CONFIG.get("audit_delay_max_sec", 30))
    delay = int(delay_override) if delay_override is not None else random.randint(min_delay, max_delay)
    now_ts = int(time.time())
    due_ts = now_ts + delay

    with DB_LOCK:
        t = next((x for x in DB["tickets"] if x["ticket_id"] == ticket_id), None)
        if not t:
            return 404, {"error": "Ticket not found"}
        t["status"] = "PENDING_VERIFICATION"
        t["closed_by"] = html.escape(str(closed_by or "FieldContractor"))
        t["closed_at"] = now_ts
        if not t.get("first_response_at"):
            t["first_response_at"] = now_ts
        t["verification_delay_sec"] = delay
        t["verification_due_at"] = due_ts
        t_copy = dict(t)

    timer = threading.Timer(float(delay), verify_ticket, args=[ticket_id])
    timer.daemon = True
    timer.start()
    print(f"[HOOK-3 PENDING] Ticket {t_copy.get('display_id')} scheduled for verification in {delay}s")
    return 200, {
        "message": f"Audit scheduled in {delay}s",
        "verification_delay_sec": delay,
        "verification_due_at": due_ts,
        "ticket": t_copy,
    }


def verify_proof_hash(target_hash: str) -> Dict[str, Any]:
    """Verifies a proof hash and the integrity of the entire preceding HMAC chain."""
    target_hash = (target_hash or "").strip()
    if not target_hash:
        return {"valid": False, "chain_valid": False, "reason": "Empty proof hash"}

    with DB_LOCK:
        chain_copy = [json.loads(json.dumps(r)) for r in DB["proof_chain"]]
        tickets_by_id = {t["ticket_id"]: dict(t) for t in DB["tickets"]}

    if not chain_copy:
        return {
            "valid": False,
            "chain_valid": False,
            "proof_hash": target_hash,
            "reason": "Proof hash not found in ledger",
        }

    try:
        secret = get_proof_secret()
    except RuntimeError as e:
        return {"valid": False, "chain_valid": False, "proof_hash": target_hash, "reason": str(e)}

    target_idx = None
    for idx, rec in enumerate(chain_copy):
        if rec.get("proof_hash") == target_hash:
            target_idx = idx
            break

    # Also detect if someone tampered with ticket.proof_hash directly in tickets table
    if target_idx is None:
        return {
            "valid": False,
            "chain_valid": False,
            "proof_hash": target_hash,
            "reason": "Proof hash not found or tampered in ledger",
        }

    chain_broken_reason = None
    for idx in range(len(chain_copy)):
        rec = chain_copy[idx]
        expected_prev = "GENESIS" if idx == 0 else chain_copy[idx - 1]["proof_hash"]
        if rec.get("prev_hash") != expected_prev:
            chain_broken_reason = f"Chain broken at link #{idx}: prev_hash mismatch"
            if idx <= target_idx:
                break

        ev_hash = compute_evidence_hash(rec.get("evidence", {}))
        if rec.get("evidence_hash") != ev_hash:
            chain_broken_reason = f"Evidence tampered at link #{idx}: SHA-256 mismatch"
            if idx <= target_idx:
                break

        expected_hmac = compute_proof_hmac(
            secret=secret,
            ticket_id=str(rec.get("ticket_id", "")),
            node_id=str(rec.get("node_id", "")),
            prev_hash=str(rec.get("prev_hash", "")),
            timestamp=int(rec.get("timestamp", 0)),
            evidence_hash=str(rec.get("evidence_hash", "")),
            result=str(rec.get("result", "")),
        )
        if not hmac.compare_digest(str(rec.get("proof_hash", "")), expected_hmac):
            chain_broken_reason = f"HMAC signature mismatch at link #{idx} (tampered record)"
            if idx <= target_idx:
                break

        linked_ticket = tickets_by_id.get(rec.get("ticket_id"))
        if linked_ticket and (
            linked_ticket.get("proof_hash") != rec.get("proof_hash")
            or linked_ticket.get("node_id") != rec.get("node_id")
        ):
            chain_broken_reason = f"Ticket record mismatch at link #{idx} (DB tampered)"
            if idx <= target_idx:
                break

    target_rec = chain_copy[target_idx]
    next_hash = chain_copy[target_idx + 1]["proof_hash"] if (target_idx + 1) < len(chain_copy) else None
    is_valid = chain_broken_reason is None

    return {
        "valid": is_valid,
        "chain_valid": is_valid,
        "reason": "Cryptographic HMAC chain intact and verified" if is_valid else chain_broken_reason,
        "proof_hash": target_rec["proof_hash"],
        "prev_hash": target_rec["prev_hash"],
        "next_hash": next_hash,
        "ticket_id": target_rec["ticket_id"],
        "display_id": target_rec.get("display_id"),
        "node_id": target_rec["node_id"],
        "timestamp": target_rec["timestamp"],
        "evidence_hash": target_rec["evidence_hash"],
        "evidence_url": f"/evidence/{target_rec['ticket_id']}",
        "evidence": target_rec.get("evidence"),
        "ticket": tickets_by_id.get(target_rec["ticket_id"]),
    }


def _is_flood_ticket(t: Dict[str, Any]) -> bool:
    tt = str(t.get("type", "")).upper()
    return "DRAIN" in tt or "FLOOD" in tt or "DEBRIS" in tt or "MOSQUITO" in tt


def _is_power_ticket(t: Dict[str, Any]) -> bool:
    tt = str(t.get("type", "")).upper()
    return "LIGHT" in tt or "POWER" in tt


def compute_impact_metrics(tickets_snapshot: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes dashboard impact metrics strictly from ticket records (never hardcoded)."""
    total = len(tickets_snapshot)
    verified = [t for t in tickets_snapshot if t.get("status") == "VERIFIED_FIXED"]
    reopened = [t for t in tickets_snapshot if t.get("status") == "REOPENED"]
    pending = [t for t in tickets_snapshot if t.get("status") == "PENDING_VERIFICATION"]

    flood_resolved = [
        t for t in verified
        if _is_flood_ticket(t) and t.get("resolved_at") and t.get("created_at")
    ]
    flood_hours = round(
        sum(max(0.0, (int(t["resolved_at"]) - int(t["created_at"])) / 3600.0) for t in flood_resolved),
        2,
    )
    outages = sum(1 for t in tickets_snapshot if _is_power_ticket(t))

    responded = [
        t for t in tickets_snapshot
        if t.get("first_response_at") and t.get("created_at")
    ]
    if responded:
        avg_resp_sec = sum(max(0.0, int(t["first_response_at"]) - int(t["created_at"])) for t in responded) / len(responded)
        avg_response_hours = round(avg_resp_sec / 3600.0, 2)
        avg_response_seconds = round(avg_resp_sec, 1)
    else:
        avg_response_hours = 0.0
        avg_response_seconds = 0.0

    resolution_rate = round((len(verified) / total) * 100.0, 1) if total > 0 else 0.0
    is_simulated = any(t.get("is_simulated") for t in tickets_snapshot) or bool(SIM_CONFIG.get("simulation_enabled", False))

    return {
        "has_data": total > 0,
        "source": "computed_from_tickets",
        "is_simulated": is_simulated,
        "verified_fix_rate_pct": resolution_rate,
        "total_tickets": total,
        "verified_fixes": len(verified),
        "fraudulent_reopened": len(reopened),
        "pending_audits": len(pending),
        "avg_resolution_hours": avg_response_hours,
        "avg_response_seconds": avg_response_seconds,
        "estimated_flood_hours_averted": flood_hours,
        "outages_caught_automatically": outages,
    }


def _generate_qr_png(content: str) -> bytes:
    """Generates a PNG QR code for proof verification links."""
    import qrcode

    qr = qrcode.QRCode(version=1, box_size=6, border=2)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ==============================================================================
# Shared API Dispatchers (All DB reads copied under DB_LOCK; heavy work outside)
# ==============================================================================
def handle_api_get(path: str, query_string: str = "") -> Optional[Tuple[int, Any]]:
    """Handles REST GET endpoints. Returns (status, data) or None for static/HTML files."""
    if path == "/nodes":
        with DB_LOCK:
            nodes_copy = [dict(n) for n in DB["nodes"]]
        return 200, {"nodes": nodes_copy, "count": len(nodes_copy)}

    if path == "/latest":
        with DB_LOCK:
            latest = {nid: dict(r[-1]) for nid, r in DB["readings"].items() if r}
        return 200, {"latest": latest, "timestamp": int(time.time())}

    if path == "/alerts":
        with DB_LOCK:
            alerts_copy = [dict(a) for a in DB["alerts"][:50]]
            total_alerts = len(DB["alerts"])
        return 200, {"alerts": alerts_copy, "count": total_alerts}

    if path == "/zones":
        with DB_LOCK:
            zones_copy = [json.loads(json.dumps(z)) for z in DB["zone_scores"].values()]
        return 200, {"zones": zones_copy}

    if path == "/tickets":
        with DB_LOCK:
            tickets_copy = [dict(t) for t in DB["tickets"]]
        return 200, {"tickets": tickets_copy, "count": len(tickets_copy)}

    if path == "/impact":
        with DB_LOCK:
            tickets_copy = [dict(t) for t in DB["tickets"]]
        return 200, compute_impact_metrics(tickets_copy)

    if path == "/search":
        params = parse_qs(query_string or "")
        q = (params.get("q") or [""])[0]
        raw_limit = (params.get("limit") or ["10"])[0]
        try:
            limit = int(raw_limit)
        except ValueError:
            return 400, {"error": "limit must be an integer between 1 and 20"}
        if limit < 1 or limit > 20:
            return 400, {"error": "limit must be between 1 and 20"}

        with DB_LOCK:
            nodes_copy = [dict(n) for n in DB["nodes"]]
        results = search_mumbai_places(q, limit=limit, sensor_nodes=nodes_copy)
        return 200, {
            "query": q,
            "limit": limit,
            "count": len(results),
            "results": results,
            "message": "" if results else "No results in Mumbai",
        }

    if path.startswith("/verify/"):
        target_hash = path[len("/verify/"):].strip("/")
        if not target_hash:
            return None  # Serve /verify HTML page
        return 200, verify_proof_hash(target_hash)

    if path.startswith("/evidence/"):
        ticket_id = path[len("/evidence/"):].strip("/")
        with DB_LOCK:
            rec = next((json.loads(json.dumps(r)) for r in DB["proof_chain"] if r["ticket_id"] == ticket_id), None)
        if not rec:
            return 404, {"error": "Evidence certificate not found"}
        return 200, rec

    return None


def handle_api_post(path: str, body: dict) -> Tuple[int, Dict[str, Any]]:
    """Handles REST POST endpoints with short DB_LOCK critical sections."""
    if path == "/scenario":
        node_id = body.get("node")
        zone = body.get("zone")
        scenario = body.get("scenario", "normal")

        if scenario not in ALLOWED_SCENARIOS:
            return 400, {"error": "Invalid scenario name"}

        with DB_LOCK:
            if node_id == "ALL":
                DB["scenario_active"].clear()
                for a in DB["alerts"]:
                    a["status"] = "RESOLVED"
            elif node_id:
                node_id = html.escape(str(node_id))
                DB["scenario_active"][node_id] = scenario
            elif zone:
                zone = html.escape(str(zone))
                for n in DB["nodes"]:
                    if n["zone"] == zone:
                        DB["scenario_active"][n["node_id"]] = scenario

        # Advance one simulation tick so changes reflect right away on sensors
        step_simulation(evaluate_zones=True)
        print(f"[SCENARIO TRIGGERED] node={node_id}, zone={zone}, scenario='{scenario}'")
        return 200, {"message": f"Scenario {scenario} applied", "status": "ok"}

    if path == "/tickets":
        node_id = html.escape(str(body.get("node_id", "MANUAL-REPORT")))[:64]
        t_type = html.escape(str(body.get("type", "CIVIC_REPORT")))[:64]
        summary = html.escape(str(body.get("summary", "Field issue reported")))[:512]
        priority = html.escape(str(body.get("priority", "MEDIUM")))[:16]
        alert_id = body.get("alert_id")
        lat = body.get("lat")
        lon = body.get("lon")

        ticket = _new_ticket_dict(
            node_id=node_id,
            t_type=t_type,
            summary=summary,
            priority=priority,
            alert_id=html.escape(str(alert_id)) if alert_id else None,
            is_simulated=False,
            lat=float(lat) if lat is not None else None,
            lon=float(lon) if lon is not None else None,
        )
        with DB_LOCK:
            if ticket["lat"] is None or ticket["lon"] is None:
                sn = next((n for n in DB["nodes"] if n["node_id"] == node_id), None)
                if sn:
                    ticket["lat"] = sn.get("lat")
                    ticket["lon"] = sn.get("lon")
            DB["tickets"].insert(0, ticket)
            ticket_copy = dict(ticket)
        return 201, {"message": "Ticket created", "ticket": ticket_copy}

    if path.startswith("/tickets/") and path.endswith("/close"):
        parts = path.split("/")
        ticket_id = parts[2] if len(parts) > 2 else ""
        closed_by = body.get("closed_by", "FieldContractor")
        delay_override = body.get("delay_sec")
        if delay_override is not None:
            try:
                delay_override = max(0, min(60, int(delay_override)))
            except (ValueError, TypeError):
                delay_override = None
        return start_pending_audit(ticket_id, closed_by=closed_by, delay_override=delay_override)

    if path == "/routes":
        try:
            start_lat = float(body.get("start_lat", 19.1860))
            start_lon = float(body.get("start_lon", 72.9759))
            dest_lat = float(body.get("dest_lat", 19.1245))
            dest_lon = float(body.get("dest_lon", 72.9050))
        except (ValueError, TypeError):
            start_lat, start_lon = 19.1860, 72.9759
            dest_lat, dest_lon = 19.1245, 72.9050
        travel_mode = str(body.get("travel_mode", "walk"))

        # Copy graph inputs inside short DB_LOCK, run Dijkstra outside lock
        with DB_LOCK:
            nodes_copy = [dict(n) for n in DB["nodes"]]
            readings_copy = {nid: [dict(r[-1])] for nid, r in DB["readings"].items() if r}
            tickets_copy = [dict(t) for t in DB["tickets"]]
            zones_copy = {k: dict(v) for k, v in DB["zone_scores"].items()}

        graph = get_mumbai_graph()
        penalties, reasons = graph.compute_edge_hazards(nodes_copy, readings_copy, tickets_copy, zones_copy)
        shortest = graph.dijkstra_route(
            start_lat, start_lon, dest_lat, dest_lon, penalties, reasons, mode="shortest", travel_mode=travel_mode
        )
        safest = graph.dijkstra_route(
            start_lat, start_lon, dest_lat, dest_lon, penalties, reasons, mode="safest", travel_mode=travel_mode
        )
        return 200, {
            "shortest_route": shortest,
            "safest_route": safest,
            "graph_source": "mumbai_graph.graphml",
        }

    return 404, {"error": "Not found"}


# ==============================================================================
# Secure HTTP Request Handler (Dashboard + REST API)
# ==============================================================================
class NagarKavachHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DASHBOARD_DIR, **kwargs)

    def send_security_headers(self) -> None:
        """Applies hardened security headers."""
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)

    def do_OPTIONS(self) -> None:
        self.send_response(200)
        self.end_headers()

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path.startswith("/qr/"):
            target_hash = url.path[len("/qr/"):].strip("/")
            png_bytes = _generate_qr_png(f"/verify?hash={target_hash}")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.end_headers()
            self.wfile.write(png_bytes)
            return

        if url.path == "/favicon.ico":
            self.path = "/logo.png"
            super().do_GET()
            return

        if url.path in {"/verify", "/verify/"}:
            self.path = "/index.html"
            super().do_GET()
            return

        result = handle_api_get(url.path, url.query)
        if result is not None:
            self.respond_json(*result)
        else:
            super().do_GET()

    def end_headers(self) -> None:
        self.send_security_headers()
        super().end_headers()

    def do_POST(self) -> None:
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        body_bytes = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(body_bytes.decode("utf-8"))
        except Exception:
            body = {}
        status, data = handle_api_post(url.path, body)
        self.respond_json(status, data)

    def respond_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        port = int(sys.argv[1])

    load_nodes()
    step_simulation(evaluate_zones=True)

    sim_thread = threading.Thread(target=simulation_worker, daemon=True)
    sim_thread.start()

    server_address = ("", port)
    httpd = ThreadingHTTPServer(server_address, NagarKavachHandler)
    print("\n=========================================================================")
    print(f"  NagarKavach (नगर कवच) — Civic Resilience Platform Live")
    print(f"  Local Dev: http://localhost:{port}  (Prod: port 80 via Nginx)")
    print("=========================================================================\n")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Shutting down NagarKavach server...")
        httpd.server_close()


if __name__ == "__main__":
    main()
