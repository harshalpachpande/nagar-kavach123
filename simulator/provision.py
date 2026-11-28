#!/usr/bin/env python3
"""
NagarKavach IoT Node Provisioning Script (Phase 1)
Region: ap-south-1 (Mumbai)

Provisions ~25 smart urban monitoring nodes (Drains and Streetlights) in AWS IoT Core:
1. Creates IoT Things in AWS IoT Core
2. Generates X.509 Device Certificates and Private Keys
3. Attaches fine-grained per-device IoT Policies
4. Downloads Amazon Root CA 1
5. Populates the DynamoDB 'nagarkavach-nodes' table
"""

import os
import sys
import json
import argparse
import urllib.request
from typing import Dict, Any, List

try:
    import boto3
    from botocore.exceptions import ClientError, NoCredentialsError
    BOTO3_AVAILABLE = True
except ImportError:
    BOTO3_AVAILABLE = False

DEFAULT_REGION = "ap-south-1"
NODES_TABLE_NAME = "nagarkavach-nodes"
POLICY_PREFIX = "nagarkavach-node-policy-"
ROOT_CA_URL = "https://www.amazontrust.com/repository/AmazonRootCA1.pem"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "nodes_config.json")
CERTS_DIR = os.path.join(BASE_DIR, "certs")


def ensure_root_ca():
    """Downloads Amazon Root CA 1 certificate if not present."""
    os.makedirs(CERTS_DIR, exist_ok=True)
    ca_path = os.path.join(CERTS_DIR, "AmazonRootCA1.pem")
    if not os.path.exists(ca_path):
        print(f"[*] Downloading Amazon Root CA 1 to {ca_path}...")
        try:
            urllib.request.urlretrieve(ROOT_CA_URL, ca_path)
            print("[+] Amazon Root CA 1 downloaded successfully.")
        except Exception as e:
            print(f"[!] Warning: Could not download Root CA automatically: {e}")
            with open(ca_path, "w") as f:
                f.write("-----BEGIN CERTIFICATE-----\n# Place Amazon Root CA 1 here\n-----END CERTIFICATE-----\n")
    else:
        print(f"[+] Root CA exists at {ca_path}")
    return ca_path


def load_nodes_config() -> List[Dict[str, Any]]:
    if not os.path.exists(CONFIG_FILE):
        raise FileNotFoundError(f"Config file not found at {CONFIG_FILE}")
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def create_or_get_policy(iot_client, account_id: str, region: str, node_id: str) -> str:
    """Creates a least-privilege IoT policy for the specific node."""
    policy_name = f"nagarkavach-policy-{node_id}"
    policy_doc = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["iot:Connect"],
                "Resource": f"arn:aws:iot:{region}:{account_id}:client/${{iot:Connection.Thing.ThingName}}"
            },
            {
                "Effect": "Allow",
                "Action": ["iot:Publish"],
                "Resource": f"arn:aws:iot:{region}:{account_id}:topic/nagarkavach/*/${{iot:Connection.Thing.ThingName}}/telemetry"
            },
            {
                "Effect": "Allow",
                "Action": ["iot:Subscribe", "iot:Receive"],
                "Resource": f"arn:aws:iot:{region}:{account_id}:topic/nagarkavach/control"
            }
        ]
    }

    try:
        iot_client.create_policy(
            policyName=policy_name,
            policyDocument=json.dumps(policy_doc)
        )
        print(f"    [+] Created IoT Policy: {policy_name}")
    except ClientError as e:
        if e.response['Error']['Code'] == 'ResourceAlreadyExistsException':
            print(f"    [*] Policy {policy_name} already exists, reusing.")
        else:
            raise e
    return policy_name


def provision_aws_node(node: Dict[str, Any], iot_client, ddb_table, account_id: str, region: str):
    """Provisions a single node in AWS IoT Core and registers it in DynamoDB."""
    node_id = node["node_id"]
    print(f"\n[*] Provisioning {node_id} ({node['type'].upper()} in {node['zone']} - {node.get('lane', '')})...")

    # 1. Create IoT Thing
    try:
        iot_client.create_thing(
            thingName=node_id,
            thingTypeName=f"nagarkavach_{node['type']}",
            attributePayload={
                "attributes": {
                    "zone": node["zone"],
                    "node_type": node["type"]
                }
            }
        )
        print(f"    [+] IoT Thing created: {node_id}")
    except ClientError as e:
        if e.response['Error']['Code'] == 'ResourceAlreadyExistsException':
            print(f"    [*] IoT Thing {node_id} already exists.")
        else:
            raise e

    # 2. Create Certificate and Keys
    cert_response = iot_client.create_keys_and_certificate(setAsActive=True)
    cert_arn = cert_response["certificateArn"]
    cert_id = cert_response["certificateId"]
    cert_pem = cert_response["certificatePem"]
    priv_key = cert_response["keyPair"]["PrivateKey"]
    pub_key = cert_response["keyPair"]["PublicKey"]

    # Save certs locally
    cert_file = os.path.join(CERTS_DIR, f"{node_id}.certificate.pem.crt")
    key_file = os.path.join(CERTS_DIR, f"{node_id}.private.pem.key")
    with open(cert_file, "w", encoding="utf-8") as f:
        f.write(cert_pem)
    with open(key_file, "w", encoding="utf-8") as f:
        f.write(priv_key)
    print(f"    [+] Saved certificate: {cert_file}")
    print(f"    [+] Saved private key: {key_file}")

    # 3. Attach Principal to Thing
    iot_client.attach_thing_principal(
        thingName=node_id,
        principal=cert_arn
    )
    print(f"    [+] Attached certificate {cert_id[:8]}... to {node_id}")

    # 4. Create and Attach Policy
    policy_name = create_or_get_policy(iot_client, account_id, region, node_id)
    iot_client.attach_policy(
        policyName=policy_name,
        target=cert_arn
    )
    print(f"    [+] Attached policy {policy_name} to certificate")

    # 5. Write to DynamoDB Nodes table
    db_item = {
        "node_id": node_id,
        "type": node["type"],
        "zone": node["zone"],
        "lane": node.get("lane", ""),
        "lat": str(node["lat"]),
        "lon": str(node["lon"]),
        "status": "ONLINE",
        "consecutive_blockage_hits": 0,
        "cert_id": cert_id
    }
    if node["type"] == "drain":
        db_item.update({
            "baseline_cm": str(node["baseline_cm"]),
            "max_depth_cm": str(node["max_depth_cm"]),
            "warning_cm": str(node["warning_cm"]),
            "critical_cm": str(node["critical_cm"]),
            "slope_threshold_cm_min": str(node["slope_threshold_cm_min"])
        })
    elif node["type"] == "light":
        db_item.update({
            "wattage": str(node["wattage"]),
            "lux_threshold": str(node["lux_threshold"])
        })

    ddb_table.put_item(Item=db_item)
    print(f"    [+] Registered {node_id} in DynamoDB '{NODES_TABLE_NAME}'")


def provision_mock_node(node: Dict[str, Any]):
    """Creates local mock certificate and key files for offline or sandbox mode."""
    node_id = node["node_id"]
    cert_file = os.path.join(CERTS_DIR, f"{node_id}.certificate.pem.crt")
    key_file = os.path.join(CERTS_DIR, f"{node_id}.private.pem.key")
    with open(cert_file, "w", encoding="utf-8") as f:
        f.write(f"-----BEGIN CERTIFICATE-----\n# MOCK CERTIFICATE FOR {node_id}\n-----END CERTIFICATE-----\n")
    with open(key_file, "w", encoding="utf-8") as f:
        f.write(f"-----BEGIN RSA PRIVATE KEY-----\n# MOCK PRIVATE KEY FOR {node_id}\n-----END RSA PRIVATE KEY-----\n")
    print(f"    [+] Generated mock certificate & key for {node_id}")


def main():
    parser = argparse.ArgumentParser(description="Provision NagarKavach IoT Nodes in AWS IoT Core and DynamoDB")
    parser.add_argument("--region", default=DEFAULT_REGION, help="AWS region (default: ap-south-1)")
    parser.add_argument("--mock", action="store_true", help="Generate local mock certificates for offline development/testing")
    args = parser.parse_args()

    ensure_root_ca()
    nodes = load_nodes_config()
    print(f"\n=======================================================")
    print(f"  NagarKavach IoT Node Provisioning (~{len(nodes)} Nodes)")
    print(f"  Region: {args.region} (Mumbai)")
    print(f"=======================================================\n")

    if args.mock or not BOTO3_AVAILABLE:
        print("[*] Running in MOCK / Local Sandbox Mode...")
        for node in nodes:
            provision_mock_node(node)
        print(f"\n[+] Successfully provisioned {len(nodes)} mock nodes locally.")
        print("[*] You can run the local simulation immediately using: python simulator/simulate.py --mock")
        return

    # Check AWS credentials
    try:
        session = boto3.Session(region_name=args.region)
        sts = session.client("sts")
        identity = sts.get_caller_identity()
        account_id = identity["Account"]
        print(f"[+] Authenticated as AWS Account: {account_id}")

        iot_client = session.client("iot")
        endpoint_res = iot_client.describe_endpoint(endpointType="iot:Data-ATS")
        iot_endpoint = endpoint_res["endpointAddress"]
        print(f"[+] AWS IoT Core ATS Endpoint: {iot_endpoint}")

        # Save endpoint for simulate.py
        endpoint_file = os.path.join(BASE_DIR, "iot_endpoint.json")
        with open(endpoint_file, "w", encoding="utf-8") as f:
            json.dump({"endpoint": iot_endpoint, "region": args.region, "account_id": account_id}, f, indent=2)

        dynamodb = session.resource("dynamodb")
        ddb_table = dynamodb.Table(NODES_TABLE_NAME)

        # Create Thing Types if they don't exist
        for t_type in ["nagarkavach_drain", "nagarkavach_light"]:
            try:
                iot_client.create_thing_type(thingTypeName=t_type)
            except ClientError:
                pass

        for node in nodes:
            provision_aws_node(node, iot_client, ddb_table, account_id, args.region)

        print(f"\n[+] Successfully provisioned {len(nodes)} nodes in AWS IoT Core & DynamoDB!")
        print(f"[+] Certs and keys saved securely to: {CERTS_DIR}")

    except (NoCredentialsError, ClientError) as e:
        print(f"\n[!] AWS credentials not configured or insufficient permissions: {e}")
        print("[*] Falling back to generating local mock credentials for simulator testing...")
        for node in nodes:
            provision_mock_node(node)
        print("\n[+] Mock credentials created. Run with --mock to test simulation offline.")


if __name__ == "__main__":
    main()
