# NagarKavach (नगर कवच) — Architecture & Data Contracts

**Region:** `ap-south-1` (Mumbai)  
**Stack Prefix:** `nagarkavach`

---

## 1. System Architecture Overview

NagarKavach is a serverless civic resilience and infrastructure audit platform built to autonomously detect stormwater blockages, audit municipal streetlights, evaluate zone hazard risks, and cryptographically verify physical repairs (Proof-of-Fix).

```mermaid
flowchart TD
    subgraph Edge["Field IoT Layer (IIT Bombay Campus)"]
        Drains["14x Ultrasonic Drain Nodes (DR-001..DR-014)"]
        Lights["11x Smart Streetlight Nodes (LT-001..LT-011)"]
    end

    subgraph AWS_IoT["AWS IoT Core (ap-south-1)"]
        IoTMQTT["MQTT Broker (mTLS X.509)"]
        TopicRule["IoT Topic Rule<br/>'nagarkavach/+/+/telemetry'"]
        ControlTopic["Control Topic<br/>'nagarkavach/control'"]
    end

    subgraph Data["Database & Storage"]
        DDB_Readings[("DynamoDB: nagarkavach-readings<br/>(PK: node_id, SK: ts, TTL)")]
        DDB_Nodes[("DynamoDB: nagarkavach-nodes<br/>(PK: node_id)")]
        DDB_Alerts[("DynamoDB: nagarkavach-alerts<br/>(PK: alert_id)")]
        DDB_Tickets[("DynamoDB: nagarkavach-tickets<br/>(PK: ticket_id)")]
        DDB_Zones[("DynamoDB: nagarkavach-zonescores<br/>(PK: zone)")]
        S3_Evidence[("S3: nagarkavach-proof-of-fix<br/>(SHA-256 Signed JSON)")]
    end

    subgraph Compute["Serverless Microservices"]
        Lambda_Blockage["Lambda: blockage (Hook 1)<br/>Rate of Rise & Hysteresis"]
        Lambda_Score["Lambda: score (Hook 2)<br/>Light Audit & Hazard Scoring"]
        Lambda_Proof["Lambda: proof_of_fix (Hook 3)<br/>Sensor Audit Engine"]
        Lambda_API["Lambda: api<br/>REST API Handler"]
        StepFn["AWS Step Functions<br/>ProofOfFixStateMachine"]
        EventBridge["Amazon EventBridge<br/>(Rate 2 min)"]
        SNS["Amazon SNS<br/>nagarkavach-alerts"]
    end

    subgraph Frontend["Command Center & Citizen UI"]
        API_GW["Amazon HTTP API Gateway"]
        Dashboard["MapLibre GL Command Dashboard<br/>(S3 + CloudFront)"]
    end

    Drains -->|mTLS Telemetry| IoTMQTT
    Lights -->|mTLS Telemetry| IoTMQTT
    IoTMQTT --> TopicRule
    TopicRule -->|Direct Action 1| DDB_Readings
    TopicRule -->|Action 2: Invoke| Lambda_Blockage

    Lambda_Blockage -->|Query 5m History| DDB_Readings
    Lambda_Blockage -->|Hysteresis Hits| DDB_Nodes
    Lambda_Blockage -->|Alert & Ticket| DDB_Alerts
    Lambda_Blockage -->|Auto Ticket| DDB_Tickets
    Lambda_Blockage -->|Escalation| SNS

    EventBridge -->|Trigger| Lambda_Score
    Lambda_Score -->|Audit Readings| DDB_Readings
    Lambda_Score -->|Save Hazard Score| DDB_Zones
    Lambda_Score -->|Outage Alerts| DDB_Alerts

    API_GW --> Lambda_API
    Dashboard --> API_GW
    Lambda_API -->|Publish Scenario| ControlTopic
    ControlTopic -->|Downlink| Drains
    ControlTopic -->|Downlink| Lights

    Lambda_API -->|POST /tickets/close| StepFn
    StepFn -->|Wait 10-120s| StepFn
    StepFn -->|Invoke Task| Lambda_Proof
    Lambda_Proof -->|Audit Sensor Telemetry| DDB_Readings
    Lambda_Proof -->|Store Signed Proof| S3_Evidence
    Lambda_Proof -->|Update State: Fixed/Reopened| DDB_Tickets
```

---

## 2. Core Data Contracts

### 2.1 Drain Telemetry Contract
**Topic:** `nagarkavach/{zone}/{node_id}/telemetry`
```json
{
  "node_id": "DR-014",
  "type": "drain",
  "zone": "Zone-D",
  "lane": "Lakeside Boulevard Main Discharge Culvert",
  "lat": 19.1248,
  "lon": 72.9115,
  "water_cm": 14.2,
  "baseline_cm": 14.0,
  "flow_rate_lps": 8.4,
  "is_raining": false,
  "rain_intensity_mmhr": 0.0,
  "surface_temp_c": 28.5,
  "battery_pct": 98.4,
  "status": "NORMAL",
  "scenario": "normal",
  "ts": 1732608000
}
```

### 2.2 Streetlight Telemetry Contract
**Topic:** `nagarkavach/{zone}/{node_id}/telemetry`
```json
{
  "node_id": "LT-005",
  "type": "light",
  "zone": "Zone-B",
  "lane": "LHC Amphitheatre Pathway Light",
  "lat": 19.1328,
  "lon": 72.9098,
  "lamp_on": true,
  "lux": 62.4,
  "power_watts": 89.2,
  "is_night": true,
  "is_faulty": false,
  "status": "LAMP_ON",
  "scenario": "normal",
  "ts": 1732608000
}
```

### 2.3 Control Downlink Contract
**Topic:** `nagarkavach/control`
```json
{
  "node": "DR-014",
  "zone": null,
  "scenario": "blocked",
  "ts": 1732608020
}
```
*Valid scenarios:* `"normal"`, `"blocked"`, `"rain"`, `"light_fault"`, `"fix_real"`, `"fix_fake"`.

---

## 3. Mathematical Formulas

### 3.1 Rate of Rise (Hook 1: Blockage Detection)
$$\text{Slope} = \frac{\text{WaterLevel}_{\text{latest}} - \text{WaterLevel}_{\text{oldest}}}{\Delta t_{\text{minutes}}}$$
- **Threshold:** $\text{Slope} > 0.8\text{ cm/min}$ in non-rain conditions.
- **Hysteresis:** Fires alert only after 3 consecutive affirmative readings ($H \ge 3$).

### 3.2 Zone Hazard Score (Hook 2)
$$\text{HazardScore} = 35 \cdot \text{Water} + 25 \cdot \text{Blockage} + 20 \cdot \text{Dark} + 10 \cdot \text{Mosquito} + 10 \cdot \text{Rain}$$
*Where:*
- $\text{Water} \in [0, 1]$: Average saturation ratio across drain nodes.
- $\text{Blockage} \in [0, 1]$: Ratio of active blockage hits in the zone.
- $\text{Dark} \in [0, 1]$: Percentage of dark/faulty streetlights during nighttime.
- $\text{Mosquito} \in [0, 1]$: Cumulative standing water duration ($> \text{baseline} + 2\text{cm}$ for $> 15\text{ min}$) + humidity/rain factor.
- $\text{Rain} \in [0, 1]$: Current rainfall intensity normalized to 50 mm/hr.

**Bands:**
- **Green** ($< 30$): Safe and optimal civic conditions.
- **Amber** ($30 - 60$): Moderate risk; cautious navigation recommended.
- **Red** ($> 60$): Critical flooding / dark corridors.

---

## 4. Cryptographic Proof-of-Fix (Hook 3)

When a contractor marks an issue as resolved via `POST /tickets/{id}/close`:
1. Ticket enters `PENDING_VERIFICATION`.
2. AWS Step Functions triggers sensor audit.
3. If sensor telemetry demonstrates true physical resolution (water back to baseline or light illuminated):
   - Computes SHA-256 HMAC digest:
     $$\text{Digest} = \text{SHA256}(\text{ticket\_id} \mathbin{\Vert} \text{node\_id} \mathbin{\Vert} \text{telemetry\_samples} \mathbin{\Vert} \text{timestamp})$$
   - Uploads immutable evidence JSON to Amazon S3: `s3://nagarkavach-proof-of-fix/evidence_{ticket_id}_{hash}.json`.
   - Transitions ticket to `VERIFIED_FIXED`.
4. If sensor shows water still elevated or light still unlit:
   - Transitions ticket to `REOPENED`.
   - Raises `TICKET_FRAUD_OR_UNRESOLVED` escalation alert.
   - Publishes Amazon SNS alert to supervisory officer.
