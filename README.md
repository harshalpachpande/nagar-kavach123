# NagarKavach (नगर कवच)

> **Autonomous Stormwater Resilience, Streetlight Audit, and Cryptographic Proof-of-Fix Civic Platform**  
> **Region:** `ap-south-1` (Mumbai) | **Prefix:** `nagarkavach` | **AWS Free-Tier / Budget:** < ₹500/mo

[![Interactive Map](https://img.shields.io/badge/Map-Leaflet%20%7C%20CartoDB%20%7C%20MapTiler-0f172a.svg?logo=leaflet&logoColor=white)](https://leafletjs.com)
[![AWS ap-south-1](https://img.shields.io/badge/AWS%20Region-ap--south--1%20(Mumbai)-orange.svg)](https://aws.amazon.com)
[![Serverless SAM](https://img.shields.io/badge/Architecture-AWS%20SAM-blue.svg)](https://aws.amazon.com/serverless/sam/)
[![Security Hardened](https://img.shields.io/badge/Security-CSP%20%7C%20HSTS%20%7C%20Sanitized-green.svg)](https://developer.mozilla.org/en-US/docs/Web/HTTP/CSP)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%20%7C%203.14-blue.svg)](https://www.python.org/)

---

## 🏛️ Project Directory Structure

```
nagarkavach/
├── infra/
│   └── template.yaml       # AWS SAM IaC Template (DynamoDB, Lambdas, Step Functions, IoT Rule, API GW)
├── lambdas/
│   ├── common.py           # Shared DB helpers, DynamoDB models & JSON serializer
│   ├── blockage.py         # Hook 1: Rate-of-rise slope analysis & hysteresis alerts
│   ├── score.py            # Hook 2: Night light audits, mosquito risk index & zone hazard scoring
│   ├── proof_of_fix.py     # Hook 3: Step Functions sensor audit engine & SHA-256 S3 evidence
│   └── api.py              # HTTP API Gateway backend (9 REST endpoints)
├── simulator/
│   ├── nodes_config.json   # 25 realistic campus nodes (14 drains, 11 streetlights across 4 zones)
│   ├── provision.py        # Provisions AWS IoT Things, X.509 certs, policies & DynamoDB nodes
│   ├── simulate.py         # Multi-threaded MQTT mTLS simulator with live scenario injection
│   └── certs/              # Local device certificates directory (.gitignored)
├── dashboard/
│   ├── index.html          # Responsive civic command center UI with Leaflet & /verify view
│   ├── style.css           # Modern dark-theme styling
│   └── app.js              # Strict CSP-compliant client, 2s polling, countdowns & search
├── data/
│   └── mumbai_graph.graphml # Cached Mumbai road network for Dijkstra routing
├── deploy/
│   ├── nginx.conf          # Production Port 80 -> 127.0.0.1:8000 reverse proxy
│   └── nagarkavach.service # Non-root systemd service unit
├── docs/
│   ├── architecture.md     # Full architectural diagrams, contracts & formulas
│   ├── build_summary.md    # Service selection justifications for Round 1 submission
│   └── demo_script.md      # 3-minute video presentation script
├── simulation_config.json  # Externalized probabilities, wards, and simulation seed
├── .env.example            # Example environment config (PORT=8000, PROOF_SECRET, SIM_SEED)
├── app.py                  # WSGI entrypoint (Vercel / Gunicorn)
├── graph_router.py         # Mumbai GraphML loader, weighted Dijkstra & bounded search
├── local_server.py         # Local dev server (port 8000) & thread-safe simulation engine
├── requirements.txt        # Python package dependencies
├── .gitignore              # Ignores .env, sensitive certs, keys, caches, and logs
└── README.md
```

---

## 🚀 Quick Start (Local vs Production)

- **Local Dev:** `http://localhost:8000` (`PORT=8000` in `.env`)
- **Production (EC2):** `http://<EC2-IP>/` (Port 80 via Nginx reverse proxy → `127.0.0.1:8000`, non-root app)

### Local Setup
```bash
# 1. Navigate to the project directory
cd C:\Users\Harshal\.gemini\antigravity\scratch\nagarkavach

# 2. Configure environment variables (.env is gitignored)
copy .env.example .env
# Generate a strong PROOF_SECRET (e.g., python -c "import secrets; print(secrets.token_hex(32))")

# 3. Start the local server on port 8000
python local_server.py
```

Open your browser to **[http://localhost:8000](http://localhost:8000)** (or **[http://localhost:8000/verify](http://localhost:8000/verify)** for public proof verification).

### EC2 Production Deployment (Port 80 via Nginx)
1. Copy the repository to `/opt/nagarkavach` and create `/opt/nagarkavach/.env` with `PORT=8000` and a generated `PROOF_SECRET` (never stored in code).
2. Install Nginx (`sudo apt install -y nginx`), copy [deploy/nginx.conf](deploy/nginx.conf) to `/etc/nginx/sites-available/nagarkavach`, enable it, and reload Nginx:
   ```bash
   sudo cp deploy/nginx.conf /etc/nginx/sites-available/nagarkavach
   sudo ln -sf /etc/nginx/sites-available/nagarkavach /etc/nginx/sites-enabled/nagarkavach
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t && sudo systemctl reload nginx
   ```
3. Install [deploy/nagarkavach.service](deploy/nagarkavach.service) so the app runs as non-root `www-data` on `127.0.0.1:8000`:
   ```bash
   sudo cp deploy/nagarkavach.service /etc/systemd/system/nagarkavach.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now nagarkavach
   ```
   Access the site at **`http://<EC2-IP>/`** (Port 80, no `:8000` needed).

### What you can test immediately:
1. **Pending Audit Countdown:** Click `Mark Fixed` on an open ticket — it enters **Pending Audit** for 10–30s with a live countdown and spinner, then moves to **Verified Fixed** or **Reopened** via background `threading.Timer`.
2. **Real Mumbai Graph Routing:** Block a drain (e.g., `DR-010`) or submit a flood ticket; Dijkstra (`weight = length * (1 + hazard_penalty)`) automatically detours around the blocked road (`penalty = 999`).
3. **Computed Impact & Simulation Config:** All KPIs on **City Analytics** are computed from ticket records; simulation parameters live in `simulation_config.json` with a `SIMULATED DATA` badge.
4. **Public HMAC Chain Verification (`/verify`):** Paste any `proof_hash` or scan a certificate QR code at `/verify` to verify the entire preceding HMAC-SHA256 chain.
5. **Mumbai-Bounded Search:** Start/Destination inputs query `GET /search?q=...&limit=10` filtered to Mumbai's bounding box (`Lat 18.89..19.32, Lon 72.77..72.99`).

---

## ☁️ AWS Cloud Deployment (Production)

### 1. Provision AWS IoT Core & DynamoDB Nodes
Configure your AWS credentials for `ap-south-1`:
```bash
aws configure --region ap-south-1

# Install requirements
pip install -r requirements.txt

# Provision 25 IoT Things, generate X.509 certs, policies, and populate DynamoDB
python simulator/provision.py --region ap-south-1
```

### 2. Deploy AWS Infrastructure via SAM
```bash
cd infra
sam build
sam deploy --guided \
  --stack-name nagarkavach-stack \
  --region ap-south-1 \
  --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM
```

### 3. Run Real IoT Hardware / Cloud Simulator
```bash
# Runs multi-threaded mTLS simulator publishing to AWS IoT Core
python simulator/simulate.py
```

### 4. Deploy Dashboard to S3 & CloudFront
Upload the contents of `dashboard/` to your public S3 hosting bucket or configure CloudFront distribution with your HTTP API URL.

---

## 📡 REST API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/nodes` | Retrieves all 25 node metadata records (lat, lon, thresholds, lane) |
| `GET` | `/latest` | Retrieves the most recent telemetry reading per node |
| `GET` | `/alerts` | Retrieves active and historical civic hazard alerts |
| `GET` | `/zones` | Retrieves composite zone hazard scores, bands, and breakdowns |
| `GET` | `/tickets` | Retrieves all maintenance tickets across Kanban states |
| `POST` | `/tickets` | Creates a new civic maintenance ticket |
| `POST` | `/tickets/{id}/close` | Marks resolved → enters `PENDING_VERIFICATION` (10–30s timer audit) |
| `POST` | `/scenario` | Injects physical conditions (`blocked`, `rain`, `light_fault`, `fix_real`, `fix_fake`) |
| `POST` | `/routes` | Weighted Dijkstra on cached Mumbai GraphML (`shortest_route` vs `safest_route`) |
| `GET` | `/impact` | Computed impact metrics from tickets (`computed_from_tickets`) |
| `GET` | `/verify/{hash}` | Public HMAC-SHA256 proof & full chain integrity verification |
| `GET` | `/search?q=...&limit=10` | Mumbai-bounded location search (default `10`, max `20`, 5-min cache) |

---

## 🔒 Security & Best Practices
- **Hardened CSP:** `default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'` with explicit tile/font allowlists (no `*` wildcard and no `'unsafe-eval'`).
- **HMAC-SHA256 Chained Proofs:** Proofs are signed using `os.environ["PROOF_SECRET"]` (never stored in code) and chained via `prev_hash`.
- **X.509 Mutual TLS (mTLS):** Every IoT node authenticates with its own private certificate.
- **Least-Privilege Policies:** Devices can only publish to their specific topic `nagarkavach/*/{ThingName}/telemetry`.
- **Secrets & Certs Isolation:** `.env` and device certificates are strictly excluded from version control via `.gitignore`.
