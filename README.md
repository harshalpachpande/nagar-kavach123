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
│   ├── index.html          # Responsive civic command center UI with MapLibre GL
│   ├── style.css           # Modern dark-theme glassmorphism styling
│   └── app.js              # Live polling, zone overlays, route visualization & scenario triggers
├── docs/
│   ├── architecture.md     # Full architectural diagrams, contracts & formulas
│   ├── build_summary.md    # Service selection justifications for Round 1 submission
│   └── demo_script.md      # 3-minute video presentation script
├── local_server.py         # Zero-dependency local development & demo server
├── requirements.txt        # Python package dependencies
├── .gitignore              # Ignores sensitive certs, keys, caches, and logs
└── README.md
```

---

## 🚀 Quick Start (Local Demo in 10 Seconds)

You can launch and interact with the complete system locally with **zero cloud setup required**:

```bash
# 1. Navigate to the project directory
cd C:\Users\Harshal\.gemini\antigravity\scratch\nagarkavach

# 2. Start the local command center & simulation engine
python local_server.py
```

Open your browser to: **[http://localhost:8000](http://localhost:8000)**

### What you can test immediately:
1. **Live Map:** Interactive MapLibre GL visualization of 25 nodes across IIT Bombay campus.
2. **Hook 1 (Blockage Detection):** Click `Block Drain (DR-014)` in the scenario launcher. Watch the water rate of rise climb ~1.2 cm/min. An alert and auto-ticket will fire before overflow height!
3. **Hook 2 (Zone Hazard Scoring):** Click `Dark Outage (LT-005)` or `Monsoon Surge (Zone-B)`. Watch the composite hazard score update live (`35·Water + 25·Blockage + 20·Dark + 10·Mosquito + 10·Rain`).
4. **Hook 3 (Proof-of-Fix):** Click `Contractor Mark Fixed` on an open ticket. Test `Fraudulent Fix` (system catches elevated water and flags fraud) vs `Legitimate Fix` (system verifies baseline, hashes evidence with SHA-256, and archives proof).
5. **Phase 8 (Safe Path Finder):** Click `Compute Safest & Shortest Paths` to see risk-aware dynamic pedestrian routing.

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
| `POST` | `/tickets/{id}/close` | Contractor reports issue resolved; triggers **Step Functions Proof-of-Fix audit** |
| `POST` | `/scenario` | Injects physical conditions (`blocked`, `rain`, `light_fault`, `fix_real`, `fix_fake`) |
| `POST` | `/routes` | Phase 8 Safe Path Finder: evaluates shortest vs safest pedestrian paths |
| `GET` | `/impact` | Phase 9 Civic Impact metrics (verified fix rate, flood hours averted) |

---

## 🔒 Security & Best Practices
- **X.509 Mutual TLS (mTLS):** Every IoT node authenticates with its own private certificate.
- **Least-Privilege Policies:** Devices can only publish to their specific topic `nagarkavach/*/{ThingName}/telemetry`.
- **Cryptographic Proofs:** Tickets closed via Proof-of-Fix receive a verifiable SHA-256 HMAC digest recorded in DynamoDB and Amazon S3.
- **Secrets & Certs Isolation:** Certificates are strictly excluded from version control via `.gitignore`.
