# NagarKavach (नगर कवच) — Build Summary & Architecture Justification

**Project Name:** NagarKavach  
**Target Region:** AWS `ap-south-1` (Mumbai)  
**Budget Target:** Sub-₹500 / month on-demand tier  

---

## 1. Executive Summary & Problem Context

Every monsoon, urban centres across India (Mumbai, Bengaluru, Chennai) experience catastrophic localized waterlogging, traffic paralysis, and public safety hazards. Two systemic vulnerabilities undermine municipal operations:
1. **Lagging Indicators:** Conventional civic responses rely on citizen complaints or overflow alarms after roads are already inundated. Solid waste blockages (plastic, silt) accumulate silently; by the time water spills onto tarmac, it is too late.
2. **Contractor Accountability Gap ("Paper Fixes"):** Maintenance tickets are routinely closed by contractors claiming physical clearance, while drains remain blocked or streetlights fail hours later. Supervisors lack objective physical evidence to audit field claims.

**NagarKavach** solves both challenges using an AWS-native architecture that combines **sub-second edge rate-of-rise predictive blockage detection (Hook 1)**, **ambient streetlight & mosquito hazard scoring (Hook 2)**, and an **automated cryptographic Proof-of-Fix verification engine (Hook 3)**.

---

## 2. Why Each AWS Service Was Chosen

| AWS Service | Role in NagarKavach | Why It Was Chosen | Cost & Scale Advantage |
|---|---|---|---|
| **AWS IoT Core** (`ap-south-1`) | Device identity, mTLS ingestion, bidirectional MQTT broker | Built-in X.509 device certificates ensure hardware-level trust. IoT Topic Rules route raw telemetry straight to DynamoDB without invoking Lambda, saving compute costs. | Zero cost during low traffic; microsecond ingestion in Mumbai region. |
| **Amazon DynamoDB** | Storage for telemetry, nodes metadata, alerts, tickets, and scores | On-demand capacity mode (`PAY_PER_REQUEST`) handles bursts during monsoon storms without provisioning excess capacity. Built-in TTL automatically purges ephemeral readings after 7 days. | ₹0 idle cost; single-digit millisecond reads for MapLibre dashboard. |
| **AWS Lambda** | Microservices: `blockage`, `score`, `proof_of_fix`, and `api` | Serverless compute triggered purely by events (IoT Rules, EventBridge schedule, HTTP requests). Eliminates server maintenance, patching, and idle EC2 bills. | Free Tier covers 1M requests/month; well within ₹500 budget. |
| **AWS Step Functions** | Proof-of-Fix automated audit state machine | Provides a visual, deterministic, auditable workflow for ticket closure: wait state allows contractor physical turnaround, followed by automated telemetry checks and conditional branching. | Pay-per-state transition; auditable execution history for municipal vigilance. |
| **Amazon S3** | Cryptographic evidence repository & static site hosting | Versioned, highly durable storage for SHA-256 HMAC signed proof-of-fix JSON certificates and static dashboard delivery. | Sub-paisa storage cost for thousands of evidence certificates. |
| **Amazon EventBridge** | Periodic scheduler for zone scoring | Serverless cron triggering the `score` Lambda every 2 minutes to evaluate daylight conditions, mosquito breeding indices, and zone hazard matrices. | Built-in reliability with zero infrastructure overhead. |
| **Amazon SNS** | Instant alert dissemination | Fan-out notification engine delivering immediate SMS/email alerts to ward junior engineers when a solid blockage or ticket fraud is detected. | Instant delivery; generous free tier. |
| **Amazon API Gateway** (HTTP API) | REST backend for command center | Lightweight HTTP API with native CORS, automatic SSL, and sub-10ms proxying to the `api` Lambda. | 70% cheaper than REST API Gateway. |

---

## 3. Key Innovations & Hooks

1. **Predictive Rate-of-Rise (Hook 1):**  
   Instead of alerting on fixed thresholds (e.g. 50cm), the `blockage` Lambda computes the derivative of water rise ($\text{cm/min}$) over a rolling 5-minute window. If the slope exceeds $0.8\text{ cm/min}$ in the absence of rain for 3 consecutive readings, an alert fires **20 to 30 minutes before overflow occurs**.

2. **Holistic Urban Hazard Scoring (Hook 2):**  
   Combines stormwater levels, solid waste blockages, dark streetlights, stagnant water mosquito risk, and rain intensity into a normalized 0-100 hazard index:
   $$\text{Score} = 35\cdot\text{Water} + 25\cdot\text{Blockage} + 20\cdot\text{Dark} + 10\cdot\text{Mosquito} + 10\cdot\text{Rain}$$

3. **Proof-of-Fix Verification (Hook 3):**  
   Contractors cannot mark tickets resolved without physical telemetry audit. The system verifies that water levels have returned to baseline and slopes have flattened before issuing a cryptographically signed SHA-256 evidence certificate. Fraudulent claims trigger instant administrative escalation.
