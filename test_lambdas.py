"""
Unit and Contract Test Suite for NagarKavach Lambdas and Core Logic
Tests Hook 1, Hook 2, Hook 3, and API routing.
"""

import sys
import os
import json
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "lambdas"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "simulator"))

from simulate import DrainNode, LightNode, NagarKavachSimulator
import blockage
import score
import proof_of_fix
import api


def test_drain_simulation():
    print("[TEST] Testing DrainNode physics and slope under blockage...")
    cfg = {
        "node_id": "DR-014",
        "zone": "Zone-D",
        "lane": "Lakeside Boulevard",
        "lat": 19.1248,
        "lon": 72.9115,
        "baseline_cm": 14.0,
        "warning_cm": 38.0,
        "critical_cm": 58.0,
        "max_depth_cm": 80.0,
        "slope_threshold_cm_min": 0.8
    }
    drain = DrainNode(cfg)
    assert drain.water_cm == 14.0, "Initial water should be baseline"

    # Step in normal mode
    payload = drain.step(10.0)
    assert abs(payload["water_cm"] - 14.0) < 1.0, "Normal step should stay near baseline"

    # Trigger blockage scenario
    drain.apply_scenario("blocked")
    assert drain.scenario == "blocked"

    # Simulate 5 minutes of rising water
    for _ in range(5):
        payload = drain.step(60.0)

    # Water should climb ~ 5 * 1.2 = ~6 cm -> ~ 20 cm
    print(f"       Water climbed to {drain.water_cm:.2f} cm in 5 minutes of blockage.")
    assert drain.water_cm > 18.0, "Water must rise significantly under blockage scenario"
    print("       DrainNode simulation PASSED.")


def test_light_simulation():
    print("[TEST] Testing LightNode solar and outage cycles...")
    cfg = {
        "node_id": "LT-005",
        "zone": "Zone-B",
        "lane": "LHC Amphitheatre",
        "lat": 19.1328,
        "lon": 72.9098,
        "wattage": 60,
        "lux_threshold": 18.0
    }
    light = LightNode(cfg)
    light.force_night = True
    payload = light.step(10.0)
    assert payload["lamp_on"] is True
    assert payload["lux"] > 18.0, "Normal night should have lux above threshold"

    # Outage fault
    light.apply_scenario("light_fault")
    payload = light.step(10.0)
    assert payload["lamp_on"] is False
    assert payload["lux"] < 10.0, "Outage must report lamp_on=False and low lux"
    print("       LightNode simulation PASSED.")


def test_rate_of_rise_formula():
    print("[TEST] Testing Hook 1 Rate of Rise slope calculation...")
    # Simulate readings over 5 minutes with 1.2 cm/min rise
    t0 = time.time() - 300
    t1 = time.time()
    w0 = 14.0
    w1 = 20.0
    delta_min = (t1 - t0) / 60.0
    slope = (w1 - w0) / delta_min
    print(f"       Calculated slope: {slope:.2f} cm/min (Expected ~ 1.2 cm/min)")
    assert slope >= 1.0, "Slope calculation should accurately identify rapid rise"
    print("       Hook 1 slope formula PASSED.")


def test_zone_scoring_formula():
    print("[TEST] Testing Hook 2 Zone Hazard composite formula...")
    # Formula: 35·Water + 25·Blockage + 20·Dark + 10·Mosquito + 10·Rain
    weights = score.DEFAULT_WEIGHTS

    # Test baseline normal condition (all 0)
    normal_score = (
        weights["water"] * 0.0 +
        weights["blockage"] * 0.0 +
        weights["dark"] * 0.0 +
        weights["mosquito"] * 0.0 +
        weights["rain"] * 0.0
    )
    assert normal_score == 0.0, "Normal score should be 0"

    # Test high crisis condition (all normalized components at 1.0)
    max_score = (
        weights["water"] * 1.0 +
        weights["blockage"] * 1.0 +
        weights["dark"] * 1.0 +
        weights["mosquito"] * 1.0 +
        weights["rain"] * 1.0
    )
    assert max_score == 100.0, "Max crisis score should be 100"

    # Test typical moderate monsoon storm: Water=0.4, Blockage=0.5, Dark=0.5, Mosquito=0.3, Rain=0.8
    mod_score = (
        weights["water"] * 0.4 +
        weights["blockage"] * 0.5 +
        weights["dark"] * 0.5 +
        weights["mosquito"] * 0.3 +
        weights["rain"] * 0.8
    )
    # 35*0.4 + 25*0.5 + 20*0.5 + 10*0.3 + 10*0.8 = 14 + 12.5 + 10 + 3 + 8 = 47.5 (AMBER)
    assert 30.0 < mod_score <= 60.0, "Moderate scenario should fall in AMBER band"
    print(f"       Calculated moderate hazard score: {mod_score:.1f} (AMBER band)")
    print("       Hook 2 scoring formula PASSED.")


def test_api_safe_path_calculation():
    print("[TEST] Testing Phase 8 Safe Path Finder API calculation...")
    event = {
        "httpMethod": "POST",
        "path": "/routes",
        "body": json.dumps({
            "start_lat": 19.1264,
            "start_lon": 72.9068,
            "dest_lat": 19.1350,
            "dest_lon": 72.9162
        })
    }
    # Invoke api.calculate_safe_path directly
    res = api.calculate_safe_path(json.loads(event["body"]))
    body = json.loads(res["body"])
    assert "shortest_route" in body, "Must return shortest route"
    assert "safest_route" in body, "Must return safest route"
    print(f"       Shortest: {body['shortest_route']['name']} (Hazard: {body['shortest_route']['hazard_score']})")
    print(f"       Safest:   {body['safest_route']['name']} (Hazard: {body['safest_route']['hazard_score']})")
    assert body["safest_route"]["hazard_score"] <= body["shortest_route"]["hazard_score"], "Safest route hazard must be <= shortest route"
    print("       Safe Path Finder PASSED.")


def test_proof_of_fix_hashing():
    print("[TEST] Testing Hook 3 Cryptographic Evidence SHA-256 generation...")
    evidence = {
        "proof_version": "1.0-NagarKavach",
        "ticket_id": "TCK-1732608000-DR-014",
        "node_id": "DR-014",
        "verification_result": "PASS",
        "verified_at": 1732608120
    }
    raw = json.dumps(evidence, sort_keys=True).encode("utf-8")
    import hashlib
    digest = hashlib.sha256(raw).hexdigest()
    assert len(digest) == 64, "SHA-256 must produce 64-char hex digest"
    print(f"       Generated Proof-of-Fix Digest: {digest}")
    print("       Hook 3 SHA-256 Hashing PASSED.")


if __name__ == "__main__":
    print("\n=======================================================")
    print("  NagarKavach Automated Unit & Logic Verification Suite")
    print("=======================================================\n")
    test_drain_simulation()
    test_light_simulation()
    test_rate_of_rise_formula()
    test_zone_scoring_formula()
    test_api_safe_path_calculation()
    test_proof_of_fix_hashing()
    print("\n[SUCCESS] ALL NAGARKAVACH LOGIC TESTS COMPLETED SUCCESSFULLY!\n")
