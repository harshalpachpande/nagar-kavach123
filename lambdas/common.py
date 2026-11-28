"""
Shared utilities and DynamoDB helpers for NagarKavach Lambdas.
Region: ap-south-1 (Mumbai)
"""

import os
import json
import time
from decimal import Decimal
from typing import Any, Dict, List, Optional
try:
    import boto3
    from botocore.exceptions import ClientError
    BOTO3_AVAILABLE = True
except ImportError:
    boto3 = None
    ClientError = Exception
    BOTO3_AVAILABLE = False

REGION = os.environ.get("AWS_REGION", "ap-south-1")

READINGS_TABLE = os.environ.get("READINGS_TABLE", "nagarkavach-readings")
NODES_TABLE = os.environ.get("NODES_TABLE", "nagarkavach-nodes")
ALERTS_TABLE = os.environ.get("ALERTS_TABLE", "nagarkavach-alerts")
TICKETS_TABLE = os.environ.get("TICKETS_TABLE", "nagarkavach-tickets")
ZONE_SCORES_TABLE = os.environ.get("ZONE_SCORES_TABLE", "nagarkavach-zonescores")
SNS_TOPIC_ARN = os.environ.get("ALERTS_SNS_TOPIC_ARN", "")
EVIDENCE_BUCKET = os.environ.get("EVIDENCE_BUCKET", "")
STATE_MACHINE_ARN = os.environ.get("STATE_MACHINE_ARN", "")

# Shared Boto3 Clients
dynamodb = boto3.resource("dynamodb", region_name=REGION) if BOTO3_AVAILABLE else None
sns_client = boto3.client("sns", region_name=REGION) if BOTO3_AVAILABLE else None
s3_client = boto3.client("s3", region_name=REGION) if BOTO3_AVAILABLE else None
iot_data = boto3.client("iot-data", region_name=REGION) if (BOTO3_AVAILABLE and os.environ.get("IOT_ENDPOINT")) else None
sfn_client = boto3.client("stepfunctions", region_name=REGION) if BOTO3_AVAILABLE else None


class DecimalEncoder(json.JSONEncoder):
    """Helper class to convert DynamoDB Decimal objects to floats/ints in JSON."""
    def default(self, obj):
        if isinstance(obj, Decimal):
            if obj % 1 == 0:
                return int(obj)
            return float(obj)
        return super(DecimalEncoder, self).default(obj)


def json_response(status_code: int, body: Any) -> Dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type,Authorization",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "X-XSS-Protection": "1; mode=block",
            "Referrer-Policy": "strict-origin-when-cross-origin"
        },
        "body": json.dumps(body, cls=DecimalEncoder)
    }


def query_last_readings(node_id: str, minutes: int = 5, limit: int = 20) -> List[Dict[str, Any]]:
    """Queries the most recent readings for a node from DynamoDB, newest first."""
    table = dynamodb.Table(READINGS_TABLE)
    now_ts = int(time.time())
    start_ts = now_ts - (minutes * 60)
    try:
        response = table.query(
            KeyConditionExpression=boto3.dynamodb.conditions.Key("node_id").eq(node_id) &
                                   boto3.dynamodb.conditions.Key("ts").between(start_ts, now_ts),
            ScanIndexForward=False,  # newest first
            Limit=limit
        )
        return response.get("Items", [])
    except ClientError as e:
        print(f"Error querying readings for {node_id}: {e}")
        return []


def get_node(node_id: str) -> Optional[Dict[str, Any]]:
    table = dynamodb.Table(NODES_TABLE)
    try:
        res = table.get_item(Key={"node_id": node_id})
        return res.get("Item")
    except ClientError as e:
        print(f"Error getting node {node_id}: {e}")
        return None


def update_node_hits(node_id: str, hits: int):
    table = dynamodb.Table(NODES_TABLE)
    try:
        table.update_item(
            Key={"node_id": node_id},
            UpdateExpression="SET consecutive_blockage_hits = :val, updated_at = :ts",
            ExpressionAttributeValues={":val": hits, ":ts": int(time.time())}
        )
    except ClientError as e:
        print(f"Error updating hits for {node_id}: {e}")


def create_alert(node_id: str, alert_type: str, severity: str, message: str, metadata: Dict[str, Any] = None) -> str:
    table = dynamodb.Table(ALERTS_TABLE)
    alert_id = f"ALT-{int(time.time())}-{node_id}"
    item = {
        "alert_id": alert_id,
        "node_id": node_id,
        "type": alert_type,
        "severity": severity,
        "message": message,
        "metadata": metadata or {},
        "status": "ACTIVE",
        "created_at": int(time.time()),
        "expires_at": int(time.time()) + (7 * 86400)
    }
    try:
        table.put_item(Item=item)
        print(f"[ALERT] Created {alert_id} for {node_id}: {message}")

        # Send SNS notification if configured
        if SNS_TOPIC_ARN:
            try:
                sns_client.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=f"NagarKavach Alert [{severity}]: {alert_type} on {node_id}",
                    Message=f"Node: {node_id}\nSeverity: {severity}\nType: {alert_type}\nDetail: {message}\nTimestamp: {time.ctime()}"
                )
            except Exception as e:
                print(f"SNS publish error: {e}")
        return alert_id
    except ClientError as e:
        print(f"Error creating alert: {e}")
        return ""
