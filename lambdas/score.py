"""
Lambda: score (Hook 2 - Streetlight Audits & Zone Hazard Scoring)
Trigger: EventBridge Rule (every 2-5 minutes)

Formula:
  Score = 35·Water + 25·Blockage + 20·Dark + 10·Mosquito + 10·Rain
  Normalized 0 to 100.
  Bands:
    - Green (< 30): Safe & optimal civic conditions
    - Amber (30 - 60): Caution, elevated standing water / spot outages
    - Red (> 60): Severe flood risk, dark corridors, or hazard

Mosquito Risk Index (without physical traps):
  Calculated from prolonged standing water duration above baseline + rain factor.
  Standing water > baseline for > 15-30 mins in Indian monsoon climate represents
  high probability larval breeding conditions.
"""

import os
import time
import json
import datetime
from decimal import Decimal
from typing import Dict, Any, List
try:
    import boto3
except ImportError:
    boto3 = None
from common import (
    dynamodb,
    NODES_TABLE,
    READINGS_TABLE,
    ALERTS_TABLE,
    ZONE_SCORES_TABLE,
    query_last_readings,
    create_alert
)

# Tunable Weights
DEFAULT_WEIGHTS = {
    "water": 35.0,
    "blockage": 25.0,
    "dark": 20.0,
    "mosquito": 10.0,
    "rain": 10.0
}


def is_night_in_mumbai() -> bool:
    """Returns True if current time is between sunset (18:30) and sunrise (06:30) IST."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_hour = (now_utc.hour + 5 + ((now_utc.minute + 30) // 60)) % 24
    return ist_hour >= 18 or ist_hour < 7


def handler(event, context):
    print("[SCORE] Starting periodic zone scoring and streetlight audit...")
    nodes_tbl = dynamodb.Table(NODES_TABLE)
    scores_tbl = dynamodb.Table(ZONE_SCORES_TABLE)
    alerts_tbl = dynamodb.Table(ALERTS_TABLE)

    # 1. Fetch all nodes
    all_nodes = nodes_tbl.scan().get("Items", [])
    if not all_nodes:
        print("[!] No nodes found in database.")
        return {"status": "no_nodes"}

    # Group nodes by zone
    zones_map: Dict[str, List[Dict[str, Any]]] = {}
    for node in all_nodes:
        z = node.get("zone", "Zone-A")
        zones_map.setdefault(z, []).append(node)

    is_night = is_night_in_mumbai()
    results = {}

    for zone, nodes in zones_map.items():
        print(f"\n[*] Evaluating {zone} ({len(nodes)} nodes) | Night: {is_night}")

        drain_nodes = [n for n in nodes if n.get("type") == "drain"]
        light_nodes = [n for n in nodes if n.get("type") == "light"]

        # --- Component 1 & 4 & 5: Water Level, Mosquito Risk, Rain ---
        water_ratios = []
        standing_water_minutes_total = 0.0
        rain_sum = 0.0
        blockage_active_count = 0

        for dn in drain_nodes:
            nid = dn["node_id"]
            recent = query_last_readings(nid, minutes=15, limit=10)
            if not recent:
                continue

            latest = recent[0]
            water_cm = float(latest.get("water_cm", dn.get("baseline_cm", 10.0)))
            baseline_cm = float(dn.get("baseline_cm", 10.0))
            critical_cm = float(dn.get("critical_cm", 50.0))
            is_rain = bool(latest.get("is_raining", False))
            rain_val = float(latest.get("rain_intensity_mmhr", 0.0))

            # Water saturation ratio (0.0 to 1.0)
            ratio = max(0.0, min(1.0, (water_cm - baseline_cm) / max(1.0, (critical_cm - baseline_cm))))
            water_ratios.append(ratio)

            if is_rain or rain_val > 0:
                rain_sum += min(1.0, rain_val / 50.0)

            # Mosquito Breeding factor: time water has been above baseline
            # Check how many readings in recent 15 min are > baseline + 2cm
            stagnant_readings = [r for r in recent if float(r.get("water_cm", 0)) > baseline_cm + 2.0]
            if len(stagnant_readings) >= 3:
                standing_water_minutes_total += (len(stagnant_readings) * 1.5)

            # Check blockage hits
            if int(dn.get("consecutive_blockage_hits", 0)) >= 3:
                blockage_active_count += 1

        norm_water = (sum(water_ratios) / max(1, len(water_ratios))) if water_ratios else 0.0
        norm_rain = min(1.0, (rain_sum / max(1, len(drain_nodes)))) if drain_nodes else 0.0
        norm_mosquito = min(1.0, standing_water_minutes_total / 30.0)  # maxed at 30 min stagnation
        norm_blockage = min(1.0, blockage_active_count / max(1, len(drain_nodes)))

        # --- Component 3: Streetlight Outages (Darkness) ---
        dark_outages = 0
        for ln in light_nodes:
            nid = ln["node_id"]
            recent = query_last_readings(nid, minutes=10, limit=5)
            if not recent:
                continue
            latest = recent[0]
            lamp_on = bool(latest.get("lamp_on", False))
            lux = float(latest.get("lux", 50.0))
            lux_thresh = float(ln.get("lux_threshold", 20.0))

            # Outage rule: during night, lamp is off or lux is below threshold
            if is_night and (not lamp_on or lux < lux_thresh):
                dark_outages += 1
                # Fire streetlight outage alert if consecutive failures
                if len(recent) >= 2 and all(not bool(r.get("lamp_on", False)) or float(r.get("lux", 0)) < lux_thresh for r in recent[:2]):
                    create_alert(
                        node_id=nid,
                        alert_type="LIGHT_OUTAGE",
                        severity="MEDIUM",
                        message=f"Streetlight outage detected on {nid} ({ln.get('lane', '')}). Measured lux: {lux:.1f} lx at night.",
                        metadata={"lux": lux, "lane": ln.get("lane", "")}
                    )

        norm_dark = (dark_outages / max(1, len(light_nodes))) if (is_night and light_nodes) else 0.0

        # --- Final Composite Zone Hazard Formula ---
        # Score = 35·Water + 25·Blockage + 20·Dark + 10·Mosquito + 10·Rain
        weights = DEFAULT_WEIGHTS
        composite_score = (
            (weights["water"] * norm_water) +
            (weights["blockage"] * norm_blockage) +
            (weights["dark"] * norm_dark) +
            (weights["mosquito"] * norm_mosquito) +
            (weights["rain"] * norm_rain)
        )
        composite_score = round(max(0.0, min(100.0, composite_score)), 1)

        # Determine Band
        if composite_score < 30.0:
            band = "GREEN"
        elif composite_score <= 60.0:
            band = "AMBER"
        else:
            band = "RED"

        zone_record = {
            "zone": zone,
            "score": Decimal(str(composite_score)),
            "band": band,
            "is_night": is_night,
            "components": {
                "water_pct": Decimal(str(round(norm_water * 100, 1))),
                "blockage_pct": Decimal(str(round(norm_blockage * 100, 1))),
                "dark_pct": Decimal(str(round(norm_dark * 100, 1))),
                "mosquito_pct": Decimal(str(round(norm_mosquito * 100, 1))),
                "rain_pct": Decimal(str(round(norm_rain * 100, 1)))
            },
            "active_blockages": blockage_active_count,
            "streetlight_outages": dark_outages,
            "updated_at": int(time.time())
        }

        try:
            scores_tbl.put_item(Item=zone_record)
            print(f"[+] Zone {zone} -> Score: {composite_score} ({band}) | Water: {norm_water*100:.0f}%, Block: {norm_blockage*100:.0f}%, Dark: {norm_dark*100:.0f}%")
        except Exception as e:
            print(f"Error saving score for {zone}: {e}")

        results[zone] = {"score": composite_score, "band": band}

    return {"status": "success", "zones": results, "is_night": is_night}
