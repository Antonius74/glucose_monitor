# GlucoPulse AI — Real-Time CGM Telemetry, Metabolic ML & Endocrinology Platform

> **Disclaimer**: *GlucoPulse AI is a research, simulation, and clinical decision-support prototype. It is **not** a certified medical device (FDA/CE MDR) and must not be used as the sole basis for insulin dosing or emergency medical decisions.*

**GlucoPulse AI** is an end-to-end continuous glucose monitoring (CGM) and metabolic intelligence platform inspired by Dexcom Clarity and Abbott LibreView, enhanced with **machine learning forecasting**, **smart-device/wearable telemetry**, **local LLM clinical reasoning (Ollama)**, a dedicated **Endocrinology Physician Backoffice**, and a **native iOS SwiftUI app** with Apple HealthKit integration.

---

## 1. Core Principles & Physiological Foundations

GlucoPulse AI is built around four core engineering and clinical principles:

1. **Physiological Pharmacokinetic Modeling**:
   - **Insulin on Board (IOB)**: Rapid-acting insulin activity is modeled using an Erlang-2 gamma-like curve peaking around 55–75 minutes with a 4-hour duration, preventing insulin stacking.
   - **Carbs on Board (COB)**: Carbohydrate absorption is parameterized by glycemic index (`high` τ = 30 min, `medium` τ = 50 min, `low` τ = 80 min) scaled by the patient's Insulin-to-Carb ratio (`I:C`) and Insulin Sensitivity Factor (`ISF`).
   - **Circadian & Activity Modifiers**: Incorporates dawn phenomenon cortisol drift (04:00–08:00), basal homeostasis, and exercise-induced glucose uptake + post-exercise insulin sensitivity tails.
2. **Evidence-Based Clinical Glycemic Metrics (ATTD / ADA Standards)**:
   - **Time Metrics**: Time in Range (**TIR** 70–180 mg/dL, target ≥70%), Time in Tight Range (**TITR** 70–140 mg/dL, target ≥50%), Time Below Range (**TBR** <70 and L2 <54 mg/dL), Time Above Range (**TAR** >180 and L2 >250 mg/dL).
   - **Composite & Variability Indices**: **GMI** (Glucose Management Indicator), **eA1c** (`%` and IFCC `mmol/mol`), **GRI** (Glycemia Risk Index, Zones A–E), **CV%** (target <36%), **SD**, **MAGE**, **MODD** (inter-day variability), **CONGA-2h** (intra-day variability), **LBGI / HBGI / BGRI**, and **ADRR** (Kovatchev risk indices).
3. **Multimodal Wearable Correlation**:
   - Glucose dynamics do not happen in isolation. Wearable biometrics (**Heart Rate**, **HRV**, **Stress**, **Sleep duration & Deep Sleep**, **Active Calories**, **Steps**) are correlated with CGM excursions to detect cortisol-driven insulin resistance, sleep-deprivation glycemic shifts, and post-exercise hypoglycemia risk.
4. **Privacy-First Local AI (Ollama)**:
   - All LLM inference runs locally via **Ollama** (`/api/tags`, `/api/chat` with SSE streaming). Every user or physician prompt is dynamically enriched with up-to-the-second patient telemetry, ML forecasts, wearable metrics, and cohort context.

---

## 2. System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                              CLIENT INTERFACES                              │
├───────────────────────────┬──────────────────────────┬──────────────────────┤
│   Patient Web/Mobile SPA  │ Physician Backoffice SPA │  Native iOS App      │
│   GET /                   │ GET /medico              │  SwiftUI + HealthKit │
│   (CGM, ML, Vitals, AI)   │ (Cohort, Records, CDSS)  │  (ios/GlucoPulse)    │
└─────────────┬─────────────┴────────────┬─────────────┴──────────┬───────────┘
              │ REST / SSE               │ REST / SSE             │ HTTPS/REST
              ▼                          ▼                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                        FASTAPI BACKEND (app/main.py)                        │
│  • 30s Real-Time CGM Ingestion Loop   • Nightscout Endpoint (/api/v1/entries)│
│  • Clinical & ML Engine (analytics.py)• Wearable Sync (/api/devices/sync)   │
│  • Physiological Simulator            • Ollama SSE Proxy (ollama_client.py) │
└─────────────┬──────────────────────────────────────────┬────────────────────┘
              │                                          │
              ▼                                          ▼
┌───────────────────────────┐              ┌──────────────────────────────────┐
│   SQLite Persistence      │              │   Local Ollama LLM Server        │
│   (glucose_monitor.db)    │              │   http://127.0.0.1:11434         │
│   Readings, Events, Vitals│              │   (e.g. gemma4:31b-cloud,        │
│   Labs, Meds, Anomalies   │              │    minimax-m3:cloud, etc.)       │
└───────────────────────────┘              └──────────────────────────────────┘
```

### Repository Structure

```text
glucose_monitor/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI app, 30s simulator loop, REST/SSE & Nightscout endpoints
│   ├── database.py          # SQLite schema, idempotent migrations, cohort & clinical seeding
│   ├── simulator.py         # Physiological CGM engine, IOB/COB math, smart-device sync
│   ├── analytics.py         # Clinical KPIs, AGP, ML forecasting, anomaly detection, CDSS
│   ├── ollama_client.py     # Dynamic Ollama model discovery, context builders, SSE streaming
│   └── static/
│       ├── index.html       # Patient Web & Mobile responsive SPA
│       ├── app.js           # Patient charts (Chart.js), 30s countdown, Ollama chat
│       ├── medico.html      # Dedicated Physician Endocrinology Backoffice SPA (/medico)
│       ├── medico.js        # Cohort KPIs, editable patient records, CDSS charts & AI chat
│       └── styles.css       # Dark medical telemetry theme & print report styles
├── ios/
│   └── GlucoPulse/          # Native iOS 17+ SwiftUI Xcode project
│       ├── GlucoPulse.xcodeproj/
│       │   ├── project.pbxproj
│       │   └── xcshareddata/xcschemes/GlucoPulse.xcscheme
│       ├── GlucoPulse/
│       │   ├── Assets.xcassets/
│       │   ├── GlucoPulseApp.swift
│       │   ├── Models.swift
│       │   ├── APIClient.swift
│       │   ├── HealthKitManager.swift
│       │   ├── Info.plist
│       │   ├── GlucoPulse.entitlements
│       │   └── Views/ (DashboardView, AnalyticsView, HealthKitView, AssistantView, QuickLogSheet)
│       └── GlucoPulseTests/ # 28 XCTest unit tests (ModelsTests.swift, APIClientTests.swift)
├── tests/
│   ├── test_api.py          # Automated pytest suite (35 API, SQLite WAL, ML & Ollama resilience tests)
│   └── e2e/                 # 191 end-to-end, browser CDP, iOS & adversarial tests across Tiers 1–5
├── requirements.txt
└── .gitignore
```

---

## 3. Implemented Features (Current State)

### A. Patient Portal (`/` — Web & Mobile Responsive)
* **Real-Time CGM Telemetry**: Simulated 30-second sensor ingestion with Dexcom-style trend arrows (`⇈ ↑ ↗ → ↘ ↓ ⇊`), rate of change (`mg/dL/min`), `mg/dL` / `mmol/L` unit toggle, pause/resume, manual `+30s` step, and clinical scenario presets (*Normal, Post-Meal Spike, Hypo Risk, Dawn Phenomenon, Exercise Drop*).
* **Interactive Multi-Timeframe Chart**: `3h`, `6h`, `12h`, `24h`, `7d`, `14d` history with target range band (70–180 mg/dL) and overlaid **ML Predictive Trajectory (+15m to +120m)** with **P10–P90** confidence bands.
* **Machine Learning Forecasting (`scikit-learn`)**:
  * `HistGradientBoostingRegressor` trained dynamically on the patient's 5-minute resampled CGM history using lagged glucose (`t`, `t-15m`, `t-30m`, `t-60m`), velocity, acceleration, circadian `sin/cos(hour)`, `IOB`, and `COB`.
  * Outputs 60-minute **Hypoglycemia** and **Hyperglycemia** risk probabilities via normal CDF over residual standard deviation.
  * **30/60/90-Day A1c/GMI Trajectory**: Exponentially weighted regression over daily mean glucose.
* **Smart Devices Hub & Multimodal Anomaly Detection**:
  * Supports **Apple Watch Ultra 2**, **Garmin Fenix 8**, **Oura Ring Gen 4**, and **Fitbit Charge 6** (`POST /api/devices/sync`).
  * Detects multimodal anomalies (e.g., *High Stress / Low HRV + Rising Glucose*, *Poor Sleep + Glycemic Excursion*, *Unexplained Spike without COB*, *Hypo Alert*) and triggers **proactive Ollama check-ins** asking the user about recent changes in diet, sleep, or stress.
* **Ollama Virtual Assistant**:
  * Dynamic model selector from local Ollama (`GET /api/ollama/models`), streaming SSE responses, quick-action prompts (food advice, insulin bolus timing, nocturnal hypo risk), and a live **Context Inspector**.

### B. Endocrinology Physician Backoffice (`/medico` — Separate Clinical Portal)
* **Cumulative Cohort & Institute Dashboard**:
  * Switch between **All Institute** (*Policlinico San Matteo*) and **My Patients** (*Dr.ssa Elena Conti*), displaying aggregated KPIs (Total Patients, Critical Alerts, % on Target TIR ≥70%, Mean TITR, Mean GMI/GRI, Sensor Coverage, GRI Zone A–E distribution).
  * Searchable & filterable patient list with **per-patient clinical alerts**, keeping the live patient (*Antonio Latela*) synchronized in real time.
* **Editable Full Patient Record**:
  * View & edit demographics, target ranges, `I:C`, `ISF`, basal units, and clinical notes (changes to the live patient sync directly to `user_profile`).
  * Full CRUD for **Lab Results** (`patient_labs`: HbA1c, eGFR, Microalbuminuria, LDL, TSH, etc.) and **Medications / Insulin Regimen** (`patient_medications`: basal/rapid insulins, oral agents, active/suspended status).
* **Immediate-Interpretation Clinical Charts**:
  * **24h AGP Modal Day** (P50 median + P10–P90 band)
  * **ATTD Distribution Doughnut** (TBR / TIR / TAR)
  * **Metabolic & Wearable Health Radar** (TIR, TITR, Stability, Sleep, Stress Resilience, Sensor Active %)
* **Therapeutic Decision Support (CDSS) & Physician AI Assistant**:
  * Deterministic clinical rules + Ollama-powered therapeutic recommendations and a streaming **Physician Cohort Assistant** capable of querying across all hospital patients and alerts.

### C. Native iOS App (`ios/GlucoPulse`) & Open CGM Bridge
* **SwiftUI App** targeting iOS 17+ with `Swift Charts`, 30s auto-refresh, Ollama SSE streaming, Quick Log sheet, and **Apple HealthKit** (`HKHealthStore`) integration for reading blood glucose, HR, HRV, steps, active calories, and sleep.
* **Nightscout-Compatible Endpoint**: `POST /api/v1/entries` accepts standard Nightscout `sgv` + `direction` payloads from open-source bridges like **xDrip+**, **Juggluco**, or **Loop**.

---

## 4. API Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/dashboard?hours=24` | Live reading, CGM series, events, vitals, devices, anomalies |
| `GET` | `/api/analytics?days=14` | GMI, eA1c, TIR, CV%, MAGE, LBGI/HBGI, AGP 24h, A1c projection |
| `GET` | `/api/predict?horizon=120` | `HistGradientBoostingRegressor` forecast + P10/P90 + hypo/hyper risk |
| `POST` | `/api/ingest` | Ingest manual/sensor reading or trigger simulated 30s step |
| `POST` | `/api/v1/entries` | Nightscout-compatible CGM upload endpoint |
| `POST` | `/api/events` | Log meal (carbs + GI), insulin (rapid/basal), or exercise |
| `POST` | `/api/devices/sync` | Sync Apple Watch / Garmin / Oura / Fitbit wearable telemetry |
| `GET` | `/api/anomalies` | Run multimodal CGM + wearable anomaly detection |
| `POST` | `/api/anomalies/{id}/ask-llm` | Generate proactive Ollama check-in question for an anomaly |
| `GET` | `/api/ollama/models` | List installed local Ollama models |
| `POST` | `/api/assistant/chat/stream` | Streaming SSE patient chat with live metabolic context |
| `GET` | `/api/doctor/cohort` | Cumulative hospital/physician cohort KPIs & per-patient alerts |
| `GET/PATCH` | `/api/doctor/patients/{id}` | Retrieve or update full patient clinical record |
| `POST/DELETE` | `/api/doctor/patients/{id}/labs` | Manage patient laboratory results |
| `POST/PATCH/DELETE` | `/api/doctor/patients/{id}/medications` | Manage patient medications & insulin regimen |
| `POST` | `/api/doctor/recommendations` | Generate endocrinological therapeutic advice via Ollama |
| `POST` | `/api/doctor/chat/stream` | Streaming SSE physician assistant across cohort & records |

---

## 5. State of the Art & Research Alignment

* **Commercial CGM Ecosystems**: Platforms like *Dexcom Clarity* and *Abbott LibreView* provide retrospective AGP reports and TIR metrics, while open-source ecosystems (**Nightscout**, **xDrip+**, **Juggluco**) bridge proprietary BLE/cloud streams into open REST APIs. GlucoPulse AI combines open Nightscout ingestion with **real-time ML forecasting**, **wearable stress/sleep fusion**, and **local LLM decision support**—features rarely unified in a single self-hosted stack.
* **Non-Invasive Optical Glucose Estimation (Research Path)**: Recent peer-reviewed research (*Khan et al., Frontiers in Digital Health, Feb 2026*, `doi:10.3389/fdgth.2026.1705086`) demonstrated that **green-light Photoplethysmography (565 nm PPG)**—the same wavelength used in consumer smartwatches and low-cost sensors like `SEN-11574`—can estimate blood glucose in normoglycemic ranges ($R^2 = 0.92$, MAE $= 4.8\text{ mg/dL}$) using 2nd-order Butterworth bandpass filtering (0.5–5 Hz), VPG/APG derivative features, and `RandomForestRegressor`. This aligns directly with our Python `scipy`/`scikit-learn` stack and iOS/BLE architecture.

---

## 6. Roadmap & Features Yet to Be Implemented

The following capabilities are planned for future iterations:

1. **Live Commercial CGM Connectors**:
   - Background polling workers for **Dexcom Developer API (OAuth2)**, **Dexcom Share**, **LibreLinkUp**, and **Nightscout** instances to replace simulated readings with continuous real-world CGM streams.
2. **Experimental Non-Invasive PPG Pipeline (`POST /api/ppg/estimate`)**:
   - Implement the 2nd-order Butterworth (0.5–5 Hz) filter, Elgendi VPG/APG wave extraction (`a, b, c, d, e` ratios), and `RandomForestRegressor` inference in Python, paired with `CoreBluetooth` acquisition on iOS from an ESP32/Arduino + `SEN-11574` optical sensor.
3. **Authentication, RBAC & Clinical Security**:
   - JWT / OAuth2 authentication separating **Patient** (`/`) and **Physician** (`/medico`) roles.
   - API Key / Bearer token enforcement for iOS and Nightscout ingestion, TLS/HTTPS deployment guide, SQLite/PostgreSQL encryption at rest, and audit trails for GDPR/HIPAA compliance.
4. **iOS App Enhancements**:
   - **WidgetKit** & **Live Activities / Dynamic Island** for Lock Screen glucose & trend arrows.
   - **APNs Push Notifications** with interactive quick-reply actions for Ollama anomaly check-ins.
   - **HKObserverQuery** background delivery & **SwiftData** offline sync queue.
   - Dedicated **watchOS** companion app.
5. **Production Scalability & Clinical Validation**:
   - Migrate from SQLite to **PostgreSQL + TimescaleDB** for multi-patient time-series scale.
   - Replace polling with **WebSockets** for sub-second dashboard updates.
   - Add **Clarke / Parkes Error Grid** evaluation for ML & PPG model benchmarking.

---

## 7. Quick Start & Testing

### Backend & Web Portals

```bash
# 1. Create virtual environment and install dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Ensure Ollama is running locally with at least one model
ollama list

# 3. Run the automated test suites (35 API tests + 191 E2E tests)
.venv/bin/python -m pytest -v tests/test_api.py
.venv/bin/python -m pytest -v --strict-markers tests/e2e/

# 4. Start the FastAPI server
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

* **Patient Dashboard**: [http://localhost:8000/](http://localhost:8000/)
* **Physician Backoffice**: [http://localhost:8000/medico](http://localhost:8000/medico)

### Native iOS App
1. Open `ios/GlucoPulse/GlucoPulse.xcodeproj` in **Xcode** (iOS 17.0+ SDK).
2. Select an iPhone Simulator (e.g., *iPhone 18 Pro*) or a physical device with your Apple Developer Team, and press `Cmd + R`.
3. In the *HealthKit* tab, set the backend URL (`http://127.0.0.1:8000` for Simulator, or your Mac's LAN IP for a physical iPhone).
