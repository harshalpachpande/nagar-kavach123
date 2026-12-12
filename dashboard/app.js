/**
 * NagarKavach — Web Application Client Logic
 * Strict CSP-compliant (no inline event handlers, script-src 'self')
 */

const API_BASE = window.location.protocol.startsWith("http")
  ? window.location.origin
  : "http://localhost:8000";
const MAPTILER_KEY = "5Z2Gj8mHSqU2gJyKYun4";

// Mumbai Metropolitan Center
const CAMPUS_COORDS = [19.1680, 72.9450];
const DEFAULT_ZOOM = 12;

let mapRoutes = null;
let mapGrid = null;
let currentTileLayerName = "maptiler_dark";

const TILE_CONFIGS = {
  maptiler_dark: {
    name: "MapTiler Dark",
    url: `https://api.maptiler.com/maps/dataviz-dark/256/{z}/{x}/{y}.png?key=${MAPTILER_KEY}`,
    options: { maxZoom: 19, tileSize: 256, attribution: "&copy; MapTiler &copy; OpenStreetMap" }
  },
  maptiler_streets: {
    name: "MapTiler Streets",
    url: `https://api.maptiler.com/maps/streets-v2/256/{z}/{x}/{y}.png?key=${MAPTILER_KEY}`,
    options: { maxZoom: 19, tileSize: 256, attribution: "&copy; MapTiler &copy; OpenStreetMap" }
  },
  osm: {
    name: "OpenStreetMap Standard",
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    options: { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" }
  }
};

let polylineSafe = null;
let polylineDirect = null;
let markerOrigin = null;
let markerDest = null;
let markerModeBadge = null;

let nodeMarkersRoutes = {};
let nodeMarkersGrid = {};
let zonePolygonsRoutes = {};
let zonePolygonsGrid = {};

let currentNodes = [];
let currentLatest = {};
let currentZones = [];
let currentTickets = [];
let currentSensorFilter = "all";
let activePage = "routes";
let travelMode = "walk";
let mapPickMode = null;
let lastModalProofHash = "";

let routePoints = {
  start: { lat: 19.1860, lng: 72.9759, label: "Thane Railway Station (West)" },
  end: { lat: 19.1245, lng: 72.9050, label: "IIT Bombay Main Gate (JVLR), Powai" }
};

const METRO_LANDMARKS = [
  { name: "Thane Railway Station (West)", lat: 19.1860, lng: 72.9759, zone: "Zone-D" },
  { name: "Teen Hath Naka, Thane", lat: 19.1895, lng: 72.9635, zone: "Zone-D" },
  { name: "Majiwada Junction, Thane", lat: 19.2183, lng: 72.9781, zone: "Zone-D" },
  { name: "Viviana Mall / Ghodbunder, Thane", lat: 19.2085, lng: 72.9715, zone: "Zone-D" },
  { name: "Mulund West Railway Station", lat: 19.1726, lng: 72.9565, zone: "Zone-C" },
  { name: "Mulund Check Naka (EEH)", lat: 19.1745, lng: 72.9620, zone: "Zone-C" },
  { name: "Bhandup Railway Station (West)", lat: 19.1450, lng: 72.9370, zone: "Zone-C" },
  { name: "Kanjurmarg Railway Station (West)", lat: 19.1307, lng: 72.9298, zone: "Zone-B" },
  { name: "Vikhroli Railway Station (West)", lat: 19.1110, lng: 72.9290, zone: "Zone-B" },
  { name: "Powai - Hiranandani Gardens", lat: 19.1189, lng: 72.9124, zone: "Zone-A" },
  { name: "IIT Bombay Main Gate (JVLR), Powai", lat: 19.1245, lng: 72.9050, zone: "Zone-A" },
  { name: "Powai Lake Promenade", lat: 19.1275, lng: 72.9155, zone: "Zone-A" },
  { name: "Ghatkopar Railway & Metro Station", lat: 19.0863, lng: 72.9081, zone: "Zone-B" },
  { name: "Andheri East Railway & Metro Station", lat: 19.1197, lng: 72.8464, zone: "Zone-A" },
  { name: "BKC (Bandra Kurla Complex)", lat: 19.0664, lng: 72.8687, zone: "Zone-B" }
];

const CAMPUS_ZONES = {
  "Zone-A": {
    name: "Zone-A (Powai & Hiranandani)",
    coords: [[19.1120, 72.8980], [19.1120, 72.9220], [19.1380, 72.9220], [19.1380, 72.8980]]
  },
  "Zone-B": {
    name: "Zone-B (Kanjurmarg & Vikhroli Corridor)",
    coords: [[19.1050, 72.9200], [19.1050, 72.9420], [19.1360, 72.9420], [19.1360, 72.9200]]
  },
  "Zone-C": {
    name: "Zone-C (Mulund & Bhandup Central)",
    coords: [[19.1380, 72.9300], [19.1380, 72.9650], [19.1780, 72.9650], [19.1780, 72.9300]]
  },
  "Zone-D": {
    name: "Zone-D (Thane City & Majiwada)",
    coords: [[19.1780, 72.9550], [19.1780, 72.9980], [19.2300, 72.9980], [19.2300, 72.9550]]
  }
};

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function createLeafletMap(containerId) {
  const container = document.getElementById(containerId);
  if (!container || typeof L === "undefined") return null;

  const map = L.map(containerId, {
    center: CAMPUS_COORDS,
    zoom: DEFAULT_ZOOM,
    zoomControl: true,
    attributionControl: false
  });

  const cfg = TILE_CONFIGS[currentTileLayerName] || TILE_CONFIGS.maptiler_dark;
  const tileLayer = L.tileLayer(cfg.url, cfg.options).addTo(map);
  tileLayer.on("load", () => updateMapStatusPill(`${cfg.name} Active`));
  tileLayer.on("tileerror", () => {
    if (currentTileLayerName !== "osm") {
      updateMapStatusPill("Switching to OpenStreetMap...");
      setTimeout(() => setTileProvider("osm"), 300);
    }
  });
  map._activeTileLayer = tileLayer;
  return map;
}

function initMaps() {
  if (typeof L === "undefined") {
    setTimeout(initMaps, 100);
    return;
  }

  mapRoutes = createLeafletMap("map-routes");
  if (mapRoutes) {
    mapRoutes.on("click", (e) => handleMapClick(e.latlng));
    for (const [zid, zInfo] of Object.entries(CAMPUS_ZONES)) {
      zonePolygonsRoutes[zid] = L.polygon(zInfo.coords, {
        color: "#38bdf8",
        weight: 1.5,
        fillColor: "#10b981",
        fillOpacity: 0.08,
        dashArray: "3, 3"
      }).addTo(mapRoutes);
    }
  }

  mapGrid = createLeafletMap("map-grid");
  if (mapGrid) {
    for (const [zid, zInfo] of Object.entries(CAMPUS_ZONES)) {
      zonePolygonsGrid[zid] = L.polygon(zInfo.coords, {
        color: "#38bdf8",
        weight: 1.5,
        fillColor: "#10b981",
        fillOpacity: 0.08,
        dashArray: "3, 3"
      }).addTo(mapGrid);
    }
  }

  setTimeout(() => {
    if (mapRoutes) mapRoutes.invalidateSize();
    if (mapGrid) mapGrid.invalidateSize();
  }, 150);

  fetchWebData().then(() => calculateSafeRoute());
  setInterval(fetchWebData, 2000);
  setInterval(updatePendingCountdowns, 1000);
}

function setTileProvider(providerKey) {
  currentTileLayerName = providerKey;
  const cfg = TILE_CONFIGS[providerKey] || TILE_CONFIGS.maptiler_dark;
  [mapRoutes, mapGrid].forEach((m) => {
    if (!m) return;
    if (m._activeTileLayer) m.removeLayer(m._activeTileLayer);
    const newLayer = L.tileLayer(cfg.url, cfg.options).addTo(m);
    newLayer.on("load", () => updateMapStatusPill(`${cfg.name} Active`));
    m._activeTileLayer = newLayer;
  });
  const select = document.getElementById("map-tile-select");
  if (select && select.value !== providerKey) select.value = providerKey;
  updateMapStatusPill(`${cfg.name} Active`);
}

function updateMapStatusPill(text) {
  const el = document.getElementById("map-status-text");
  if (el) el.textContent = text;
}

function switchPage(pageId) {
  activePage = pageId;
  document.querySelectorAll(".nav-item").forEach((el) => el.classList.remove("active"));
  const navBtn = document.getElementById(`nav-${pageId}`);
  if (navBtn) navBtn.classList.add("active");

  document.querySelectorAll(".web-view").forEach((el) => el.classList.remove("active-view"));
  const viewEl = document.getElementById(`view-${pageId}`);
  if (viewEl) viewEl.classList.add("active-view");

  setTimeout(() => {
    if (pageId === "routes" && mapRoutes) {
      mapRoutes.invalidateSize();
    } else if (pageId === "grid" && mapGrid) {
      mapGrid.invalidateSize();
    }
  }, 100);

  if (history.pushState) {
    const targetHash = `#${pageId}`;
    if (window.location.hash !== targetHash) {
      history.pushState(null, "", targetHash);
    }
  }
}

const TRAVEL_MODE_CONFIG = {
  walk: {
    label: "Walk",
    unit: "walk",
    icon: "fa-person-walking",
    pinClass: "mode-walk",
    color: "#10b981",
    weight: 5.5
  },
  bike: {
    label: "Two-Wheeler",
    unit: "ride",
    icon: "fa-bicycle",
    pinClass: "mode-bike",
    color: "#06b6d4",
    weight: 5.5
  },
  emergency: {
    label: "Emergency",
    unit: "transit",
    icon: "fa-truck-medical",
    pinClass: "mode-emergency",
    color: "#38bdf8",
    weight: 6.5
  }
};

function getTravelModeConfig(mode) {
  return TRAVEL_MODE_CONFIG[mode] || TRAVEL_MODE_CONFIG.walk;
}

/**
 * Weighted Dijkstra Route Computation via Backend Mumbai GraphML Engine
 */
async function calculateSafeRoute() {
  if (!mapRoutes) return;

  const startLat = routePoints.start.lat;
  const startLng = routePoints.start.lng;
  const endLat = routePoints.end.lat;
  const endLng = routePoints.end.lng;
  const modeCfg = getTravelModeConfig(travelMode);

  if (markerOrigin) mapRoutes.removeLayer(markerOrigin);
  if (markerDest) mapRoutes.removeLayer(markerDest);
  if (markerModeBadge) mapRoutes.removeLayer(markerModeBadge);

  const originIcon = L.divIcon({
    className: "custom-div-icon",
    html: `<div class="custom-pin origin ${modeCfg.pinClass}" title="Start (${modeCfg.label})"><i class="fa-solid ${modeCfg.icon}"></i></div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15]
  });
  markerOrigin = L.marker([startLat, startLng], { icon: originIcon, zIndexOffset: 1000 }).addTo(mapRoutes);
  markerOrigin.bindPopup(`<b>Start (${escapeHtml(modeCfg.label)}):</b><br>${escapeHtml(routePoints.start.label)}`);

  const destIcon = L.divIcon({
    className: "custom-div-icon",
    html: `<div class="custom-pin destination" title="Destination"><i class="fa-solid fa-flag-checkered"></i></div>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14]
  });
  markerDest = L.marker([endLat, endLng], { icon: destIcon, zIndexOffset: 1000 }).addTo(mapRoutes);
  markerDest.bindPopup(`<b>Destination:</b><br>${escapeHtml(routePoints.end.label)}`);

  try {
    const res = await fetch(`${API_BASE}/routes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        start_lat: startLat,
        start_lon: startLng,
        dest_lat: endLat,
        dest_lon: endLng,
        travel_mode: travelMode
      })
    });
    const data = await res.json();
    drawBackendRoutes(data);
  } catch (err) {
    console.warn("[ROUTING] Backend route notice:", err);
  }
}

function drawBackendRoutes(data) {
  if (!mapRoutes || !data) return;

  const shortest = data.shortest_route;
  const safest = data.safest_route;
  const modeCfg = getTravelModeConfig(safest?.travel_mode || travelMode);

  if (polylineDirect) mapRoutes.removeLayer(polylineDirect);
  if (polylineSafe) mapRoutes.removeLayer(polylineSafe);
  if (markerModeBadge) mapRoutes.removeLayer(markerModeBadge);

  const directPts = (shortest?.coordinates || []).map((pt) => [pt[1], pt[0]]);
  const safePts = (safest?.coordinates || []).map((pt) => [pt[1], pt[0]]);

  if (directPts.length > 1) {
    polylineDirect = L.polyline(directPts, {
      color: "#f59e0b",
      weight: 4,
      opacity: 0.8,
      dashArray: "6, 6"
    }).addTo(mapRoutes);
  }

  if (safePts.length > 1) {
    polylineSafe = L.polyline(safePts, {
      color: modeCfg.color,
      weight: modeCfg.weight,
      opacity: 0.95
    }).addTo(mapRoutes);

    const midPt = safePts[Math.floor(safePts.length / 2)];
    const midIcon = L.divIcon({
      className: "custom-div-icon",
      html: `<div class="custom-pin route-mode-badge ${modeCfg.pinClass}" title="${modeCfg.label} Route"><i class="fa-solid ${modeCfg.icon}"></i></div>`,
      iconSize: [32, 32],
      iconAnchor: [16, 16]
    });
    markerModeBadge = L.marker(midPt, { icon: midIcon, zIndexOffset: 1000 }).addTo(mapRoutes);
    markerModeBadge.bindPopup(`<b>${escapeHtml(modeCfg.label)} Corridor</b><br>${(safest.distance_m / 1000).toFixed(2)} km · ${safest.estimated_minutes} min`);
  }

  const legendStrip = document.getElementById("legend-safe-strip");
  const legendIcon = document.getElementById("legend-safe-icon");
  const legendText = document.getElementById("legend-safe-text");
  if (legendStrip) legendStrip.style.background = modeCfg.color;
  if (legendIcon) {
    legendIcon.className = `fa-solid ${modeCfg.icon}`;
    legendIcon.style.color = modeCfg.color;
  }
  if (legendText) legendText.textContent = `Safest ${modeCfg.label} Route`;

  const allPts = safePts.concat(directPts);
  if (allPts.length > 0) {
    try {
      mapRoutes.fitBounds(L.latLngBounds(allPts), { padding: [45, 45], maxZoom: 15 });
    } catch (_) {}
  }

  renderRouteCards(data);
  updateRouteAdvisory(safest);
}

function updateRouteAdvisory(safest) {
  const el = document.getElementById("route-advisory-text");
  if (!el || !safest) return;
  const avoided = safest.avoided_hazards || [];
  if (avoided.length > 0) {
    el.innerHTML = `<b>Dijkstra Detour Active:</b> Rerouted around ${avoided.map(escapeHtml).join(", ")}.`;
  } else {
    el.textContent = "All monitored Mumbai road corridors currently clear. Block any drain in Sensor Grid or report flooding to trigger an automatic Dijkstra detour.";
  }
}

function renderRouteCards(data) {
  const container = document.getElementById("route-comparison-box");
  if (!container) return;

  const shortest = data.shortest_route || { distance_m: 0, estimated_minutes: 0, hazard_score: 0, roads: [] };
  const safest = data.safest_route || { distance_m: 0, estimated_minutes: 0, hazard_score: 0, roads: [], avoided_hazards: [] };
  const modeCfg = getTravelModeConfig(safest.travel_mode || travelMode);

  const avoidedCount = (safest.avoided_hazards || []).length;
  const safeRoads = (safest.roads || []).slice(0, 3).map(escapeHtml).join(" → ");
  const shortRoads = (shortest.roads || []).slice(0, 3).map(escapeHtml).join(" → ");

  container.innerHTML = `
    <div class="route-card-web selected-safe" data-focus-route="safe">
      <div class="route-top-row">
        <span class="route-title"><i class="fa-solid ${modeCfg.icon}" style="color:${modeCfg.color};"></i> ${escapeHtml(safest.name)}</span>
        <span class="hazard-pill safe">Hazard: ${safest.hazard_score}</span>
      </div>
      <div class="route-stats-row">
        <span><b>${(safest.distance_m / 1000).toFixed(2)} km</b></span>
        <span>${safest.estimated_minutes} min ${modeCfg.unit}</span>
        <span style="color:${modeCfg.color};"><i class="fa-solid fa-check"></i> ${avoidedCount} Hazard(s) Avoided</span>
      </div>
      <div class="route-explanation">
        ${safeRoads ? `Via: ${safeRoads}` : "Weighted Dijkstra path minimizing flood &amp; outage risk."}
      </div>
    </div>

    <div class="route-card-web" data-focus-route="direct">
      <div class="route-top-row">
        <span class="route-title"><i class="fa-solid fa-bolt text-warn"></i> ${escapeHtml(shortest.name)}</span>
        <span class="hazard-pill risk">Hazard: ${shortest.hazard_score}</span>
      </div>
      <div class="route-stats-row">
        <span><b>${(shortest.distance_m / 1000).toFixed(2)} km</b></span>
        <span>${shortest.estimated_minutes} min ${modeCfg.unit}</span>
        <span style="color:#f59e0b;"><i class="fa-solid fa-road"></i> Min Distance</span>
      </div>
      <div class="route-explanation">
        ${shortRoads ? `Via: ${shortRoads}` : "Shortest physical road path with low hazard penalty."}
      </div>
    </div>
  `;
}

function focusRoute(type) {
  if (!polylineSafe || !polylineDirect) return;
  const modeCfg = getTravelModeConfig(travelMode);
  if (type === "safe") {
    polylineSafe.setStyle({ color: modeCfg.color, weight: modeCfg.weight + 0.5, opacity: 1.0 });
    polylineDirect.setStyle({ color: "#64748b", weight: 2, opacity: 0.35 });
  } else {
    polylineDirect.setStyle({ color: "#f59e0b", weight: 5, opacity: 1.0 });
    polylineSafe.setStyle({ color: "#64748b", weight: 2, opacity: 0.35 });
  }
}

/**
 * Debounced (300ms) Mumbai-Bounded Search (GET /search?q=...&limit=10)
 */
function wireMumbaiSearch(inputId, dropdownId, pointKey) {
  const input = document.getElementById(inputId);
  const dropdown = document.getElementById(dropdownId);
  if (!input || !dropdown) return;

  let debounceTimer = null;

  input.addEventListener("input", () => {
    const q = input.value.trim();
    clearTimeout(debounceTimer);
    if (!q) {
      dropdown.classList.add("hidden");
      dropdown.innerHTML = "";
      return;
    }
    debounceTimer = setTimeout(async () => {
      try {
        const res = await fetch(`${API_BASE}/search?q=${encodeURIComponent(q)}&limit=10`);
        const data = await res.json();
        const items = data.results || [];
        if (items.length === 0) {
          dropdown.innerHTML = `<div class="search-empty">${escapeHtml(data.message || "No results in Mumbai")}</div>`;
          dropdown.classList.remove("hidden");
          return;
        }
        dropdown.innerHTML = items.map((item, idx) => `
          <div class="search-dropdown-item" data-search-idx="${idx}">
            <span>${escapeHtml(item.name)}</span>
            <span class="search-dropdown-meta">${escapeHtml(item.zone || item.source || "Mumbai")}</span>
          </div>
        `).join("");
        dropdown._items = items;
        dropdown.classList.remove("hidden");
      } catch (err) {
        console.warn("Search error:", err);
      }
    }, 300);
  });

  dropdown.addEventListener("click", (e) => {
    const row = e.target.closest("[data-search-idx]");
    if (!row || !dropdown._items) return;
    const item = dropdown._items[Number(row.dataset.searchIdx)];
    if (!item) return;
    input.value = item.name;
    routePoints[pointKey] = { lat: Number(item.lat), lng: Number(item.lon), label: item.name };
    dropdown.classList.add("hidden");
    calculateSafeRoute();
  });

  document.addEventListener("click", (e) => {
    if (!input.contains(e.target) && !dropdown.contains(e.target)) {
      dropdown.classList.add("hidden");
    }
  });
}

function getHaversineDistance(lat1, lon1, lat2, lon2) {
  const R = 6371e3;
  const phi1 = (lat1 * Math.PI) / 180;
  const phi2 = (lat2 * Math.PI) / 180;
  const deltaPhi = ((lat2 - lat1) * Math.PI) / 180;
  const deltaLambda = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(deltaPhi / 2) * Math.sin(deltaPhi / 2) +
    Math.cos(phi1) * Math.cos(phi2) * Math.sin(deltaLambda / 2) * Math.sin(deltaLambda / 2);
  return Math.round(R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a)));
}

function findNearestLandmark(lat, lng) {
  let nearest = null;
  let minD = Infinity;
  for (const lm of METRO_LANDMARKS) {
    const d = getHaversineDistance(lat, lng, lm.lat, lm.lng);
    if (d < minD) {
      minD = d;
      nearest = lm;
    }
  }
  return nearest && minD < 400 ? nearest.name : `Location (${lat.toFixed(4)}, ${lng.toFixed(4)})`;
}

function enableMapPick(mode) {
  mapPickMode = mode;
  const mapEl = document.getElementById("map-routes");
  if (mapEl) mapEl.style.cursor = "crosshair";
}

function handleMapClick(latlng) {
  if (!mapPickMode) return;
  const { lat, lng } = latlng;
  const label = findNearestLandmark(lat, lng);
  routePoints[mapPickMode] = { lat, lng, label };
  const input = document.getElementById(mapPickMode === "start" ? "route-start-input" : "route-end-input");
  if (input) input.value = label;
  mapPickMode = null;
  const mapEl = document.getElementById("map-routes");
  if (mapEl) mapEl.style.cursor = "";
  calculateSafeRoute();
}

function applyPreset(startQuery, endQuery) {
  const pStart = METRO_LANDMARKS.find((l) => l.name.toLowerCase().includes(startQuery.toLowerCase())) || METRO_LANDMARKS[0];
  const pEnd = METRO_LANDMARKS.find((l) => l.name.toLowerCase().includes(endQuery.toLowerCase())) || METRO_LANDMARKS[10];
  routePoints.start = { lat: pStart.lat, lng: pStart.lng, label: pStart.name };
  routePoints.end = { lat: pEnd.lat, lng: pEnd.lng, label: pEnd.name };

  const startInput = document.getElementById("route-start-input");
  const endInput = document.getElementById("route-end-input");
  if (startInput) startInput.value = pStart.name;
  if (endInput) endInput.value = pEnd.name;
  calculateSafeRoute();
}

let isFetchingWebData = false;

/**
 * Live Polling Engine (2s interval for responsive Pending Audit countdowns)
 */
async function fetchWebData() {
  if (isFetchingWebData) return;
  isFetchingWebData = true;
  try {
    const [nodesRes, latestRes, zonesRes, ticketsRes, impactRes] = await Promise.allSettled([
      fetch(`${API_BASE}/nodes`).then((r) => r.json()),
      fetch(`${API_BASE}/latest`).then((r) => r.json()),
      fetch(`${API_BASE}/zones`).then((r) => r.json()),
      fetch(`${API_BASE}/tickets`).then((r) => r.json()),
      fetch(`${API_BASE}/impact`).then((r) => r.json())
    ]);

    if (nodesRes.status === "fulfilled" && nodesRes.value.nodes) {
      currentNodes = nodesRes.value.nodes;
    }
    if (latestRes.status === "fulfilled" && latestRes.value.latest) {
      currentLatest = latestRes.value.latest;
    }
    if (zonesRes.status === "fulfilled" && zonesRes.value.zones) {
      currentZones = zonesRes.value.zones;
      updateZoneRibbon(currentZones);
      updateAnalyticsTable(currentZones);
    }
    if (ticketsRes.status === "fulfilled" && ticketsRes.value.tickets) {
      currentTickets = ticketsRes.value.tickets;
      updateKanbanBoard(currentTickets);
    }
    if (impactRes.status === "fulfilled") {
      updateKPIs(impactRes.value);
    }

    renderGridSensors(currentSensorFilter);
    updateMapPins();
  } catch (err) {
    console.warn("Backend poll notice:", err);
  } finally {
    isFetchingWebData = false;
  }
}

function updateZoneRibbon(zones) {
  const ribbon = document.getElementById("zone-ribbon");
  if (!ribbon) return;

  const zMap = {};
  zones.forEach((z) => { zMap[z.zone] = z; });

  let htmlStr = "";
  ["Zone-A", "Zone-B", "Zone-C", "Zone-D"].forEach((zid) => {
    const data = zMap[zid] || { score: 0, band: "GREEN", components: {} };
    const score = Number(data.score || 0).toFixed(1);
    const band = data.band || "GREEN";
    const bandColor = band === "RED" ? "#ef4444" : band === "AMBER" ? "#f59e0b" : "#10b981";

    [zonePolygonsRoutes[zid], zonePolygonsGrid[zid]].forEach((poly) => {
      if (poly) {
        poly.setStyle({
          fillColor: bandColor,
          fillOpacity: band === "RED" ? 0.24 : band === "AMBER" ? 0.15 : 0.08
        });
      }
    });

    htmlStr += `
      <div class="zone-pill-card">
        <div>
          <div class="z-name">${zid}</div>
          <span style="font-size:10px; color:${bandColor}; font-weight:600;">${band} BAND</span>
        </div>
        <div class="z-score-val" style="color:${bandColor};">${score}</div>
      </div>
    `;
  });
  ribbon.innerHTML = htmlStr;
}

function updateMapPins() {
  currentNodes.forEach((node) => {
    const nid = node.node_id;
    const reading = currentLatest[nid] || {};
    const lat = parseFloat(node.lat);
    const lng = parseFloat(node.lon);
    if (!lat || !lng) return;

    const isDrain = node.type === "drain";
    const isIssue = reading.status === "BLOCKAGE_RISING" || reading.status === "CRITICAL_OVERFLOW" || reading.status === "OUTAGE";
    const pinClass = isDrain ? (isIssue ? "drain warn" : "drain") : (isIssue ? "light off" : "light");
    const iconTag = isDrain ? (isIssue ? "fa-triangle-exclamation" : "fa-water") : (isIssue ? "fa-bolt-slash" : "fa-lightbulb");

    const buildIcon = () => L.divIcon({
      className: "custom-div-icon",
      html: `<div class="custom-pin ${pinClass}" title="${escapeHtml(nid)}"><i class="fa-solid ${iconTag}"></i></div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13]
    });

    if (mapGrid) {
      if (!nodeMarkersGrid[nid]) {
        const marker = L.marker([lat, lng], { icon: buildIcon() }).addTo(mapGrid);
        marker._lastPinClass = pinClass;
        marker.on("click", () => openDrawer(node, currentLatest[nid] || {}));
        nodeMarkersGrid[nid] = marker;
      } else if (nodeMarkersGrid[nid]._lastPinClass !== pinClass) {
        nodeMarkersGrid[nid].setIcon(buildIcon());
        nodeMarkersGrid[nid]._lastPinClass = pinClass;
      }
    }

    if (mapRoutes) {
      if (!nodeMarkersRoutes[nid]) {
        const marker = L.marker([lat, lng], { icon: buildIcon() }).addTo(mapRoutes);
        marker._lastPinClass = pinClass;
        marker.on("click", () => openDrawer(node, currentLatest[nid] || {}));
        nodeMarkersRoutes[nid] = marker;
      } else if (nodeMarkersRoutes[nid]._lastPinClass !== pinClass) {
        nodeMarkersRoutes[nid].setIcon(buildIcon());
        nodeMarkersRoutes[nid]._lastPinClass = pinClass;
      }
    }
  });
}

function renderGridSensors(filterType = "all") {
  currentSensorFilter = filterType;
  const listEl = document.getElementById("sensor-scroll-list");
  if (!listEl) return;

  const searchVal = (document.getElementById("sensor-search")?.value || "").toLowerCase();
  const filtered = currentNodes.filter((n) => {
    const matchType = filterType === "all" || n.type === filterType;
    const matchSearch = !searchVal || n.node_id.toLowerCase().includes(searchVal) || (n.lane || "").toLowerCase().includes(searchVal);
    return matchType && matchSearch;
  });

  listEl.innerHTML = filtered.map((n) => {
    const reading = currentLatest[n.node_id] || {};
    const status = reading.status || "NORMAL";
    const isWarn = status === "BLOCKAGE_RISING" || status === "CRITICAL_OVERFLOW" || status === "OUTAGE";
    return `
      <div class="sensor-item-row" data-focus-node="${escapeHtml(n.node_id)}">
        <div>
          <b>${escapeHtml(n.node_id)}</b> <span style="color:#64748b;">· ${escapeHtml(n.zone)}</span>
          <div style="font-size:10px; color:#94a3b8;">${escapeHtml(n.lane || "")}</div>
        </div>
        <span class="hazard-pill ${isWarn ? "risk" : "safe"}">${escapeHtml(status)}</span>
      </div>
    `;
  }).join("");
}

function focusSensor(nodeId) {
  const node = currentNodes.find((n) => n.node_id === nodeId);
  if (node && mapGrid) {
    mapGrid.setView([parseFloat(node.lat), parseFloat(node.lon)], 17);
    openDrawer(node, currentLatest[nodeId] || {});
  }
}

/**
 * Kanban Board with Live Pending Audit Countdown + Spinner
 */
function updateKanbanBoard(tickets) {
  const openCol = document.getElementById("cards-open");
  const pendingCol = document.getElementById("cards-pending");
  const fixedCol = document.getElementById("cards-fixed");
  const reopenedCol = document.getElementById("cards-reopened");
  if (!openCol) return;

  const oList = [];
  const pList = [];
  const fList = [];
  const rList = [];

  tickets.forEach((t) => {
    if (t.status === "OPEN") oList.push(t);
    else if (t.status === "PENDING_VERIFICATION") pList.push(t);
    else if (t.status === "VERIFIED_FIXED") fList.push(t);
    else if (t.status === "REOPENED") rList.push(t);
  });

  document.getElementById("stat-total-tck").textContent = tickets.length;
  document.getElementById("stat-verified-tck").textContent = fList.length;
  document.getElementById("stat-fraud-tck").textContent = rList.length;
  document.getElementById("count-col-open").textContent = oList.length;
  document.getElementById("count-col-pending").textContent = pList.length;
  document.getElementById("count-col-fixed").textContent = fList.length;
  document.getElementById("count-col-reopened").textContent = rList.length;

  const nowSec = Math.floor(Date.now() / 1000);

  const cardHtml = (t) => {
    const disp = t.display_id || `TKT-${String(t.ticket_id).slice(0, 8).toUpperCase()}`;
    const due = t.verification_due_at ? Number(t.verification_due_at) : 0;
    const remaining = due > 0 ? Math.max(0, due - nowSec) : 0;

    return `
      <div class="kanban-card">
        <div class="k-top">
          <span>${escapeHtml(t.node_id)}</span>
          <span style="color:#64748b; font-size:10px;">${escapeHtml(disp)}</span>
        </div>
        <div class="k-desc">${escapeHtml(t.summary || t.type)}</div>
        ${t.status === "OPEN" ? `
          <button class="btn btn-sm btn-primary" data-action="close-ticket" data-ticket-id="${escapeHtml(t.ticket_id)}">
            <i class="fa-solid fa-wrench"></i> Mark Fixed
          </button>
        ` : ""}
        ${t.status === "PENDING_VERIFICATION" ? `
          <div class="pending-audit-pill">
            <i class="fa-solid fa-spinner fa-spin"></i>
            <span class="pending-countdown" data-due="${due}">Audit in: ${remaining}s</span>
          </div>
        ` : ""}
        ${t.status === "VERIFIED_FIXED" ? `
          <button class="btn btn-sm btn-outline text-success" data-action="open-evidence" data-ticket-id="${escapeHtml(t.ticket_id)}">
            <i class="fa-solid fa-shield-check"></i> View Certificate
          </button>
        ` : ""}
        ${t.status === "REOPENED" ? `
          <div style="font-size:10px; color:#ef4444; font-weight:600;">
            <i class="fa-solid fa-triangle-exclamation"></i> Rejection: ${escapeHtml(t.rejection_reason || "Sensor check failed")}
          </div>
        ` : ""}
      </div>
    `;
  };

  openCol.innerHTML = oList.map(cardHtml).join("") || '<div style="font-size:11px; color:#64748b; padding:8px;">No open tickets</div>';
  pendingCol.innerHTML = pList.map(cardHtml).join("") || '<div style="font-size:11px; color:#64748b; padding:8px;">No audits pending</div>';
  fixedCol.innerHTML = fList.map(cardHtml).join("") || '<div style="font-size:11px; color:#64748b; padding:8px;">None yet</div>';
  reopenedCol.innerHTML = rList.map(cardHtml).join("") || '<div style="font-size:11px; color:#64748b; padding:8px;">None</div>';
}

function updatePendingCountdowns() {
  const nowSec = Math.floor(Date.now() / 1000);
  document.querySelectorAll(".pending-countdown[data-due]").forEach((el) => {
    const due = Number(el.dataset.due || 0);
    if (!due) return;
    const rem = Math.max(0, due - nowSec);
    el.textContent = rem > 0 ? `Audit in: ${rem}s` : "Verifying sensor...";
  });
}

async function closeTicket(ticketId) {
  try {
    const res = await fetch(`${API_BASE}/tickets/${encodeURIComponent(ticketId)}/close`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ closed_by: "MunicipalContractor" })
    });
    await res.json();
    await fetchWebData();
  } catch (e) {
    console.error("Close ticket error:", e);
  }
}

/**
 * Computed Impact & Simulation Indicators (never hardcoded)
 */
function updateKPIs(data) {
  const simEls = [
    document.getElementById("sim-data-badge"),
    document.getElementById("grid-sim-tag"),
    document.getElementById("proof-sim-tag"),
    document.getElementById("analytics-sim-tag")
  ];
  simEls.forEach((el) => {
    if (!el) return;
    if (data.is_simulated) el.classList.remove("hidden");
    else el.classList.add("hidden");
  });

  const noteEl = document.getElementById("analytics-source-note");
  if (!data.has_data) {
    document.getElementById("kpi-fix-rate").textContent = "No data yet";
    document.getElementById("kpi-flood-hrs").textContent = "0h";
    document.getElementById("kpi-res-time").textContent = "No data yet";
    document.getElementById("kpi-auto-caught").textContent = "0";
    if (noteEl) noteEl.textContent = "No tickets recorded yet (computed_from_tickets).";
    return;
  }

  document.getElementById("kpi-fix-rate").textContent = `${data.verified_fix_rate_pct}%`;
  document.getElementById("kpi-flood-hrs").textContent = `${data.estimated_flood_hours_averted}h`;
  document.getElementById("kpi-res-time").textContent =
    data.avg_resolution_hours > 0 ? `${data.avg_resolution_hours}h` : `${data.avg_response_seconds || 0}s`;
  document.getElementById("kpi-auto-caught").textContent = String(data.outages_caught_automatically);

  if (noteEl) {
    noteEl.textContent = `Computed from ${data.total_tickets} ticket(s) (${data.source}${data.is_simulated ? " · includes simulated data" : ""}).`;
  }
}

function updateAnalyticsTable(zones) {
  const tbody = document.getElementById("zone-analytics-tbody");
  if (!tbody) return;

  tbody.innerHTML = zones.map((z) => {
    const score = Number(z.score || 0).toFixed(1);
    const band = z.band || "GREEN";
    const water = z.components?.water_pct ?? 0;
    const dark = z.components?.dark_pct ?? 0;
    return `
      <tr>
        <td><b>${escapeHtml(z.zone)}</b></td>
        <td>${z.zone === "Zone-B" || z.zone === "Zone-C" ? 4 : 3} drains</td>
        <td>${z.zone === "Zone-A" || z.zone === "Zone-B" ? 3 : 2} streetlights</td>
        <td>${water}%</td>
        <td>${dark}%</td>
        <td><b>${score}</b></td>
        <td><span class="hazard-pill ${band === "RED" ? "risk" : "safe"}">${escapeHtml(band)}</span></td>
      </tr>
    `;
  }).join("");
}

/**
 * Public Proof-of-Fix HMAC Chain Verification (/verify)
 */
async function verifyProofHash(rawInput) {
  const hash = extractHashFromInput(rawInput);
  const inputEl = document.getElementById("verify-hash-input");
  const box = document.getElementById("verify-result-box");
  if (inputEl && hash) inputEl.value = hash;
  if (!box) return;

  if (!hash) {
    box.innerHTML = `<div class="verify-placeholder">Please paste a valid proof_hash to verify.</div>`;
    return;
  }

  try {
    const res = await fetch(`${API_BASE}/verify/${encodeURIComponent(hash)}`);
    const data = await res.json();

    if (data.valid) {
      box.innerHTML = `
        <div class="verify-result valid">
          <div class="verify-banner text-success">
            <i class="fa-solid fa-circle-check"></i> VALID — Proof &amp; HMAC Chain Intact
          </div>
          <div style="font-size:0.8rem; color:#cbd5e1;">${escapeHtml(data.reason)}</div>
          <div class="verify-meta-grid">
            <div class="verify-meta-item"><span class="lbl">Ticket</span><b>${escapeHtml(data.display_id || data.ticket_id)}</b></div>
            <div class="verify-meta-item"><span class="lbl">Node</span><b>${escapeHtml(data.node_id)}</b></div>
            <div class="verify-meta-item"><span class="lbl">Verified At</span><b>${new Date((data.timestamp || 0) * 1000).toLocaleString()}</b></div>
            <div class="verify-meta-item"><span class="lbl">Evidence Bundle</span><a href="${escapeHtml(data.evidence_url)}" target="_blank" rel="noopener">View Signed Evidence JSON</a></div>
            <div class="verify-meta-item"><span class="lbl">Previous Hash</span><span class="hash-mono">${escapeHtml(data.prev_hash)}</span></div>
            <div class="verify-meta-item"><span class="lbl">Next Hash</span><span class="hash-mono">${escapeHtml(data.next_hash || "LATEST (HEAD)")}</span></div>
          </div>
        </div>
      `;
    } else {
      box.innerHTML = `
        <div class="verify-result invalid">
          <div class="verify-banner text-danger">
            <i class="fa-solid fa-circle-xmark"></i> INVALID — Chain Broken or Tampered
          </div>
          <div style="font-size:0.82rem; color:#fecaca;">${escapeHtml(data.reason || "Verification failed")}</div>
          <div class="verify-meta-grid">
            <div class="verify-meta-item"><span class="lbl">Checked Hash</span><span class="hash-mono">${escapeHtml(hash)}</span></div>
            <div class="verify-meta-item"><span class="lbl">Previous Hash</span><span class="hash-mono">${escapeHtml(data.prev_hash || "N/A")}</span></div>
          </div>
        </div>
      `;
    }
  } catch (err) {
    box.innerHTML = `<div class="verify-result invalid">Verification request failed: ${escapeHtml(err.message)}</div>`;
  }
}

function extractHashFromInput(raw) {
  const txt = String(raw || "").trim();
  const match = txt.match(/[?&]hash=([0-9a-fA-F]{64})/);
  if (match) return match[1];
  return txt;
}

async function handleQrImageUpload(file) {
  if (!file) return;
  if (!("BarcodeDetector" in window)) {
    alert("QR image scanning requires a browser with BarcodeDetector support. Please paste the proof hash directly.");
    return;
  }
  try {
    const detector = new window.BarcodeDetector({ formats: ["qr_code"] });
    const bitmap = await createImageBitmap(file);
    const codes = await detector.detect(bitmap);
    if (codes.length > 0 && codes[0].rawValue) {
      verifyProofHash(codes[0].rawValue);
    } else {
      alert("No QR code detected in the selected image.");
    }
  } catch (err) {
    console.warn("QR decode error:", err);
  }
}

/**
 * Citizen Report Handlers
 */
async function handleCitizenFormSubmit(e) {
  e.preventDefault();
  const type = document.getElementById("citizen-input-type").value;
  const loc = document.getElementById("citizen-input-loc").value;
  const desc = document.getElementById("citizen-input-desc").value;

  const matchedLm = METRO_LANDMARKS.find((l) => l.name.toLowerCase().includes(loc.toLowerCase().trim()));
  try {
    await fetch(`${API_BASE}/tickets`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        node_id: "CITIZEN-WEB",
        type,
        summary: `${loc}: ${desc}`,
        priority: "HIGH",
        lat: matchedLm?.lat,
        lon: matchedLm?.lng
      })
    });
    document.getElementById("citizen-input-loc").value = "";
    document.getElementById("citizen-input-desc").value = "";
    await fetchWebData();
    calculateSafeRoute();
    switchPage("proof");
  } catch (err) {
    console.error("Report submit error:", err);
  }
}

function openCitizenModal() {
  document.getElementById("citizen-modal").classList.remove("hidden");
}
function closeCitizenModal() {
  document.getElementById("citizen-modal").classList.add("hidden");
}

async function submitModalReport() {
  const type = document.getElementById("modal-report-type").value;
  const loc = document.getElementById("modal-report-loc").value;
  const desc = document.getElementById("modal-report-desc").value;

  const matchedLm = METRO_LANDMARKS.find((l) => l.name.toLowerCase().includes(loc.toLowerCase().trim()));
  try {
    await fetch(`${API_BASE}/tickets`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        node_id: "CITIZEN-MODAL",
        type,
        summary: `${loc}: ${desc}`,
        priority: "HIGH",
        lat: matchedLm?.lat,
        lon: matchedLm?.lng
      })
    });
    closeCitizenModal();
    await fetchWebData();
    calculateSafeRoute();
  } catch (err) {
    console.error("Modal report error:", err);
  }
}

async function openEvidenceModal(ticketId) {
  const t = currentTickets.find((x) => x.ticket_id === ticketId);
  const modal = document.getElementById("evidence-modal");
  const pre = document.getElementById("evidence-json-viewer");
  const qrImg = document.getElementById("evidence-qr-img");

  lastModalProofHash = t?.proof_hash || "";
  if (qrImg && lastModalProofHash) {
    qrImg.src = `${API_BASE}/qr/${encodeURIComponent(lastModalProofHash)}`;
  }

  try {
    const res = await fetch(`${API_BASE}/evidence/${encodeURIComponent(ticketId)}`);
    if (res.ok) {
      const bundle = await res.json();
      pre.textContent = JSON.stringify(bundle, null, 2);
      if (bundle.proof_hash) {
        lastModalProofHash = bundle.proof_hash;
        if (qrImg) qrImg.src = `${API_BASE}/qr/${encodeURIComponent(bundle.proof_hash)}`;
      }
    } else {
      pre.textContent = JSON.stringify(t || { ticket_id: ticketId }, null, 2);
    }
  } catch (_) {
    pre.textContent = JSON.stringify(t || { ticket_id: ticketId }, null, 2);
  }

  modal.classList.remove("hidden");
}

function closeEvidenceModal() {
  document.getElementById("evidence-modal").classList.add("hidden");
}

function openDrawer(node, reading) {
  const drawer = document.getElementById("telemetry-drawer");
  document.getElementById("drawer-node-type").textContent = node.type.toUpperCase();
  document.getElementById("drawer-node-id").textContent = node.node_id;

  let htmlStr = `
    <div class="drawer-metric"><span class="lbl">Lane</span><span class="val">${escapeHtml(node.lane || "")}</span></div>
    <div class="drawer-metric"><span class="lbl">Zone</span><span class="val">${escapeHtml(node.zone)}</span></div>
  `;
  if (node.type === "drain") {
    htmlStr += `
      <div class="drawer-metric"><span class="lbl">Water Level</span><span class="val" style="color:#38bdf8; font-size:13px;">${reading.water_cm ?? node.baseline_cm} cm</span></div>
      <div class="drawer-metric"><span class="lbl">Baseline</span><span class="val">${node.baseline_cm} cm</span></div>
      <div class="drawer-metric"><span class="lbl">Warning Threshold</span><span class="val">${node.warning_cm} cm</span></div>
    `;
  } else {
    htmlStr += `
      <div class="drawer-metric"><span class="lbl">Lux Level</span><span class="val" style="color:#eab308; font-size:13px;">${reading.lux ?? 65.0} lx</span></div>
      <div class="drawer-metric"><span class="lbl">Lamp State</span><span class="val">${reading.lamp_on ? "Active" : "Off"}</span></div>
    `;
  }
  document.getElementById("drawer-content").innerHTML = htmlStr;
  drawer.classList.remove("hidden");
}

function closeDrawer() {
  document.getElementById("telemetry-drawer").classList.add("hidden");
}

async function triggerScenario(node, zone, scenario) {
  try {
    await fetch(`${API_BASE}/scenario`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ node, zone, scenario })
    });
    await fetchWebData();
    calculateSafeRoute();
  } catch (e) {
    console.error("Scenario error:", e);
  }
}

function setAppRole(role) {
  const adminBox = document.getElementById("admin-simulator-box");
  if (!adminBox) return;
  if (role === "admin" || role === "engineer") adminBox.classList.remove("hidden");
  else adminBox.classList.add("hidden");
}

function recenterMap() {
  if (mapRoutes) mapRoutes.setView(CAMPUS_COORDS, DEFAULT_ZOOM);
}

function toggleZonesLayer() {
  const btn = document.getElementById("btn-toggle-zones");
  if (!btn || !mapRoutes || !zonePolygonsRoutes["Zone-A"]) return;
  btn.classList.toggle("active");
  const isVisible = mapRoutes.hasLayer(zonePolygonsRoutes["Zone-A"]);
  for (const poly of Object.values(zonePolygonsRoutes)) {
    if (isVisible) mapRoutes.removeLayer(poly);
    else mapRoutes.addLayer(poly);
  }
}

function bindUIEvents() {
  document.querySelectorAll(".nav-item[data-page]").forEach((btn) => {
    btn.addEventListener("click", () => switchPage(btn.dataset.page));
  });

  const roleSelect = document.getElementById("role-select");
  if (roleSelect) roleSelect.addEventListener("change", (e) => setAppRole(e.target.value));

  document.getElementById("btn-open-report-modal")?.addEventListener("click", openCitizenModal);
  document.getElementById("btn-close-citizen-modal")?.addEventListener("click", closeCitizenModal);
  document.getElementById("btn-cancel-citizen-modal")?.addEventListener("click", closeCitizenModal);
  document.getElementById("btn-submit-citizen-modal")?.addEventListener("click", submitModalReport);

  document.querySelectorAll(".mode-btn[data-travel-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      travelMode = btn.dataset.travelMode;
      document.querySelectorAll(".travel-modes .mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      calculateSafeRoute();
    });
  });

  wireMumbaiSearch("route-start-input", "start-search-dropdown", "start");
  wireMumbaiSearch("route-end-input", "end-search-dropdown", "end");

  document.getElementById("btn-pick-start")?.addEventListener("click", () => enableMapPick("start"));
  document.getElementById("btn-pick-end")?.addEventListener("click", () => enableMapPick("end"));
  document.getElementById("btn-compute-route")?.addEventListener("click", calculateSafeRoute);

  document.querySelectorAll(".preset-chip[data-preset-start]").forEach((chip) => {
    chip.addEventListener("click", () => applyPreset(chip.dataset.presetStart, chip.dataset.presetEnd));
  });

  document.getElementById("route-comparison-box")?.addEventListener("click", (e) => {
    const card = e.target.closest("[data-focus-route]");
    if (card) focusRoute(card.dataset.focusRoute);
  });

  document.getElementById("btn-recenter-map")?.addEventListener("click", recenterMap);
  document.getElementById("btn-toggle-zones")?.addEventListener("click", toggleZonesLayer);
  document.getElementById("map-tile-select")?.addEventListener("change", (e) => setTileProvider(e.target.value));

  document.getElementById("sensor-search")?.addEventListener("input", () => renderGridSensors(currentSensorFilter));
  document.querySelectorAll(".type-toggles .filter-pill[data-sensor-filter]").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll(".type-toggles .filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      renderGridSensors(pill.dataset.sensorFilter);
    });
  });

  document.getElementById("sensor-scroll-list")?.addEventListener("click", (e) => {
    const row = e.target.closest("[data-focus-node]");
    if (row) focusSensor(row.dataset.focusNode);
  });

  document.querySelectorAll("[data-scenario]").forEach((btn) => {
    btn.addEventListener("click", () => {
      triggerScenario(btn.dataset.scenarioNode || null, btn.dataset.scenarioZone || null, btn.dataset.scenario);
    });
  });

  document.getElementById("cards-open")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-action='close-ticket']");
    if (btn) closeTicket(btn.dataset.ticketId);
  });
  document.getElementById("cards-fixed")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-action='open-evidence']");
    if (btn) openEvidenceModal(btn.dataset.ticketId);
  });

  document.getElementById("btn-verify-hash")?.addEventListener("click", () => {
    verifyProofHash(document.getElementById("verify-hash-input")?.value || "");
  });
  document.getElementById("verify-hash-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") verifyProofHash(e.target.value);
  });
  document.getElementById("verify-qr-file")?.addEventListener("change", (e) => {
    if (e.target.files?.[0]) handleQrImageUpload(e.target.files[0]);
  });
  document.getElementById("btn-verify-from-modal")?.addEventListener("click", () => {
    closeEvidenceModal();
    switchPage("verify");
    if (lastModalProofHash) verifyProofHash(lastModalProofHash);
  });

  document.getElementById("citizen-report-form")?.addEventListener("submit", handleCitizenFormSubmit);
  document.getElementById("btn-close-drawer")?.addEventListener("click", closeDrawer);
  document.getElementById("btn-close-evidence")?.addEventListener("click", closeEvidenceModal);
  document.getElementById("btn-close-evidence-footer")?.addEventListener("click", closeEvidenceModal);

  document.getElementById("footer-verify-link")?.addEventListener("click", (e) => {
    e.preventDefault();
    switchPage("verify");
  });
  document.getElementById("footer-citizen-link")?.addEventListener("click", (e) => {
    e.preventDefault();
    switchPage("citizen");
  });
}

window.addEventListener("DOMContentLoaded", () => {
  bindUIEvents();
  initMaps();

  const path = window.location.pathname || "";
  const params = new URLSearchParams(window.location.search);
  const hash = window.location.hash.replace("#", "");
  if (path.startsWith("/verify") || hash === "verify") {
    switchPage("verify");
    const qHash = params.get("hash");
    if (qHash) verifyProofHash(qHash);
  } else if (["routes", "grid", "proof", "verify", "citizen", "analytics"].includes(hash)) {
    switchPage(hash);
  }
});
