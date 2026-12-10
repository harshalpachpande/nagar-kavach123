"""
Lambda: blockage (Hook 1 - Rate of Rise Blockage Detection)
Trigger: AWS IoT Topic Rule on 'nagarkavach/+/+/telemetry'

Logic:
1. Receives incoming drain telemetry event
2. Queries the last 5 minutes of readings for this drain node
3. Computes slope (rate-of-rise in cm/min):
   slope = (water_cm_latest - water_cm_oldest) / delta_minutes
4. If slope > THRESHOLD and not raining:
   Increments consecutive blockage hits counter on the Node item (hysteresis)
   If hits >= 3:
     Fires BLOCKAGE alert, automatically opens a maintenance Ticket, and publishes to SNS.
5. Else:
   Resets consecutive hits counter to 0.
"""

import os
import time
import uuid
from decimal import Decimal
try:
    import boto3
except ImportError:
    boto3 = None
from common import (
    query_last_readings,
    get_node,
    update_node_hits,
    create_alert,
    dynamodb,
    TICKETS_TABLE
)

DEFAULT_SLOPE_THRESH = 0.8  # cm/min
HYSTERESIS_LIMIT = 3


def handler(event, context):
    node_id = event.get("node_id")
    node_type = event.get("type", "drain")
    water_cm = float(event.get("water_cm", 0.0))
    is_raining = bool(event.get("is_raining", False))

    if node_type != "drain" or not node_id:
        return {"status": "skipped", "reason": "not a drain event"}

    # 1. Fetch node metadata for baseline and custom threshold
    node = get_node(node_id) or {}
    slope_thresh = float(node.get("slope_threshold_cm_min", DEFAULT_SLOPE_THRESH))
    current_hits = int(node.get("consecutive_blockage_hits", 0))

    # 2. Query last 5 minutes of readings (newest first)
    rows = query_last_readings(node_id, minutes=5, limit=10)

    # Need at least 2 readings to calculate a rate of rise
    if len(rows) < 2:
        return {"status": "insufficient_data", "readings_count": len(rows)}

    latest = rows[0]
    oldest = rows[-1]

    latest_level = float(latest.get("water_cm", water_cm))
    oldest_level = float(oldest.get("water_cm", latest_level))

    delta_sec = float(latest.get("ts", time.time())) - float(oldest.get("ts", time.time()))
    delta_min = max(delta_sec / 60.0, 0.01)

    slope = (latest_level - oldest_level) / delta_min

    print(f"[{node_id}] Water: {latest_level}cm, Delta: {latest_level - oldest_level:.2f}cm over {delta_min:.2f}m -> Slope: {slope:.3f} cm/min (Thresh: {slope_thresh}) | Rain: {is_raining}")

    # 3. Check rate-of-rise without rain
    if slope > slope_thresh and not is_raining:
        new_hits = current_hits + 1
        update_node_hits(node_id, new_hits)
        print(f"[{node_id}] Consecutive blockage hits: {new_hits}/{HYSTERESIS_LIMIT}")

        if new_hits >= HYSTERESIS_LIMIT:
            alert_msg = f"Rapid rate of rise detected on {node_id} ({slope:.2f} cm/min, currently {latest_level:.1f} cm). Potential solid blockage before overflow height."
            alert_id = create_alert(
                node_id=node_id,
                alert_type="DRAIN_BLOCKAGE",
                severity="CRITICAL",
                message=alert_msg,
                metadata={
                    "slope_cm_min": round(slope, 3),
                    "water_cm": round(latest_level, 2),
                    "consecutive_hits": new_hits,
                    "lane": node.get("lane", "")
                }
            )

            # Auto-create Maintenance Ticket if one does not already exist
            auto_create_ticket(node_id, alert_id, alert_msg, latest_level)

            return {
                "status": "alert_fired",
                "node_id": node_id,
                "slope": slope,
                "hits": new_hits,
                "alert_id": alert_id
            }
        return {"status": "hit_incremented", "node_id": node_id, "hits": new_hits}
    else:
        # Reset hits if rate of rise normalizes or rain explains the increase
        if current_hits > 0:
            print(f"[{node_id}] Resetting blockage hits from {current_hits} to 0.")
            update_node_hits(node_id, 0)
        return {"status": "normal", "node_id": node_id, "slope": slope}


def auto_create_ticket(node_id: str, alert_id: str, summary: str, water_cm: float):
    """Creates a civic maintenance ticket in DynamoDB for rapid response."""
    tickets_table = dynamodb.Table(TICKETS_TABLE)
    ticket_id = str(uuid.uuid4())
    display_id = f"TKT-{ticket_id[:8].upper()}"
    now_ts = int(time.time())
    try:
        tickets_table.put_item(
            Item={
                "ticket_id": ticket_id,
                "display_id": display_id,
                "node_id": node_id,
                "alert_id": alert_id,
                "type": "DRAIN_UNCLOGGING",
                "summary": summary,
                "status": "OPEN",  # OPEN -> PENDING_VERIFICATION -> VERIFIED_FIXED / REOPENED
                "priority": "HIGH",
                "created_at": now_ts,
                "first_response_at": None,
                "resolved_at": None,
                "water_cm_at_creation": Decimal(str(round(water_cm, 2))),
                "updated_at": now_ts
            }
        )
        print(f"[TICKET] Auto-created {display_id} ({ticket_id}) for {node_id}")
    except Exception as e:
        print(f"Error creating ticket: {e}")
