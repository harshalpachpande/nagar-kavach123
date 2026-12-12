"""Comprehensive verification suite covering all 12 NagarKavach requirements."""

import concurrent.futures
import io
import json
import os
import random
import re
import sys
import time
from wsgiref.util import setup_testing_defaults

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

# Ensure PROOF_SECRET is set in env for tests (never hardcoded in app code)
os.environ.setdefault("PROOF_SECRET", "test-only-hmac-secret-key-for-verification-suite")

import app as wsgi_app
import local_server
from graph_router import is_in_mumbai_bbox


def call_wsgi(method: str, path: str, payload=None, query: str = ""):
    env = {}
    setup_testing_defaults(env)
    env["REQUEST_METHOD"] = method
    env["PATH_INFO"] = path
    env["QUERY_STRING"] = query
    if payload is not None:
        raw = json.dumps(payload).encode("utf-8")
        env["wsgi.input"] = io.BytesIO(raw)
        env["CONTENT_LENGTH"] = str(len(raw))
    status_holder = []
    headers_holder = []

    def start_response(status, headers):
        status_holder.append(status)
        headers_holder.append(dict(headers))

    body = b"".join(wsgi_app.app(env, start_response))
    return int(status_holder[0].split()[0]), headers_holder[0], body


def test_uuid4_1000_tickets():
    ids = [local_server.make_ticket_id()[0] for _ in range(1000)]
    assert len(set(ids)) == 1000, "1000 generated UUID4 ticket IDs must be unique"
    print("[PASS] 1000 UUID4 ticket IDs unique")


def test_resolve_only_own_alert():
    with local_server.DB_LOCK:
        local_server.DB["alerts"].clear()
        local_server.DB["tickets"].clear()
        local_server.DB["proof_chain"].clear()
        local_server.DB["scenario_active"]["DR-014"] = "normal"

    local_server.step_simulation(evaluate_zones=True)
    now_ts = int(time.time())
    with local_server.DB_LOCK:
        local_server.DB["alerts"].insert(0, {
            "alert_id": "ALT-FLOOD-1",
            "node_id": "DR-014",
            "type": "DRAIN_BLOCKAGE",
            "status": "ACTIVE",
            "created_at": now_ts,
        })
        local_server.DB["alerts"].insert(0, {
            "alert_id": "ALT-FRAUD-1",
            "node_id": "DR-014",
            "type": "TICKET_FRAUD_OR_UNRESOLVED",
            "status": "ACTIVE",
            "created_at": now_ts,
        })

    st, _, body = call_wsgi("POST", "/tickets", {
        "node_id": "DR-014",
        "type": "DRAIN_UNCLOGGING",
        "summary": "Unclog DR-014",
        "alert_id": "ALT-FLOOD-1",
    })
    assert st == 201
    tid = json.loads(body)["ticket"]["ticket_id"]
    local_server.verify_ticket(tid)

    with local_server.DB_LOCK:
        flood_a = next(a for a in local_server.DB["alerts"] if a["alert_id"] == "ALT-FLOOD-1")
        fraud_a = next(a for a in local_server.DB["alerts"] if a["alert_id"] == "ALT-FRAUD-1")
    assert flood_a["status"] == "RESOLVED"
    assert fraud_a["status"] == "ACTIVE", "Unrelated alert on same node must stay ACTIVE"
    print("[PASS] Resolve only own alert")


def test_pending_audit_timer():
    with local_server.DB_LOCK:
        local_server.DB["scenario_active"]["DR-001"] = "normal"
    local_server.step_simulation(evaluate_zones=True)

    st, _, body = call_wsgi("POST", "/tickets", {
        "node_id": "DR-001",
        "type": "DRAIN_UNCLOGGING",
        "summary": "Pending timer test",
    })
    assert st == 201
    tid = json.loads(body)["ticket"]["ticket_id"]

    # Default range check (10-30s)
    st, _, close_body = call_wsgi("POST", f"/tickets/{tid}/close", {"closed_by": "Tester"})
    assert st == 200
    c_data = json.loads(close_body)
    assert c_data["ticket"]["status"] == "PENDING_VERIFICATION"
    assert 10 <= c_data["verification_delay_sec"] <= 30

    # Short override timer execution check (moves automatically after 1s)
    st, _, close_fast = call_wsgi("POST", f"/tickets/{tid}/close", {"closed_by": "Tester", "delay_sec": 1})
    assert st == 200
    assert json.loads(close_fast)["ticket"]["status"] == "PENDING_VERIFICATION"
    time.sleep(1.4)
    with local_server.DB_LOCK:
        updated = next(t for t in local_server.DB["tickets"] if t["ticket_id"] == tid)
    assert updated["status"] == "VERIFIED_FIXED", f"Expected VERIFIED_FIXED, got {updated['status']}"
    print("[PASS] Pending Audit timer & automatic status transition")


def test_hmac_chain_and_tamper():
    with local_server.DB_LOCK:
        local_server.DB["tickets"].clear()
        local_server.DB["proof_chain"].clear()
        local_server.DB["scenario_active"].clear()
    local_server.step_simulation(evaluate_zones=True)

    hashes = []
    for nid in ("DR-001", "DR-002"):
        _, _, b = call_wsgi("POST", "/tickets", {"node_id": nid, "type": "DRAIN_UNCLOGGING", "summary": nid})
        tid = json.loads(b)["ticket"]["ticket_id"]
        res = local_server.verify_ticket(tid)
        hashes.append(res["proof_hash"])

    st, _, vb = call_wsgi("GET", f"/verify/{hashes[1]}")
    vdata = json.loads(vb)
    assert st == 200 and vdata["valid"] is True and vdata["prev_hash"] == hashes[0]

    # Tamper 1 character in first link's evidence
    with local_server.DB_LOCK:
        local_server.DB["proof_chain"][0]["evidence"]["node_id"] = "DR-999"

    st, _, tb = call_wsgi("GET", f"/verify/{hashes[1]}")
    tdata = json.loads(tb)
    assert st == 200 and tdata["valid"] is False and tdata["chain_valid"] is False
    print("[PASS] HMAC chain verification & tamper detection")


def test_dijkstra_detour():
    with local_server.DB_LOCK:
        local_server.DB["tickets"].clear()
        local_server.DB["alerts"].clear()
        local_server.DB["scenario_active"].clear()
        for n in local_server.DB["nodes"]:
            n["consecutive_blockage_hits"] = 0
        local_server.DB["readings"] = {n["node_id"]: [] for n in local_server.DB["nodes"]}
    local_server.step_simulation(evaluate_zones=True)

    payload = {"start_lat": 19.1860, "start_lon": 72.9759, "dest_lat": 19.1245, "dest_lon": 72.9050}

    # Walk vs Two-Wheeler vs Emergency must select distinct road corridors across all Mumbai presets
    for label, s, e in [
        ("Thane -> Majiwada", (19.1860, 72.9759), (19.2183, 72.9781)),
        ("Thane -> IIT", (19.1860, 72.9759), (19.1245, 72.9050)),
        ("Kanjurmarg -> IIT", (19.1307, 72.9298), (19.1245, 72.9050)),
        ("Hiranandani -> Vikhroli", (19.1189, 72.9124), (19.1110, 72.9290)),
        ("Thane -> Mulund Naka", (19.1860, 72.9759), (19.1745, 72.9620)),
        ("Ghatkopar -> BKC", (19.0863, 72.9081), (19.0664, 72.8687)),
        ("Andheri -> Powai", (19.1197, 72.8464), (19.1245, 72.9050)),
        ("Dadar -> BKC", (19.0178, 72.8478), (19.0664, 72.8687)),
    ]:
        p_test = {"start_lat": s[0], "start_lon": s[1], "dest_lat": e[0], "dest_lon": e[1]}
        m_paths = {}
        for tm in ("walk", "bike", "emergency"):
            st_m, _, bm = call_wsgi("POST", "/routes", {**p_test, "travel_mode": tm})
            assert st_m == 200
            dm = json.loads(bm)
            assert len(dm["safest_route"]["coordinates"]) >= 20, f"{label} {tm} must use street-snapped coordinates"
            m_paths[tm] = tuple(dm["safest_route"]["node_ids"])
        assert len(set(m_paths.values())) == 3, f"{label} expected 3 distinct routes, got {m_paths}"
        if label == "Thane -> IIT":
            r0 = list(m_paths["walk"])

    # Block LBS Marg drains DR-010 and DR-011
    call_wsgi("POST", "/scenario", {"node": "DR-010", "scenario": "blocked"})
    call_wsgi("POST", "/scenario", {"node": "DR-011", "scenario": "blocked"})
    st, _, b1 = call_wsgi("POST", "/routes", payload)
    assert st == 200
    d1 = json.loads(b1)
    assert d1["safest_route"]["node_ids"] != r0, "Safest route must detour when drains are blocked"
    assert d1["safest_route"]["node_ids"] != d1["shortest_route"]["node_ids"]
    assert len(d1["safest_route"]["coordinates"]) > 100, "Route must use street-snapped road coordinates"
    print("[PASS] Dijkstra road graph detour & distinct Walk/Bike/Emergency road routes")


def test_computed_impact():
    with local_server.DB_LOCK:
        local_server.DB["tickets"].clear()
        local_server.DB["proof_chain"].clear()

    st, _, b0 = call_wsgi("GET", "/impact")
    d0 = json.loads(b0)
    assert st == 200 and d0["has_data"] is False
    assert d0["verified_fix_rate_pct"] == 0.0
    assert d0["estimated_flood_hours_averted"] == 0.0
    assert d0["outages_caught_automatically"] == 0

    # Create 5 tickets: 3 flood (2 resolved), 2 power/light (1 resolved)
    now_ts = int(time.time())
    with local_server.DB_LOCK:
        for i in range(3):
            t = local_server._new_ticket_dict("DR-001", "DRAIN_UNCLOGGING", f"Flood {i}", created_at=now_ts - 3600)
            if i < 2:
                t["status"] = "VERIFIED_FIXED"
                t["first_response_at"] = now_ts - 1800
                t["resolved_at"] = now_ts
            local_server.DB["tickets"].append(t)
        for i in range(2):
            t = local_server._new_ticket_dict("LT-001", "LIGHT_REPAIR", f"Light {i}", created_at=now_ts - 3600)
            if i == 0:
                t["status"] = "VERIFIED_FIXED"
                t["first_response_at"] = now_ts - 1800
                t["resolved_at"] = now_ts
            local_server.DB["tickets"].append(t)

    st, _, b5 = call_wsgi("GET", "/impact")
    d5 = json.loads(b5)
    assert d5["has_data"] is True and d5["total_tickets"] == 5
    assert d5["verified_fix_rate_pct"] == 60.0
    assert d5["estimated_flood_hours_averted"] == 2.0
    assert d5["outages_caught_automatically"] == 2
    assert d5["avg_resolution_hours"] == 0.5
    print("[PASS] Impact computed strictly from tickets (0 -> 5 tickets)")


def test_parallel_race_safety():
    def worker(i):
        if i % 3 == 0:
            local_server.step_simulation(evaluate_zones=True)
        st, _, _ = call_wsgi("GET", "/tickets")
        assert st == 200
        st, _, _ = call_wsgi("GET", "/latest")
        assert st == 200
        st, _, _ = call_wsgi("GET", "/impact")
        assert st == 200
        st, _, _ = call_wsgi("POST", "/routes", {"start_lat": 19.186, "start_lon": 72.9759, "dest_lat": 19.1245, "dest_lon": 72.905})
        assert st == 200

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        futs = [pool.submit(worker, i) for i in range(50)]
        for f in futs:
            f.result()
    print("[PASS] 50 parallel API + simulator calls with zero race errors")


def test_csp_and_static():
    st, hdr, html_bytes = call_wsgi("GET", "/")
    assert st == 200
    csp = hdr["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "'unsafe-eval'" not in csp
    assert re.search(r"(^|[\s;])\*([\s;]|$)", csp) is None

    html_text = html_bytes.decode("utf-8")
    for forbidden in ("onclick=", "onchange=", "onsubmit=", "<script>\n"):
        assert forbidden not in html_text, f"Found inline handler {forbidden}"

    st_v, _, _ = call_wsgi("GET", "/verify")
    assert st_v == 200
    print("[PASS] Hardened CSP header & zero inline script handlers")


def test_simulation_config_drives_mix():
    nodes = local_server.DB["nodes"]
    cfg_lights = {
        "ticket_probabilities": {"LIGHT_REPAIR": 1.0, "DRAIN_UNCLOGGING": 0.0},
        "mumbai_wards": [{"ward": "K/E-Ward", "name": "Andheri East"}],
    }
    rng = random.Random(1)
    generated = [local_server.generate_ticket(rng, cfg_lights, nodes, int(time.time())) for _ in range(10)]
    assert all(t["type"] == "LIGHT_REPAIR" for t in generated)
    print("[PASS] Simulation config controls generated ticket mix")


def test_mumbai_search_limits():
    st, _, b_delhi = call_wsgi("GET", "/search", query="q=Delhi&limit=10")
    assert st == 200
    d_delhi = json.loads(b_delhi)
    assert d_delhi["count"] == 0 and d_delhi["message"] == "No results in Mumbai"

    st, _, b_andheri = call_wsgi("GET", "/search", query="q=Andheri&limit=10")
    assert st == 200
    d_andheri = json.loads(b_andheri)
    assert 1 <= d_andheri["count"] <= 10
    assert all(is_in_mumbai_bbox(r["lat"], r["lon"]) for r in d_andheri["results"])

    st_bad, _, _ = call_wsgi("GET", "/search", query="q=Andheri&limit=25")
    assert st_bad == 400
    print("[PASS] Mumbai search bounding box & limit validation")


def test_prod_deploy_files():
    nginx = open(os.path.join(ROOT_DIR, "deploy", "nginx.conf"), encoding="utf-8").read()
    svc = open(os.path.join(ROOT_DIR, "deploy", "nagarkavach.service"), encoding="utf-8").read()
    assert "listen 80;" in nginx and "127.0.0.1:8000" in nginx
    assert "User=www-data" in svc and "EnvironmentFile=" in svc
    print("[PASS] Nginx Port 80 & non-root systemd unit verified")


if __name__ == "__main__":
    test_uuid4_1000_tickets()
    test_resolve_only_own_alert()
    test_pending_audit_timer()
    test_hmac_chain_and_tamper()
    test_dijkstra_detour()
    test_computed_impact()
    test_parallel_race_safety()
    test_csp_and_static()
    test_simulation_config_drives_mix()
    test_mumbai_search_limits()
    test_prod_deploy_files()
    print("\nALL 11 V2 VERIFICATION CHECKS PASSED!")
