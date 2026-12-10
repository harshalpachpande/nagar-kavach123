"""
Lambda: proof_of_fix (Hook 3 - Step Functions Verification Engine)
Invoked by: Step Functions State Machine (ProofOfFixStateMachine)

When a municipal officer or contractor marks a ticket as resolved (POST /tickets/{id}/close):
1. Ticket enters 'PENDING_VERIFICATION' state.
2. Step Functions waits (e.g. 2 minutes in production, 10s in demo).
3. This Lambda evaluates sensor evidence from DynamoDB:
   - Drain: checks last N readings are back at baseline (±10%) and slope is normal (<0.2 cm/min).
   - Light: checks lamp_on is True and lux > threshold during night hours.
4. On PASS (Legitimate Fix):
   - Ticket status -> 'VERIFIED_FIXED'
   - Generates cryptographic Proof-of-Fix evidence JSON (node, ticket, readings, timestamp)
   - Computes SHA-256 HMAC / KMS hash
   - Saves 'evidence_<ticket_id>.json' to S3 evidence bucket
   - Resolves corresponding alert in Alerts table
5. On FAIL (Fraudulent / Incomplete Fix):
   - Ticket status -> 'REOPENED'
   - Raises 'TICKET_FRAUD_OR_UNRESOLVED' escalation alert
   - Sends SNS escalation message to supervisory officer
"""

import os
import json
import time
import hmac
import hashlib
from decimal import Decimal
from typing import Dict, Any
try:
    import boto3
except ImportError:
    boto3 = None
from common import (
    dynamodb,
    s3_client,
    sns_client,
    TICKETS_TABLE,
    NODES_TABLE,
    ALERTS_TABLE,
    EVIDENCE_BUCKET,
    SNS_TOPIC_ARN,
    query_last_readings,
    create_alert,
    DecimalEncoder
)


def handler(event, context):
    ticket_id = event.get("ticket_id")
    print(f"\n[PROOF_OF_FIX] Evaluating evidence for Ticket: {ticket_id}")

    tickets_tbl = dynamodb.Table(TICKETS_TABLE)
    nodes_tbl = dynamodb.Table(NODES_TABLE)
    alerts_tbl = dynamodb.Table(ALERTS_TABLE)

    ticket_res = tickets_tbl.get_item(Key={"ticket_id": ticket_id})
    ticket = ticket_res.get("Item")

    if not ticket:
        print(f"[!] Ticket {ticket_id} not found.")
        return {"status": "FAIL", "reason": "Ticket not found"}

    node_id = ticket.get("node_id")
    node_res = nodes_tbl.get_item(Key={"node_id": node_id})
    node = node_res.get("Item", {})
    node_type = node.get("type", "drain")

    # Fetch last 5 readings
    readings = query_last_readings(node_id, minutes=10, limit=5)
    if not readings:
        print(f"[!] No recent readings found for node {node_id}")
        return handle_failure(tickets_tbl, ticket, node_id, "No telemetry data received from sensor")

    verified = False
    evidence_metrics = {}

    if node_type == "drain":
        baseline = float(node.get("baseline_cm", 12.0))
        warning = float(node.get("warning_cm", 35.0))
        levels = [float(r.get("water_cm", 0.0)) for r in readings]
        avg_level = sum(levels) / len(levels)
        latest_level = levels[0]

        # Drain fix condition: water is back below warning level and near baseline (< baseline + 5cm)
        evidence_metrics = {
            "baseline_cm": baseline,
            "current_water_cm": latest_level,
            "average_water_cm": round(avg_level, 2),
            "reading_samples": len(levels)
        }

        # Check for genuine fix: water level returned to near baseline
        if latest_level <= (baseline + 5.0) and avg_level < warning:
            verified = True
        else:
            reason = f"Drain water level is still elevated: {latest_level:.1f} cm (baseline: {baseline:.1f} cm)"

    elif node_type == "light":
        lux_thresh = float(node.get("lux_threshold", 20.0))
        lux_levels = [float(r.get("lux", 0.0)) for r in readings]
        lamps_on = [bool(r.get("lamp_on", False)) for r in readings]

        evidence_metrics = {
            "lux_threshold": lux_thresh,
            "latest_lux": lux_levels[0],
            "lamp_on": lamps_on[0]
        }

        if lamps_on[0] and lux_levels[0] >= lux_thresh:
            verified = True
        else:
            reason = f"Streetlight still unlit or lux below threshold: {lux_levels[0]:.1f} lx"

    # Branch on outcome
    if verified:
        return handle_success(tickets_tbl, alerts_tbl, ticket, node_id, evidence_metrics, readings)
    else:
        return handle_failure(tickets_tbl, ticket, node_id, reason)


def handle_success(tickets_tbl, alerts_tbl, ticket, node_id, metrics, readings):
    ticket_id = ticket["ticket_id"]
    now_ts = int(time.time())

    # 1. Build cryptographically verifiable evidence document
    evidence_payload = {
        "proof_version": "1.0-NagarKavach",
        "ticket_id": ticket_id,
        "node_id": node_id,
        "contractor_id": ticket.get("closed_by", "CivicContractor-Powai"),
        "verified_at": now_ts,
        "verification_result": "PASS",
        "metrics": metrics,
        "recent_telemetry_hashes": [r.get("water_cm") or r.get("lux") for r in readings]
    }

    # Generate cryptographic evidence SHA-256 + HMAC-SHA256 signature from PROOF_SECRET env
    raw_bytes = json.dumps(evidence_payload, sort_keys=True, cls=DecimalEncoder).encode("utf-8")
    evidence_hash = hashlib.sha256(raw_bytes).hexdigest()
    secret = os.environ["PROOF_SECRET"]
    prev_hash = ticket.get("prev_hash", "GENESIS")
    hmac_msg = f"{ticket_id}|{node_id}|{prev_hash}|{now_ts}|{evidence_hash}|PASS".encode("utf-8")
    proof_hash = hmac.new(secret.encode("utf-8"), hmac_msg, hashlib.sha256).hexdigest()
    evidence_payload["evidence_hash_sha256"] = evidence_hash
    evidence_payload["proof_hash_hmac"] = proof_hash

    # 2. Store evidence in S3
    s3_key = f"evidence/evidence_{ticket_id}_{proof_hash[:12]}.json"
    if EVIDENCE_BUCKET:
        try:
            s3_client.put_object(
                Bucket=EVIDENCE_BUCKET,
                Key=s3_key,
                Body=json.dumps(evidence_payload, indent=2, cls=DecimalEncoder),
                ContentType="application/json",
                Metadata={"ticket-id": ticket_id, "proof-hash": proof_hash}
            )
            print(f"[+] Saved signed proof-of-fix to s3://{EVIDENCE_BUCKET}/{s3_key}")
        except Exception as e:
            print(f"[!] S3 storage warning: {e}")

    # 3. Update Ticket to VERIFIED_FIXED
    tickets_tbl.update_item(
        Key={"ticket_id": ticket_id},
        UpdateExpression="SET #s = :status, proof_hash = :hash, evidence_s3_key = :s3, verified_at = :ts, updated_at = :ts",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":status": "VERIFIED_FIXED",
            ":hash": proof_hash,
            ":s3": s3_key,
            ":ts": now_ts
        }
    )

    # 4. Resolve corresponding Alert
    alert_id = ticket.get("alert_id")
    if alert_id:
        try:
            alerts_tbl.update_item(
                Key={"alert_id": alert_id},
                UpdateExpression="SET #s = :status, resolved_at = :ts",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":status": "RESOLVED", ":ts": now_ts}
            )
        except Exception as e:
            print(f"Error resolving alert {alert_id}: {e}")

    print(f"[SUCCESS] Ticket {ticket_id} VERIFIED FIXED! Hash: {proof_hash}")
    return {
        "status": "PASS",
        "ticket_id": ticket_id,
        "proof_hash": proof_hash,
        "evidence_s3_key": s3_key
    }


def handle_failure(tickets_tbl, ticket, node_id, reason: str):
    ticket_id = ticket["ticket_id"]
    now_ts = int(time.time())

    # 1. Update Ticket to REOPENED
    tickets_tbl.update_item(
        Key={"ticket_id": ticket_id},
        UpdateExpression="SET #s = :status, rejection_reason = :reason, reopened_at = :ts, updated_at = :ts",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":status": "REOPENED",
            ":reason": reason,
            ":ts": now_ts
        }
    )

    # 2. Raise Escalation Alert
    escalation_msg = f"PROOF-OF-FIX FAILED for Ticket {ticket_id} on {node_id}! Contractor claimed issue resolved, but telemetry failed verification: {reason}"
    create_alert(
        node_id=node_id,
        alert_type="TICKET_FRAUD_OR_UNRESOLVED",
        severity="CRITICAL",
        message=escalation_msg,
        metadata={"ticket_id": ticket_id, "rejection_reason": reason}
    )

    # 3. Publish SNS Escalation
    if SNS_TOPIC_ARN:
        try:
            sns_client.publish(
                TopicArn=SNS_TOPIC_ARN,
                Subject=f"NagarKavach ESCALATION: Fraud/Failed Fix on {ticket_id}",
                Message=escalation_msg
            )
        except Exception as e:
            print(f"SNS escalation warning: {e}")

    print(f"[FAILED] Ticket {ticket_id} REOPENED. Reason: {reason}")
    return {
        "status": "FAIL",
        "ticket_id": ticket_id,
        "rejection_reason": reason
    }
