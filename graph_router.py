"""Mumbai Road Graph & Weighted Dijkstra Safe Path Engine for NagarKavach.

Loads a pre-built GraphML road network (`data/mumbai_graph.graphml`) once at
startup (with an optional OSMnx builder helper for regenerating from OSM).
Computes `shortest` (low hazard sensitivity) vs `safest` (high hazard penalty,
with penalty = 999 for blocked drains / active flood reports) routes via Dijkstra.
"""

import heapq
import json
import math
import os
import threading
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_GRAPHML_PATH = os.path.join(BASE_DIR, "data", "mumbai_graph.graphml")
DEFAULT_GEOM_PATH = os.path.join(BASE_DIR, "data", "edge_geometries.json")
DEFAULT_MODE_ROUTES_PATH = os.path.join(BASE_DIR, "data", "mode_routes_cache.json")

# Mumbai Metropolitan Region bounding box: Lat 18.89..19.32, Lon 72.77..72.99
MUMBAI_BBOX = {
    "min_lat": 18.89,
    "max_lat": 19.32,
    "min_lon": 72.77,
    "max_lon": 72.99,
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Returns great-circle distance in meters between two WGS84 coordinates."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return 6371000.0 * c


def is_in_mumbai_bbox(lat: float, lon: float) -> bool:
    """Checks whether coordinates fall inside the Mumbai bounding box."""
    return (
        MUMBAI_BBOX["min_lat"] <= lat <= MUMBAI_BBOX["max_lat"]
        and MUMBAI_BBOX["min_lon"] <= lon <= MUMBAI_BBOX["max_lon"]
    )


def build_mumbai_graph_with_osmnx(output_path: str = DEFAULT_GRAPHML_PATH) -> str:
    """Downloads Mumbai road graph once via OSMnx and saves it as GraphML."""
    import osmnx as ox  # Optional; only needed when regenerating from live OSM

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    bbox = (
        MUMBAI_BBOX["min_lon"],
        MUMBAI_BBOX["min_lat"],
        MUMBAI_BBOX["max_lon"],
        MUMBAI_BBOX["max_lat"],
    )
    graph = ox.graph_from_bbox(bbox=bbox, network_type="drive", simplify=True)
    ox.save_graphml(graph, filepath=output_path)
    return output_path


# Road-type cost multipliers per travel mode so Walk, Two-Wheeler, and Emergency
# pick genuinely appropriate Mumbai road corridors while still detouring around hazards.
MODE_HIGHWAY_WEIGHTS: Dict[str, Dict[str, float]] = {
    "walk": {
        "secondary": 0.55,
        "primary": 1.65,
        "trunk": 3.8,   # Pedestrians stick to secondary/walkable corridors and avoid highways
    },
    "bike": {
        "primary": 0.70,
        "secondary": 1.75,
        "trunk": 2.9,   # Two-wheelers favor primary arterial roads (LBS Marg, Agra Rd, JVLR)
    },
    "emergency": {
        "trunk": 0.32,     # Emergency vehicles prioritize Eastern/Western Express Highways & flyovers
        "primary": 1.35,
        "secondary": 2.8,  # Avoids narrow local lanes when trunk/primary corridors exist
    },
}


class MumbaiRoadGraph:
    """In-memory weighted directed graph parsed from GraphML."""

    def __init__(
        self,
        graphml_path: str = DEFAULT_GRAPHML_PATH,
        geom_path: str = DEFAULT_GEOM_PATH,
        mode_routes_path: str = DEFAULT_MODE_ROUTES_PATH,
    ):
        self.graphml_path = graphml_path
        self.geom_path = geom_path
        self.mode_routes_path = mode_routes_path
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.adj: Dict[str, List[Dict[str, Any]]] = {}
        self.edges: List[Dict[str, Any]] = []
        self.edge_geometries: Dict[str, List[List[float]]] = {}
        self.mode_routes_cache: Dict[str, Dict[str, Any]] = {}
        self._live_osm_cache_lock = threading.Lock()
        self._live_osm_cache: Dict[str, Tuple[float, List[List[float]]]] = {}
        self._load_graphml(graphml_path)
        self._load_geometries(geom_path)
        self._load_mode_routes(mode_routes_path)

    def _load_geometries(self, path: str) -> None:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                self.edge_geometries = json.load(f)

    def _load_mode_routes(self, path: str) -> None:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                self.mode_routes_cache = json.load(f)

    def _load_graphml(self, path: str) -> None:
        if not os.path.exists(path):
            raise FileNotFoundError(f"Mumbai GraphML cache not found: {path}")

        tree = ET.parse(path)
        root = tree.getroot()
        ns = ""
        if root.tag.startswith("{"):
            ns = root.tag.split("}")[0] + "}"

        key_map: Dict[str, str] = {}
        for key_el in root.findall(f"{ns}key"):
            kid = key_el.attrib.get("id", "")
            kname = key_el.attrib.get("attr.name", kid)
            if kid:
                key_map[kid] = kname

        graph_el = root.find(f"{ns}graph")
        if graph_el is None:
            raise ValueError("Invalid GraphML: missing <graph> element")

        for node_el in graph_el.findall(f"{ns}node"):
            nid = node_el.attrib["id"]
            attrs: Dict[str, Any] = {}
            for d in node_el.findall(f"{ns}data"):
                k = key_map.get(d.attrib.get("key", ""), d.attrib.get("key", ""))
                attrs[k] = d.text or ""
            lat = float(attrs.get("y", attrs.get("lat", 0.0)))
            lon = float(attrs.get("x", attrs.get("lon", 0.0)))
            self.nodes[nid] = {
                "id": nid,
                "lat": lat,
                "lon": lon,
                "name": attrs.get("name", nid),
                "zone": attrs.get("zone", ""),
            }
            self.adj[nid] = []

        for edge_el in graph_el.findall(f"{ns}edge"):
            u = edge_el.attrib["source"]
            v = edge_el.attrib["target"]
            if u not in self.nodes or v not in self.nodes:
                continue
            attrs = {}
            for d in edge_el.findall(f"{ns}data"):
                k = key_map.get(d.attrib.get("key", ""), d.attrib.get("key", ""))
                attrs[k] = d.text or ""
            nu, nv = self.nodes[u], self.nodes[v]
            length_m = float(attrs.get("length", 0.0) or haversine_m(nu["lat"], nu["lon"], nv["lat"], nv["lon"]))
            edge = {
                "u": u,
                "v": v,
                "length": max(10.0, length_m),
                "highway": attrs.get("highway", "secondary"),
                "name": attrs.get("name", f"{nu['name']} - {nv['name']}"),
            }
            self.adj[u].append(edge)
            self.edges.append(edge)

    def nearest_node(self, lat: float, lon: float) -> str:
        """Returns the closest graph intersection ID to (lat, lon)."""
        return min(
            self.nodes.keys(),
            key=lambda nid: haversine_m(lat, lon, self.nodes[nid]["lat"], self.nodes[nid]["lon"]),
        )

    def _edge_midpoint(self, edge: Dict[str, Any]) -> Tuple[float, float]:
        nu = self.nodes[edge["u"]]
        nv = self.nodes[edge["v"]]
        return ((nu["lat"] + nv["lat"]) / 2.0, (nu["lon"] + nv["lon"]) / 2.0)

    def _point_to_seg_coords_m(
        self, plat: float, plon: float, alat: float, alon: float, blat: float, blon: float
    ) -> float:
        cos_lat = math.cos(math.radians(plat))
        ax, ay = alon * cos_lat, alat
        bx, by = blon * cos_lat, blat
        px, py = plon * cos_lat, plat
        dx, dy = bx - ax, by - ay
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq <= 1e-12:
            return haversine_m(plat, plon, alat, alon)
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
        return haversine_m(plat, plon, ay + t * dy, (ax + t * dx) / cos_lat)

    def _point_to_segment_m(
        self, plat: float, plon: float, u_id: str, v_id: str
    ) -> float:
        """Minimum distance in meters from a point to edge (u, v) road geometry."""
        geom = self.edge_geometries.get(f"{u_id}->{v_id}")
        if geom and len(geom) >= 2:
            best = float("inf")
            # Sample vertices/segments along cached road polyline
            step = max(1, len(geom) // 25)
            pts = geom[::step]
            if pts[-1] != geom[-1]:
                pts.append(geom[-1])
            for i in range(len(pts) - 1):
                d = self._point_to_seg_coords_m(
                    plat, plon, pts[i][1], pts[i][0], pts[i + 1][1], pts[i + 1][0]
                )
                if d < best:
                    best = d
            return best
        u = self.nodes[u_id]
        v = self.nodes[v_id]
        return self._point_to_seg_coords_m(plat, plon, u["lat"], u["lon"], v["lat"], v["lon"])

    def compute_edge_hazards(
        self,
        sensor_nodes: List[Dict[str, Any]],
        readings: Dict[str, List[Dict[str, Any]]],
        tickets: List[Dict[str, Any]],
        zone_scores: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Tuple[Dict[Tuple[str, str], float], Dict[Tuple[str, str], List[str]]]:
        """Computes hazard_penalty per edge from live sensor readings and open flood tickets."""
        penalties: Dict[Tuple[str, str], float] = {}
        reasons: Dict[Tuple[str, str], List[str]] = {}
        node_lookup = {n["node_id"]: n for n in sensor_nodes}

        hazard_points: List[Tuple[float, float, float, str]] = []

        # 1. Sensor telemetry hazards
        for n in sensor_nodes:
            nid = n["node_id"]
            lat = float(n.get("lat", 0.0))
            lon = float(n.get("lon", 0.0))
            if not lat or not lon:
                continue
            hist = readings.get(nid, [])
            latest = hist[-1] if hist else {}
            status = latest.get("status", "NORMAL")

            if n.get("type") == "drain":
                warn = float(n.get("warning_cm", 35.0))
                water = float(latest.get("water_cm", n.get("baseline_cm", 12.0)))
                if status in {"BLOCKAGE_RISING", "CRITICAL_OVERFLOW"} or latest.get("scenario") in {"blocked", "fix_fake"}:
                    hazard_points.append((lat, lon, 999.0, f"{nid} blocked/flooded ({status})"))
                elif status == "WARNING" or water >= warn:
                    hazard_points.append((lat, lon, 12.0, f"{nid} elevated water ({water:.1f}cm)"))
                elif latest.get("is_raining"):
                    hazard_points.append((lat, lon, 2.5, f"{nid} monsoon rain"))
            elif n.get("type") == "light":
                if status == "OUTAGE" or latest.get("scenario") in {"light_fault", "fix_fake"}:
                    hazard_points.append((lat, lon, 6.0, f"{nid} streetlight outage"))

        # 2. Active flood / blockage tickets (manual citizen reports or auto-tickets)
        active_statuses = {"OPEN", "PENDING_VERIFICATION", "REOPENED"}
        for t in tickets:
            if t.get("status") not in active_statuses:
                continue
            t_type = str(t.get("type", "")).upper()
            summary = str(t.get("summary", "")).lower()
            is_flood = (
                "DRAIN" in t_type
                or "FLOOD" in t_type
                or "DEBRIS" in t_type
                or "flood" in summary
                or "waterlog" in summary
                or "block" in summary
            )
            penalty_val = 999.0 if is_flood else 5.0
            lat = t.get("lat")
            lon = t.get("lon")
            if (lat is None or lon is None) and t.get("node_id") in node_lookup:
                sn = node_lookup[t["node_id"]]
                lat, lon = sn.get("lat"), sn.get("lon")
            if lat is not None and lon is not None:
                hazard_points.append(
                    (float(lat), float(lon), penalty_val, f"Ticket {t.get('display_id', t.get('ticket_id', '')[:8])} ({t_type})")
                )

        # Map each hazard point to nearby road segments
        for hlat, hlon, hpen, label in hazard_points:
            # Find nearest edge(s) within 550m (or at least the single closest edge within 1500m)
            edge_dists = []
            for edge in self.edges:
                d = self._point_to_segment_m(hlat, hlon, edge["u"], edge["v"])
                edge_dists.append((d, edge))
            edge_dists.sort(key=lambda x: x[0])

            matched = [e for d, e in edge_dists if d <= 450.0]
            if not matched and edge_dists and edge_dists[0][0] <= 1800.0:
                matched = [edge_dists[0][1]]

            for edge in matched:
                key = (edge["u"], edge["v"])
                penalties[key] = max(penalties.get(key, 0.0), hpen)
                reasons.setdefault(key, [])
                if label not in reasons[key]:
                    reasons[key].append(label)

        # Baseline small zone hazard contribution so normal conditions remain clean
        if zone_scores:
            for edge in self.edges:
                u_zone = self.nodes[edge["u"]].get("zone") or self.nodes[edge["v"]].get("zone")
                if u_zone and u_zone in zone_scores:
                    z_score = float(zone_scores[u_zone].get("score", 10.0))
                    key = (edge["u"], edge["v"])
                    penalties[key] = max(penalties.get(key, 0.0), round(z_score / 50.0, 2))

        return penalties, reasons

    def dijkstra_route(
        self,
        start_lat: float,
        start_lon: float,
        dest_lat: float,
        dest_lon: float,
        edge_penalties: Dict[Tuple[str, str], float],
        edge_reasons: Dict[Tuple[str, str], List[str]],
        mode: str = "safest",
        travel_mode: str = "walk",
    ) -> Dict[str, Any]:
        """Runs Dijkstra on the weighted Mumbai graph for `safest` or `shortest` mode."""
        src = self.nearest_node(start_lat, start_lon)
        dst = self.nearest_node(dest_lat, dest_lon)

        # Mode sensitivity: safest uses full penalty (999 forces detour), shortest uses minimal penalty
        hazard_multiplier = 1.0 if mode == "safest" else 0.0005
        hw_weights = MODE_HIGHWAY_WEIGHTS.get(travel_mode, MODE_HIGHWAY_WEIGHTS["walk"])

        dist_cost: Dict[str, float] = {src: 0.0}
        prev_edge: Dict[str, Dict[str, Any]] = {}
        pq: List[Tuple[float, str]] = [(0.0, src)]
        visited = set()

        while pq:
            cur_w, u = heapq.heappop(pq)
            if u in visited:
                continue
            visited.add(u)
            if u == dst:
                break

            for edge in self.adj.get(u, []):
                v = edge["v"]
                if v in visited:
                    continue
                pen = edge_penalties.get((u, v), 0.0)
                hw_mult = hw_weights.get(edge.get("highway", "secondary"), 1.0)
                if mode == "safest":
                    weight = edge["length"] * hw_mult * (1.0 + hazard_multiplier * pen)
                else:
                    # Shortest corridor minimizes physical road distance
                    weight = edge["length"] * (1.0 + hazard_multiplier * min(pen, 5.0))
                cand = cur_w + weight
                if cand < dist_cost.get(v, float("inf")):
                    dist_cost[v] = cand
                    prev_edge[v] = edge
                    heapq.heappush(pq, (cand, v))

        # Reconstruct path
        path_edges: List[Dict[str, Any]] = []
        cur = dst
        while cur != src and cur in prev_edge:
            e = prev_edge[cur]
            path_edges.append(e)
            cur = e["u"]
        path_edges.reverse()

        coords: List[List[float]] = []
        total_length_m = 0.0
        max_pen = 0.0
        sum_weighted_pen = 0.0
        roads: List[str] = []
        traversed_hazards: List[str] = []

        def _append_pt(pt: List[float]) -> None:
            if not coords or (abs(coords[-1][0] - pt[0]) > 1e-6 or abs(coords[-1][1] - pt[1]) > 1e-6):
                coords.append([round(pt[0], 6), round(pt[1], 6)])

        if path_edges:
            first_node = self.nodes[src]
            d_start = haversine_m(start_lat, start_lon, first_node["lat"], first_node["lon"])
            if d_start > 50:
                _append_pt([start_lon, start_lat])
                total_length_m += d_start

            for e in path_edges:
                seg_pts = self.edge_geometries.get(f"{e['u']}->{e['v']}")
                if seg_pts and len(seg_pts) >= 2:
                    for pt in seg_pts:
                        _append_pt(pt)
                else:
                    nu = self.nodes[e["u"]]
                    nv = self.nodes[e["v"]]
                    _append_pt([nu["lon"], nu["lat"]])
                    _append_pt([nv["lon"], nv["lat"]])

                total_length_m += e["length"]
                pen = edge_penalties.get((e["u"], e["v"]), 0.0)
                max_pen = max(max_pen, pen)
                sum_weighted_pen += pen * e["length"]
                if e["name"] and (not roads or roads[-1] != e["name"]):
                    roads.append(e["name"])
                for r in edge_reasons.get((e["u"], e["v"]), []):
                    if r not in traversed_hazards:
                        traversed_hazards.append(r)

            last_node = self.nodes[dst]
            d_end = haversine_m(dest_lat, dest_lon, last_node["lat"], last_node["lon"])
            if d_end > 50:
                total_length_m += d_end
                _append_pt([dest_lon, dest_lat])
        else:
            total_length_m = max(350.0, haversine_m(start_lat, start_lon, dest_lat, dest_lon))
            _append_pt([start_lon, start_lat])
            _append_pt([dest_lon, dest_lat])
        total_dist_int = max(350, int(round(total_length_m)))

        avg_pen = (sum_weighted_pen / max(1.0, total_length_m)) if total_length_m > 0 else 0.0
        hazard_score = round(min(99.9, max(4.0, (avg_pen * 8.0) + (15.0 if max_pen >= 999.0 else max_pen * 1.2))), 1)
        risk_band = "RED" if hazard_score > 60 else ("AMBER" if hazard_score > 30 else "GREEN")

        speed_m_per_min = 360.0 if travel_mode == "bike" else (600.0 if travel_mode == "emergency" else 75.0)
        est_minutes = max(3, int(round(total_dist_int / speed_m_per_min)))

        # Identify high-penalty hazards present on the graph that this safest route avoided
        avoided_hazards: List[str] = []
        if mode == "safest":
            for key, pen in edge_penalties.items():
                if pen >= 12.0:
                    for r in edge_reasons.get(key, []):
                        if r not in traversed_hazards and r not in avoided_hazards:
                            avoided_hazards.append(r)

        # Snap to clean continuous OSM road geometry (pedestrian footpaths for Walk without U-turns,
        # two-wheeler streets for Bike, expressways for Emergency), preserving Dijkstra detours.
        node_ids = [src] + [e["v"] for e in path_edges]
        snapped = self._snap_continuous_route(
            start_lat=start_lat,
            start_lon=start_lon,
            dest_lat=dest_lat,
            dest_lon=dest_lon,
            node_ids=node_ids,
            mode=mode,
            travel_mode=travel_mode,
            detour_active=bool(avoided_hazards),
        )
        if snapped is not None:
            snap_dist, snap_coords = snapped
            if len(snap_coords) >= 2:
                coords = snap_coords
                total_dist_int = max(350, int(round(snap_dist)))
                est_minutes = max(3, int(round(total_dist_int / speed_m_per_min)))

        mode_titles = {
            "walk": "Safest Walk Route",
            "bike": "Safest Two-Wheeler Route",
            "emergency": "Emergency Priority Corridor",
        }
        return {
            "name": f"{mode_titles.get(travel_mode, 'Safest Kavach Route')} (Dijkstra)" if mode == "safest" else "Shortest Direct Road Path (Dijkstra)",
            "mode": mode,
            "travel_mode": travel_mode,
            "distance_m": total_dist_int,
            "estimated_minutes": est_minutes,
            "hazard_score": hazard_score,
            "risk_band": risk_band,
            "coordinates": coords,
            "node_ids": node_ids,
            "roads": roads[:8],
            "hazards_encountered": traversed_hazards,
            "avoided_hazards": avoided_hazards,
        }

    def _snap_continuous_route(
        self,
        start_lat: float,
        start_lon: float,
        dest_lat: float,
        dest_lon: float,
        node_ids: List[str],
        mode: str,
        travel_mode: str,
        detour_active: bool,
    ) -> Optional[Tuple[float, List[List[float]]]]:
        """Returns clean road-snapped (distance_m, coords) using continuous OSM routing."""
        profile_key = travel_mode if mode == "safest" else "emergency"
        waypoints: List[Tuple[float, float]] = [(start_lat, start_lon)]

        if detour_active and mode == "safest" and len(node_ids) >= 3:
            # Pick a single mid-corridor detour anchor node on the safe alternate road
            # so OSRM detours cleanly around the blocked road without pin U-turn loops.
            mid_candidates = node_ids[1:-1]
            anchor_id = max(
                mid_candidates,
                key=lambda nid: self._point_to_seg_coords_m(
                    self.nodes[nid]["lat"],
                    self.nodes[nid]["lon"],
                    start_lat,
                    start_lon,
                    dest_lat,
                    dest_lon,
                ),
            )
            anchor = self.nodes[anchor_id]
            waypoints.append((anchor["lat"], anchor["lon"]))

        waypoints.append((dest_lat, dest_lon))

        # 1. Static preset cache (instant, works offline)
        if len(waypoints) == 2:
            pair_key = f"{start_lat:.4f},{start_lon:.4f}->{dest_lat:.4f},{dest_lon:.4f}"
            cached_pair = self.mode_routes_cache.get(pair_key, {})
            if profile_key in cached_pair:
                entry = cached_pair[profile_key]
                return float(entry["distance_m"]), entry["coordinates"]

        # 2. In-memory live cache
        wp_str = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in waypoints)
        cache_key = f"{profile_key}:{wp_str}"
        with self._live_osm_cache_lock:
            if cache_key in self._live_osm_cache:
                return self._live_osm_cache[cache_key]

        # 3. Live continuous OSM routing (routed-foot eliminates car U-turns for walking)
        svc_map = {
            "walk": ("routed-foot", "foot"),
            "bike": ("routed-bike", "driving"),
            "emergency": ("routed-car", "driving"),
        }
        folder, prof = svc_map.get(profile_key, ("routed-foot", "foot"))
        url = (
            f"https://routing.openstreetmap.de/{folder}/route/v1/{prof}/{wp_str}"
            "?overview=full&geometries=geojson&alternatives=true&continue_straight=true"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "NagarKavach/1.0"})
            with urllib.request.urlopen(req, timeout=1.8) as resp:
                routes = json.loads(resp.read().decode("utf-8")).get("routes") or []
            if not routes:
                return None
            chosen = routes[0]
            if profile_key == "bike" and len(routes) > 1:
                # Prefer distinct two-wheeler corridor if alternative exists
                chosen = routes[1] if len(routes[1]["geometry"]["coordinates"]) >= 10 else routes[0]
            result = (round(float(chosen["distance"]), 1), chosen["geometry"]["coordinates"])
            with self._live_osm_cache_lock:
                self._live_osm_cache[cache_key] = result
            return result
        except Exception:
            return None


import time
import urllib.parse
import urllib.request

_GRAPH_LOCK = threading.Lock()
_CACHED_GRAPH: Optional[MumbaiRoadGraph] = None

# 5-minute TTL search cache: (query_lower, limit) -> (expires_at, results_list)
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: Dict[Tuple[str, int], Tuple[float, List[Dict[str, Any]]]] = {}
_SEARCH_CACHE_TTL_SEC = 300.0

MUMBAI_PLACES_DIRECTORY: List[Dict[str, Any]] = [
    {"name": "Andheri East Railway & Metro Station", "lat": 19.1197, "lon": 72.8464, "zone": "Zone-A", "type": "station"},
    {"name": "Andheri West (DN Nagar / Link Rd)", "lat": 19.1264, "lon": 72.8315, "zone": "Zone-A", "type": "locality"},
    {"name": "Andheri MIDC / SEEPZ Gate", "lat": 19.1225, "lon": 72.8742, "zone": "Zone-A", "type": "hub"},
    {"name": "Andheri Marol Naka Metro", "lat": 19.1191, "lon": 72.8827, "zone": "Zone-A", "type": "station"},
    {"name": "Andheri Chakala (JB Nagar) Metro", "lat": 19.1114, "lon": 72.8615, "zone": "Zone-A", "type": "station"},
    {"name": "Andheri Saki Naka Junction", "lat": 19.1038, "lon": 72.8878, "zone": "Zone-A", "type": "junction"},
    {"name": "Andheri Lokhandwala Complex", "lat": 19.1422, "lon": 72.8260, "zone": "Zone-A", "type": "locality"},
    {"name": "Andheri Versova Metro", "lat": 19.1313, "lon": 72.8214, "zone": "Zone-A", "type": "station"},
    {"name": "Andheri Chandivali Studio Rd", "lat": 19.1128, "lon": 72.8985, "zone": "Zone-A", "type": "locality"},
    {"name": "Andheri Jogeshwari-Vikhroli Link Rd (JVLR)", "lat": 19.1336, "lon": 72.8691, "zone": "Zone-A", "type": "road"},
    {"name": "Andheri Veera Desai Road", "lat": 19.1330, "lon": 72.8355, "zone": "Zone-A", "type": "road"},
    {"name": "Andheri Western Express Highway Metro", "lat": 19.1157, "lon": 72.8565, "zone": "Zone-A", "type": "station"},
    {"name": "Thane Railway Station (West)", "lat": 19.1860, "lon": 72.9759, "zone": "Zone-D", "type": "station"},
    {"name": "Teen Hath Naka, Thane", "lat": 19.1895, "lon": 72.9635, "zone": "Zone-D", "type": "junction"},
    {"name": "Majiwada Junction, Thane", "lat": 19.2183, "lon": 72.9781, "zone": "Zone-D", "type": "junction"},
    {"name": "Viviana Mall / Ghodbunder, Thane", "lat": 19.2085, "lon": 72.9715, "zone": "Zone-D", "type": "landmark"},
    {"name": "Mulund West Railway Station", "lat": 19.1726, "lon": 72.9565, "zone": "Zone-C", "type": "station"},
    {"name": "Mulund Check Naka (EEH)", "lat": 19.1745, "lon": 72.9620, "zone": "Zone-C", "type": "junction"},
    {"name": "Bhandup Railway Station (West)", "lat": 19.1450, "lon": 72.9370, "zone": "Zone-C", "type": "station"},
    {"name": "Kanjurmarg Railway Station (West)", "lat": 19.1307, "lon": 72.9298, "zone": "Zone-B", "type": "station"},
    {"name": "Vikhroli Railway Station (West)", "lat": 19.1110, "lon": 72.9290, "zone": "Zone-B", "type": "station"},
    {"name": "Powai - Hiranandani Gardens", "lat": 19.1189, "lon": 72.9124, "zone": "Zone-A", "type": "locality"},
    {"name": "IIT Bombay Main Gate (JVLR), Powai", "lat": 19.1245, "lon": 72.9050, "zone": "Zone-A", "type": "landmark"},
    {"name": "Powai Lake Promenade", "lat": 19.1275, "lon": 72.9155, "zone": "Zone-A", "type": "landmark"},
    {"name": "Ghatkopar Railway & Metro Station", "lat": 19.0863, "lon": 72.9081, "zone": "Zone-B", "type": "station"},
    {"name": "BKC (Bandra Kurla Complex)", "lat": 19.0664, "lon": 72.8687, "zone": "Zone-B", "type": "hub"},
    {"name": "Bandra West Railway Station", "lat": 19.0544, "lon": 72.8402, "zone": "Zone-B", "type": "station"},
    {"name": "Dadar TT Circle", "lat": 19.0178, "lon": 72.8478, "zone": "Zone-B", "type": "junction"},
    {"name": "Sion Circle (Eastern Express Hwy)", "lat": 19.0434, "lon": 72.8634, "zone": "Zone-B", "type": "junction"},
    {"name": "Kurla LBS Marg Junction", "lat": 19.0726, "lon": 72.8794, "zone": "Zone-B", "type": "junction"},
    {"name": "Churchgate Station", "lat": 18.9322, "lon": 72.8264, "zone": "Zone-A", "type": "station"},
    {"name": "Chembur Diamond Garden", "lat": 19.0522, "lon": 72.9005, "zone": "Zone-B", "type": "locality"},
    {"name": "Goregaon East (Oberoi / WEH)", "lat": 19.1663, "lon": 72.8526, "zone": "Zone-A", "type": "locality"},
    {"name": "Malad West (Mindspace / Link Rd)", "lat": 19.1872, "lon": 72.8350, "zone": "Zone-A", "type": "locality"},
    {"name": "Borivali Station West", "lat": 19.2290, "lon": 72.8573, "zone": "Zone-A", "type": "station"},
]


def get_mumbai_graph() -> MumbaiRoadGraph:
    """Returns the cached MumbaiRoadGraph instance (loaded once per process)."""
    global _CACHED_GRAPH
    if _CACHED_GRAPH is None:
        with _GRAPH_LOCK:
            if _CACHED_GRAPH is None:
                _CACHED_GRAPH = MumbaiRoadGraph(DEFAULT_GRAPHML_PATH)
    return _CACHED_GRAPH


def search_mumbai_places(
    query: str,
    limit: int = 10,
    sensor_nodes: Optional[List[Dict[str, Any]]] = None,
    use_nominatim: bool = False,
) -> List[Dict[str, Any]]:
    """Searches Mumbai locations within MUMBAI_BBOX with 5-minute caching."""
    q = (query or "").strip()
    if not q:
        return []

    q_lower = q.lower()
    cache_key = (q_lower, limit)
    now = time.time()

    with _SEARCH_CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return list(cached[1])

    candidates: List[Dict[str, Any]] = []
    seen_names = set()

    def _add_candidate(name: str, lat: float, lon: float, source: str, extra: str = ""):
        if not is_in_mumbai_bbox(lat, lon):
            return
        key = name.strip().lower()
        if key in seen_names:
            return
        seen_names.add(key)
        candidates.append({
            "name": name,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "source": source,
            "zone": extra,
        })

    for place in MUMBAI_PLACES_DIRECTORY:
        if q_lower in place["name"].lower():
            _add_candidate(place["name"], float(place["lat"]), float(place["lon"]), "mumbai_directory", place.get("zone", ""))

    graph = get_mumbai_graph()
    for node in graph.nodes.values():
        if q_lower in node["name"].lower() or q_lower in node["id"].lower():
            _add_candidate(node["name"], float(node["lat"]), float(node["lon"]), "mumbai_graph", node.get("zone", ""))

    if sensor_nodes:
        for sn in sensor_nodes:
            lane = str(sn.get("lane", ""))
            nid = str(sn.get("node_id", ""))
            if q_lower in lane.lower() or q_lower in nid.lower():
                _add_candidate(f"{lane} ({nid})", float(sn.get("lat", 0.0)), float(sn.get("lon", 0.0)), "sensor_node", sn.get("zone", ""))

    if use_nominatim and len(candidates) < limit:
        try:
            params = urllib.parse.urlencode({
                "q": q,
                "format": "json",
                "limit": limit,
                "viewbox": f"{MUMBAI_BBOX['min_lon']},{MUMBAI_BBOX['max_lat']},{MUMBAI_BBOX['max_lon']},{MUMBAI_BBOX['min_lat']}",
                "bounded": 1,
            })
            req = urllib.request.Request(
                f"https://nominatim.openstreetmap.org/search?{params}",
                headers={"User-Agent": "NagarKavach/1.0"},
            )
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
                for row in rows:
                    lat = float(row.get("lat", 0.0))
                    lon = float(row.get("lon", 0.0))
                    if is_in_mumbai_bbox(lat, lon):
                        _add_candidate(row.get("display_name", q), lat, lon, "osm_nominatim")
        except Exception:
            pass

    results = [r for r in candidates if is_in_mumbai_bbox(r["lat"], r["lon"])][:limit]

    with _SEARCH_CACHE_LOCK:
        _SEARCH_CACHE[cache_key] = (now + _SEARCH_CACHE_TTL_SEC, list(results))

    return results
