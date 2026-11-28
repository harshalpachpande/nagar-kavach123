#!/usr/bin/env python3
"""
NagarKavach Multi-Node IoT Simulator (Phase 2 & 7)
Region: ap-south-1 (Mumbai)

Simulates telemetry for ~25 nodes (Drains and Streetlights):
- Uses AWS IoT Device SDK v2 (awsiotsdk) with mTLS per node
- Publishes to 'nagarkavach/{zone}/{node_id}/telemetry'
- Subscribes to 'nagarkavach/control' for live scenario injection
- Supports:
    * Drain model: baseline + noise, rainfall surge & decay, blockage rate-of-rise (~1.2 cm/min)
    * Light model: day/night solar cycle, lamp_on, lux sensor, outage faults
    * Proof-of-Fix scenarios: 'fix_real' vs 'fix_fake'
    * Local/Mock fallback for offline demonstration and testing
"""

import os
import sys
import time
import json
import random
import datetime
import threading
import argparse
from typing import Dict, Any, List

# Try importing AWS IoT SDK
try:
    from awscrt import io, mqtt, auth, http
    from awsiot import mqtt_connection_builder
    AWSIOT_AVAILABLE = True
except ImportError:
    AWSIOT_AVAILABLE = False

try:
    import boto3
    BOTO3_AVAILABLE = True
except ImportError:
    BOTO3_AVAILABLE = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "nodes_config.json")
CERTS_DIR = os.path.join(BASE_DIR, "certs")
ENDPOINT_FILE = os.path.join(BASE_DIR, "iot_endpoint.json")
ROOT_CA_PATH = os.path.join(CERTS_DIR, "AmazonRootCA1.pem")
CONTROL_TOPIC = "nagarkavach/control"


class DrainNode:
    def __init__(self, cfg: Dict[str, Any]):
        self.node_id = cfg["node_id"]
        self.zone = cfg["zone"]
        self.lane = cfg.get("lane", "")
        self.lat = cfg["lat"]
        self.lon = cfg["lon"]
        self.baseline_cm = float(cfg.get("baseline_cm", 12.0))
        self.max_depth_cm = float(cfg.get("max_depth_cm", 75.0))
        self.warning_cm = float(cfg.get("warning_cm", 35.0))
        self.critical_cm = float(cfg.get("critical_cm", 55.0))
        self.slope_threshold = float(cfg.get("slope_threshold_cm_min", 0.8))

        # Dynamic State
        self.water_cm = self.baseline_cm
        self.scenario = "normal"  # normal, blocked, rain, fix_real, fix_fake
        self.rain_surge_cm = 0.0
        self.is_raining = False
        self.rain_intensity_mmhr = 0.0
        self.blocked_start_time = None
        self.last_ts = time.time()
        self.consecutive_hits = 0

    def apply_scenario(self, scenario: str):
        print(f"[EVENT] Drain {self.node_id} scenario set to: '{scenario}'")
        self.scenario = scenario
        if scenario == "blocked":
            self.blocked_start_time = time.time()
            self.is_raining = False
            self.rain_intensity_mmhr = 0.0
        elif scenario == "rain":
            self.is_raining = True
            self.rain_intensity_mmhr = random.uniform(35.0, 75.0)  # Heavy monsoon rain
            self.rain_surge_cm = random.uniform(15.0, 25.0)
        elif scenario == "normal" or scenario == "fix_real":
            self.blocked_start_time = None
            self.is_raining = False
            self.rain_intensity_mmhr = 0.0
            self.rain_surge_cm = 0.0
            self.water_cm = self.baseline_cm
            self.scenario = "normal"
        elif scenario == "fix_fake":
            # Contractor claims resolved, but blockage remains active!
            if self.water_cm < self.warning_cm:
                self.water_cm = self.warning_cm + 5.0

    def step(self, delta_sec: float) -> Dict[str, Any]:
        delta_min = delta_sec / 60.0
        noise = random.uniform(-0.3, 0.3)

        if self.scenario == "blocked" or self.scenario == "fix_fake":
            # Rate of rise: climbs ~1.0 to 1.5 cm/min
            rise_rate = random.uniform(1.1, 1.4)
            self.water_cm = min(self.max_depth_cm, self.water_cm + rise_rate * delta_min)
            flow_rate = max(0.5, 12.0 - (self.water_cm / 5.0))
        elif self.scenario == "rain":
            # Rain surge decays over time
            if self.rain_surge_cm > 0:
                self.rain_surge_cm = max(0.0, self.rain_surge_cm - (0.4 * delta_min))
            self.water_cm = self.baseline_cm + self.rain_surge_cm + noise
            flow_rate = 18.0 + random.uniform(-1.0, 2.0)
        else:
            # Normal state: baseline + gentle noise
            self.water_cm = max(2.0, self.baseline_cm + noise)
            flow_rate = random.uniform(7.0, 9.5)

        # Determine status
        status = "NORMAL"
        if self.water_cm >= self.critical_cm:
            status = "CRITICAL_OVERFLOW"
        elif self.water_cm >= self.warning_cm:
            status = "WARNING"
        elif self.scenario == "blocked":
            status = "BLOCKAGE_RISING"

        payload = {
            "node_id": self.node_id,
            "type": "drain",
            "zone": self.zone,
            "lane": self.lane,
            "lat": self.lat,
            "lon": self.lon,
            "water_cm": round(self.water_cm, 2),
            "baseline_cm": round(self.baseline_cm, 2),
            "flow_rate_lps": round(flow_rate, 2),
            "is_raining": self.is_raining,
            "rain_intensity_mmhr": round(self.rain_intensity_mmhr, 1),
            "surface_temp_c": round(28.0 + random.uniform(-0.5, 1.5), 1),
            "battery_pct": round(98.5 - (time.time() % 3600) * 0.001, 1),
            "status": status,
            "scenario": self.scenario,
            "ts": int(time.time())
        }
        return payload


class LightNode:
    def __init__(self, cfg: Dict[str, Any]):
        self.node_id = cfg["node_id"]
        self.zone = cfg["zone"]
        self.lane = cfg.get("lane", "")
        self.lat = cfg["lat"]
        self.lon = cfg["lon"]
        self.wattage = float(cfg.get("wattage", 90.0))
        self.lux_threshold = float(cfg.get("lux_threshold", 20.0))

        # Dynamic State
        self.scenario = "normal"  # normal, light_fault, fix_real, fix_fake
        self.is_faulty = False
        self.force_night = False

    def is_currently_night(self) -> bool:
        if self.force_night:
            return True
        # Check current Indian Standard Time (UTC + 5:30)
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ist_hour = (now_utc.hour + 5 + ((now_utc.minute + 30) // 60)) % 24
        # Night between 18:30 (6:30 PM) and 06:30 (6:30 AM)
        return ist_hour >= 18 or ist_hour < 7

    def apply_scenario(self, scenario: str):
        print(f"[EVENT] Streetlight {self.node_id} scenario set to: '{scenario}'")
        self.scenario = scenario
        if scenario in ["light_fault", "fault"]:
            self.is_faulty = True
            self.force_night = True  # Ensure night so fault is evaluated
        elif scenario == "normal" or scenario == "fix_real":
            self.is_faulty = False
            self.scenario = "normal"
        elif scenario == "fix_fake":
            self.is_faulty = True
        elif scenario == "toggle_night":
            self.force_night = not self.force_night

    def step(self, delta_sec: float) -> Dict[str, Any]:
        is_night = self.is_currently_night()

        if self.is_faulty:
            lamp_on = False
            lux = random.uniform(1.0, 5.0)  # pitch dark
            power = 0.0
            status = "OUTAGE"
        elif is_night:
            lamp_on = True
            lux = random.uniform(48.0, 75.0)  # normal night street illumination
            power = self.wattage + random.uniform(-1.5, 1.5)
            status = "LAMP_ON"
        else:
            lamp_on = False
            lux = random.uniform(900.0, 3500.0)  # daylight
            power = 0.2
            status = "DAYLIGHT_OFF"

        payload = {
            "node_id": self.node_id,
            "type": "light",
            "zone": self.zone,
            "lane": self.lane,
            "lat": self.lat,
            "lon": self.lon,
            "lamp_on": lamp_on,
            "lux": round(lux, 1),
            "power_watts": round(power, 1),
            "is_night": is_night,
            "is_faulty": self.is_faulty,
            "status": status,
            "scenario": self.scenario,
            "ts": int(time.time())
        }
        return payload


class NagarKavachSimulator:
    def __init__(self, mode: str = "auto", interval: float = 10.0):
        self.mode = mode
        self.interval = interval
        self.running = False
        self.nodes_map: Dict[str, Any] = {}
        self.mqtt_connection = None
        self.iot_endpoint = None

        self._load_nodes()

    def _load_nodes(self):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfgs = json.load(f)
        for cfg in cfgs:
            nid = cfg["node_id"]
            if cfg["type"] == "drain":
                self.nodes_map[nid] = DrainNode(cfg)
            elif cfg["type"] == "light":
                self.nodes_map[nid] = LightNode(cfg)
        print(f"[+] Loaded {len(self.nodes_map)} nodes ({sum(1 for n in self.nodes_map.values() if isinstance(n, DrainNode))} drains, {sum(1 for n in self.nodes_map.values() if isinstance(n, LightNode))} lights)")

    def connect_aws_iot(self) -> bool:
        """Connects to AWS IoT Core using MQTT mTLS via awsiotsdk."""
        if not AWSIOT_AVAILABLE:
            print("[!] awsiotsdk not installed. Using local simulation engine.")
            return False

        if not os.path.exists(ENDPOINT_FILE):
            print(f"[!] Endpoint file {ENDPOINT_FILE} not found. Run provision.py first or specify --endpoint.")
            return False

        with open(ENDPOINT_FILE, "r") as f:
            data = json.load(f)
            self.iot_endpoint = data.get("endpoint")

        ca_file = ROOT_CA_PATH
        cert_file = os.path.join(CERTS_DIR, "DR-001.certificate.pem.crt")
        key_file = os.path.join(CERTS_DIR, "DR-001.private.pem.key")

        if not os.path.exists(cert_file) or not os.path.exists(key_file):
            print("[!] Node certificates not found in certs/. Using local simulation engine.")
            return False

        try:
            print(f"[*] Connecting to AWS IoT Core endpoint: {self.iot_endpoint}...")
            client_id = f"nagarkavach-simulator-{int(time.time())}"
            self.mqtt_connection = mqtt_connection_builder.mtls_from_path(
                endpoint=self.iot_endpoint,
                port=8883,
                cert_filepath=cert_file,
                pri_key_filepath=key_file,
                ca_filepath=ca_file,
                client_id=client_id,
                clean_session=False,
                keep_alive_secs=30
            )

            connect_future = self.mqtt_connection.connect()
            connect_future.result(timeout=10)
            print("[+] Successfully connected to AWS IoT Core via MQTT mTLS!")

            # Subscribe to Control Topic
            def on_control_message(topic, payload, dup, qos, retain, **kwargs):
                try:
                    msg = json.loads(payload.decode("utf-8"))
                    self.handle_control_command(msg)
                except Exception as e:
                    print(f"[!] Error processing control message: {e}")

            subscribe_future, _ = self.mqtt_connection.subscribe(
                topic=CONTROL_TOPIC,
                qos=mqtt.QoS.AT_LEAST_ONCE,
                callback=on_control_message
            )
            subscribe_future.result(timeout=10)
            print(f"[+] Subscribed to control topic: {CONTROL_TOPIC}")
            return True
        except Exception as e:
            print(f"[!] Failed to connect to AWS IoT Core ({e}). Falling back to local mode.")
            self.mqtt_connection = None
            return False

    def handle_control_command(self, cmd: Dict[str, Any]):
        """Processes dynamic scenario triggers received on nagarkavach/control."""
        target_node = cmd.get("node")
        target_zone = cmd.get("zone")
        scenario = cmd.get("scenario", "normal")

        print(f"\n[CONTROL] Command received: node={target_node}, zone={target_zone}, scenario='{scenario}'")

        if target_node:
            if target_node == "ALL":
                for node in self.nodes_map.values():
                    node.apply_scenario(scenario)
            elif target_node in self.nodes_map:
                self.nodes_map[target_node].apply_scenario(scenario)
            else:
                print(f"[!] Unknown node: {target_node}")
        elif target_zone:
            for node in self.nodes_map.values():
                if node.zone == target_zone:
                    node.apply_scenario(scenario)

    def publish_telemetry(self, node_id: str, payload: Dict[str, Any]):
        topic = f"nagarkavach/{payload['zone']}/{node_id}/telemetry"
        payload_str = json.dumps(payload)

        # 1. Publish to AWS IoT Core if connected
        if self.mqtt_connection:
            try:
                self.mqtt_connection.publish(
                    topic=topic,
                    payload=payload_str,
                    qos=mqtt.QoS.AT_LEAST_ONCE
                )
            except Exception as e:
                print(f"[!] MQTT publish failed for {node_id}: {e}")

        # 2. Also save to local snapshot/cache for local server & dashboard
        self._cache_reading_locally(node_id, payload)

    def _cache_reading_locally(self, node_id: str, payload: Dict[str, Any]):
        """Caches readings to local state file so dashboard and local API can immediately read it."""
        state_dir = os.path.join(BASE_DIR, "state")
        os.makedirs(state_dir, exist_ok=True)
        latest_file = os.path.join(state_dir, "latest_readings.json")
        try:
            current = {}
            if os.path.exists(latest_file):
                try:
                    with open(latest_file, "r") as f:
                        current = json.load(f)
                except Exception:
                    current = {}
            current[node_id] = payload
            with open(latest_file, "w") as f:
                json.dump(current, f, indent=2)
        except Exception:
            pass

    def run(self):
        self.running = True
        print(f"\n[*] Starting NagarKavach Simulation Loop (Interval: {self.interval}s)...")
        print(f"[*] To trigger live scenarios, publish to '{CONTROL_TOPIC}' or use dashboard controls.")
        print("    Example: {\"node\": \"DR-014\", \"scenario\": \"blocked\"}")
        print("    Example: {\"node\": \"LT-005\", \"scenario\": \"light_fault\"}")
        print("    Example: {\"zone\": \"Zone-B\", \"scenario\": \"rain\"}")
        print("    Example: {\"node\": \"DR-014\", \"scenario\": \"fix_real\"}\n")

        last_tick = time.time()
        step_count = 0

        try:
            while self.running:
                now = time.time()
                delta_sec = now - last_tick
                last_tick = now
                step_count += 1

                for node_id, node in self.nodes_map.items():
                    payload = node.step(delta_sec)
                    self.publish_telemetry(node_id, payload)

                # Output status line periodically
                sample_drain = self.nodes_map.get("DR-014")
                sample_light = self.nodes_map.get("LT-005")
                print(f"[STEP {step_count:04d}] Nodes: {len(self.nodes_map)} | DR-014 ({sample_drain.scenario}): {sample_drain.water_cm:.1f}cm | LT-005 ({sample_light.scenario}): {sample_light.step(0)['status']}")

                time.sleep(self.interval)
        except KeyboardInterrupt:
            print("\n[*] Stopping NagarKavach Simulator...")
            self.running = False
            if self.mqtt_connection:
                self.mqtt_connection.disconnect().result(timeout=5)
            print("[+] Simulator stopped cleanly.")


def main():
    parser = argparse.ArgumentParser(description="NagarKavach Multi-Node Telemetry Simulator")
    parser.add_argument("--interval", type=float, default=5.0, help="Publish interval in seconds (default: 5s)")
    parser.add_argument("--mock", action="store_true", help="Force mock local mode (skip AWS IoT connection)")
    args = parser.parse_args()

    simulator = NagarKavachSimulator(interval=args.interval)
    if not args.mock:
        connected = simulator.connect_aws_iot()
        if not connected:
            print("[*] Proceeding in standalone local simulation mode.")
    else:
        print("[*] Running in mock local mode.")

    simulator.run()


if __name__ == "__main__":
    main()
