# NagarKavach — 3-Minute Video Demo Script (Round 1 Submission)

**Target Video Duration:** 2 minutes 50 seconds  
**Demo Environment:** Local Command Center / CloudFront Live Site  
**Presenter:** Single speaker (screen recording with voiceover)

---

## Act 1: The Problem & Solution (0:00 - 0:35)

- **Visual:** Open with the NagarKavach Command Center (`http://localhost:8000` or CloudFront). Show the dark interactive map of IIT Bombay Powai campus with green/amber zones and active sensor markers.
- **Voiceover:**  
  *"Namaste. Every monsoon, Indian cities grind to a halt under waterlogged streets, dark accident prone corridors, and unverified contractor claims. Welcome to NagarKavach — an autonomous urban resilience platform built natively on AWS ap-south-1 Mumbai.*  
  *We monitor 25 edge IoT nodes across storm drains and streetlights. But instead of waiting for roads to flood, our platform predicts blockages, audits civic services, and introduces India's first cryptographic Proof-of-Fix engine."*

---

## Act 2: Hook 1 — Predictive Rate-of-Rise Blockage (0:35 - 1:15)

- **Visual:** Hover over node `DR-014` (Lakeside Boulevard). Show current level at normal baseline (14.0 cm). Click the red button: **`Block Drain (DR-014)`** in the Demo Scenario Launcher.
- **Visual:** Watch the live pin on DR-014 begin pulsing red. The telemetry graph climbs. In 10 seconds, the **Live Alert Feed** triggers:  
  `[CRITICAL ALERT] Rapid rate of rise detected on DR-014 (1.25 cm/min). Water at 22.4 cm. Solid blockage detected.`  
  Simultaneously, a high-priority ticket `TCK-...-DR-014` automatically appears in the Open column of the Kanban board.
- **Voiceover:**  
  *"Notice what just happened. The water level is only 22 cm — well below the 55 cm flood crest. Yet our AWS Lambda `blockage` function detected a sharp positive rate of rise without rainfall. With 3-step hysteresis, it raised a critical alert and auto-dispatched a work ticket 25 minutes before a single drop hit the road."*

---

## Act 3: Hook 2 — Night Streetlight Audit & Hazard Scoring (1:15 - 1:45)

- **Visual:** Click **`Dark Outage (LT-005)`** on LHC Amphitheatre.
- **Visual:** The streetlight marker turns from glowing yellow to dark grey. The top Zone-B card recalculates: score jumps from 18.0 (Green) to 48.5 (Amber).
- **Voiceover:**  
  *"Next is Hook 2. Every 2 minutes, Amazon EventBridge triggers our `score` Lambda. It checks solar altitude in Mumbai. When LT-005 drops below 20 lux at night, it triggers an outage ticket and recalculates the holistic Zone Hazard score combining water saturation, darkness, and standing-water mosquito breeding risk."*

---

## Act 4: Hook 3 — Proof-of-Fix & Contractor Fraud Prevention (1:45 - 2:25)

- **Visual:** Go to the Proof-of-Fix Kanban board.
  1. Under the Open ticket for `DR-014`, click **`Contractor Mark Fixed`**.
  2. The ticket transitions into **`Pending Audit`** (AWS Step Functions state machine starts).
  3. While water is still elevated, click **`Fraudulent Fix`**.
  4. The Step Functions audit fails! The ticket moves into **`Reopened (Fraud)`** with a red badge: *`Audit Rejection: Water still elevated at 34.2 cm`*. An SNS escalation fires!
  5. Now click **`Legitimate Fix`** (water returns to baseline 14.0 cm) and click **`Contractor Mark Fixed`**.
  6. The ticket transitions into **`Verified Fixed`**!
  7. Click **`View Certificate`** to pop up the signed SHA-256 HMAC evidence certificate stored on Amazon S3.
- **Voiceover:**  
  *"Now our flagship innovation: Proof-of-Fix. In traditional governance, contractors close tickets on paper without doing the work. In NagarKavach, when a contractor marks an issue fixed, AWS Step Functions pauses and audits real physical telemetry.*  
  *When we simulate a fake claim, the sensor catches the lie: ticket reopened, fraud alert raised. When the drain is genuinely cleared back to baseline, the engine approves the fix, mints a SHA-256 cryptographic proof, and archives the certificate on Amazon S3."*

---

## Act 5: Phase 8 & 9 — Safe Path Finder & Impact (2:25 - 2:50)

- **Visual:** Click **`Compute Safest & Shortest Paths`** in the Safe Path Finder panel. Two lines appear across campus: an amber line (shortest direct corridor cutting through flooded Zone-B) and a vibrant green line (well-lit perimeter path with low hazard score).
- **Visual:** Point to the Civic Accountability panel: 94.2% verified fix rate, 48.5 flood hours averted.
- **Voiceover:**  
  *"Citizens also benefit directly. Our Safe Path Finder dynamically reroutes pedestrians around high-hazard zones to well-lit, dry corridors.*  
  *Built completely on AWS serverless technologies within a ₹500 budget, NagarKavach brings predictive resilience and incorruptible accountability to Indian cities. Thank you."*
