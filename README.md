<div align="center">

# 🚨 RESQ 4.0
### AI Co-Pilot for Emergency Call-Takers

> **112 gives people one number.  
> RESQ 4.0 makes sure what they say reaches the right department — accurately, in seconds.**

[![Live Demo](https://img.shields.io/badge/Live%20Demo-resq--4--0.onrender.com-10b981?style=for-the-badge&logo=render&logoColor=white)](https://resq-4-0.onrender.com)
[![Track](https://img.shields.io/badge/Track-Voice%20Listen%20%26%20Act-f43f5e?style=for-the-badge&logo=microphone)](#)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=for-the-badge&logo=python&logoColor=white)](#quick-start)
[![Tests](https://img.shields.io/badge/Tests-32%2F32%20Passing-10b981?style=for-the-badge&logo=checkmarx&logoColor=white)](#testing--evaluation)
[![Gemini](https://img.shields.io/badge/Powered%20by-Google%20Gemini-22d3ee?style=for-the-badge&logo=google&logoColor=white)](#ai--platform-ecosystem)
[![Safety](https://img.shields.io/badge/Safety-Human--in--the--Loop-f59e0b?style=for-the-badge&logo=shield&logoColor=white)](#safety--human-in-the-loop)

</div>

---

## 🚀 Live Demo — Try the Agents in Simulation

> **Live URL:** **https://resq-4-0.onrender.com**  
> *(Hosted on Render free tier — first load after inactivity may take ~30–50 seconds to wake up. All dispatches run safely in **SIMULATION** mode.)*

| Screen | Direct Link | Access |
|--------|-------------|--------|
| 🎙️ **Caller Screen** | https://resq-4-0.onrender.com/caller | Public (no login) |
| 👮 **Operator Dashboard** | https://resq-4-0.onrender.com/ | Operator login — password: `resq26` *(for simulation purpose only)* |
| 📊 **Metrics & Audit** | https://resq-4-0.onrender.com/metrics | Operator login (`resq26`) |
| 🔧 **Interactive API Docs** | https://resq-4-0.onrender.com/docs | Public |

### 🧪 5-Step Walkthrough (See Every Agent Work Live)

1. **🎙️ Trigger the Voice Agent & Checklist (`/caller`):**  
   Open **[/caller](https://resq-4-0.onrender.com/caller)**, allow mic/GPS (or type in the box), and say or send an emergency in English, Tamil, or Tamil-English — e.g. *"Fire near T Nagar bus stand, two people trapped inside"*.  
   → **Voice Agent** transcribes and extracts structured fields, while the **6-Field Checklist** asks only what is still missing.
2. **🧠 Watch Reasoning & Routing (`/`):**  
   Open the **[Operator Dashboard](https://resq-4-0.onrender.com/)** and log in with password `resq26` *(for simulation purpose only)*.  
   → **Reasoning Agent** scores severity and checks for duplicate calls within 15 minutes.  
   → **Coordination Agent** proposes departments (`Fire` + `Ambulance`) and drops an **amber suggested pin** on the Leaflet map.
3. **👮 Human-in-the-Loop Verification:**  
   Click the map pin to verify it (**amber → red**) and click **Approve Dispatch**.
4. **📱 Simulated Dispatch + 🤖 Lyzr Handover Brief:**  
   Approval triggers a **SIMULATION** dispatch (or live Telegram alert if configured) and **Lyzr Agent Studio** generates a concise 5-line crew handover brief.
5. **👥 Live Multi-Agent Feed (`BAND.ai`):**  
   Every state transition (`intake → reasoning → coordination → dispatched`) is streamed to the connected **BAND.ai** room, where `@RESQ status` answers live queries.

---

## 🎯 The Problem We Solve

When someone dials **112**, the call-taker faces five simultaneous challenges:

| # | Challenge | Reality |
|---|-----------|---------|
| 🗣️ | Panicked, noisy caller | Tamil, English, or Tanglish — often mid-cry |
| 📍 | Location ambiguity | "Near the big temple" is not an address |
| 🔁 | Duplicate calls | 10 people report the same accident |
| 🚒 | Multi-dept coordination | Police + Fire + Ambulance — simultaneously |
| 📋 | Nothing must slip | Call drops mid-sentence? Data must survive |

**RESQ 4.0** is an AI co-pilot that listens, structures, verifies, and coordinates — while keeping a **human operator in full control** of every dispatch decision.

---

## 🏗️ System Architecture

```mermaid
flowchart TD
    classDef caller fill:#1e3a5f,stroke:#22d3ee,color:#e2e8f0,rx:8
    classDef backend fill:#1a2740,stroke:#3b82f6,color:#e2e8f0,rx:8
    classDef agent fill:#2a1f10,stroke:#f59e0b,color:#e2e8f0,rx:8
    classDef ext fill:#0f2a1e,stroke:#10b981,color:#e2e8f0,rx:8
    classDef db fill:#1a1a2e,stroke:#a855f7,color:#e2e8f0

    subgraph UI["🖥️  LAYER 1 — User Interfaces"]
        CAL["🎙️ Caller Screen\n/caller"]
        BRG["📞 Phone Bridge\n/bridge"]
        OPS["👮 Operator Dashboard\n/"]
        MET["📊 Metrics & Login\n/metrics"]
    end

    subgraph CORE["⚙️  LAYER 2 — FastAPI Backend"]
        API["🌐 FastAPI Server\nHTTP · WebSocket · SSE"]
        SEC["🔐 Security Module\nHMAC · Tokens · Rate limits"]
        ORC["🔄 Orchestrator\nadvance() — single state machine"]
        DB[("🗄️ SQLite Database\nIncidents · Turns · Actions · Audit")]
    end

    subgraph AGENTS["🤖  LAYER 3 — AI Agent Pipeline"]
        VA["🎧 Voice Agent\nGemini + keyword fallback"]
        CHL["✅ Dispatcher Checklist\n6-field state machine"]
        RA["🧠 Reasoning Agent\nSeverity + 15-min duplicate check"]
        CA["🗺️ Coordination Agent\nDept routing table"]
    end

    subgraph EXT["🌐  LAYER 4 — External AI & Dispatch"]
        GEM["✨ Google Gemini\nLive Voice · Extract · 2nd-Pass Recheck"]
        TG["📱 Telegram Bot\nPre-alerts · Dispatch · Inline Buttons"]
        LYZ["🤖 Lyzr Agent Studio\n5-line crew handover brief"]
        BND["👥 BAND.ai\nLive feed · @RESQ co-pilot"]
        OSM["🗺️ OpenStreetMap\nNominatim geocoding"]
    end

    CAL -->|"WebSocket + Token"| API
    BRG -->|"WebSocket + Token"| API
    OPS -->|"Session Cookie + SSE"| API
    MET -->|"Session Cookie"| API

    API -->|"validates"| SEC
    API -->|"routes calls to"| ORC
    ORC <-->|"read / write"| DB
    ORC -->|"transcribe & extract"| VA
    ORC -->|"score & deduplicate"| RA
    ORC -->|"route departments"| CA

    VA -->|"fill fields"| CHL
    VA -->|"structured extraction"| GEM
    CA -->|"pre-alert + dispatch"| TG
    CA -->|"crew brief request"| LYZ
    ORC -->|"log every event"| BND
    API -->|"geocode location"| OSM

    class CAL,BRG,OPS,MET caller
    class API,SEC,ORC backend
    class DB db
    class VA,CHL,RA,CA agent
    class GEM,TG,LYZ,BND,OSM ext
```

---

## 🔄 User Flow — What Happens During a Call

```mermaid
flowchart LR
    classDef callerStyle fill:#1e3a5f,stroke:#22d3ee,color:#fff,rx:10
    classDef aiStyle fill:#2a1a3e,stroke:#a855f7,color:#fff,rx:10
    classDef opStyle fill:#1a2a1a,stroke:#10b981,color:#fff,rx:10
    classDef dispatchStyle fill:#2a1a10,stroke:#f59e0b,color:#fff,rx:10
    classDef ecoStyle fill:#0f2a2a,stroke:#22d3ee,color:#fff,rx:10

    A(["🎙️ Caller\nspeaks emergency"])
    B["🤖 Gemini Live\ntranscribes + extracts facts"]
    C["✅ Checklist\n6 fields updated"]
    D["👮 Operator Dashboard\namber map pin · queue"]
    E{"🧐 Operator\nverifies & approves?"}
    F(["❌ Rejected\nclose / false alarm"])
    G["📱 Telegram\npre-alert → Police · Fire · EMS"]
    H["🤖 Lyzr\n5-line crew handover brief"]
    I["🚒 Field Crew\nAcknowledge → En route → On scene"]
    J["👥 BAND.ai\nlive feed · @RESQ status"]
    K(["✅ Incident\nclosed & audited"])

    A -->|"voice / text"| B
    B -->|"fills fields"| C
    B -->|"streams data"| D
    C --> D
    D --> E
    E -->|"❌ No"| F
    E -->|"✅ Yes — confirm dispatch"| G
    G -->|"generates brief"| H
    H -->|"attached to alert"| G
    G -->|"crew receives"| I
    I -->|"taps status buttons"| D
    B -->|"logs every step"| J
    I --> K

    class A callerStyle
    class B,C aiStyle
    class D,E opStyle
    class G,H,I dispatchStyle
    class J,K ecoStyle
```

---

## 🔀 Incident State Machine

```mermaid
flowchart TD
    classDef start fill:#1e3a5f,stroke:#22d3ee,color:#fff,rx:20
    classDef process fill:#1a2740,stroke:#3b82f6,color:#fff,rx:8
    classDef decision fill:#2a1a10,stroke:#f59e0b,color:#fff
    classDef dispatch fill:#0f2a1e,stroke:#10b981,color:#fff,rx:8
    classDef closed fill:#2a0f0f,stroke:#f43f5e,color:#fff,rx:20

    S(["📞 Call Received"])
    A["📥 INTAKE\nVoice captured · checklist started"]
    B["🧠 REASONING\nSeverity scored · duplicates checked"]
    C["🗺️ COORDINATION\nPolice / Fire / Ambulance routed"]
    D["📋 DISPATCH PROPOSED\nAmber pin shown to operator"]
    E{"👮 Operator\nApproves?"}
    F(["❌ CLOSED\nFalse alarm or rejected"])
    G["📱 DISPATCHED\nTelegram alert + Lyzr brief sent"]
    H["🚒 EN ROUTE\nCrew acknowledged + moving"]
    I["🏁 ON SCENE\nCrew arrived · incident active"]
    K(["✅ COMPLETED\nAudit saved · BAND logged"])

    S --> A --> B --> C --> D --> E
    E -->|"✅ Approved"| G
    E -->|"❌ Rejected"| F
    G --> H --> I --> K

    class S start
    class A,B,C,D process
    class E decision
    class G,H,I dispatch
    class F,K closed
```

---

## 👥 Who Uses RESQ 4.0?

```mermaid
flowchart LR
    classDef role fill:#1e3a5f,stroke:#22d3ee,color:#fff,rx:16
    classDef screen fill:#1a2740,stroke:#3b82f6,color:#fff,rx:8
    classDef feature fill:#0f2a1e,stroke:#10b981,color:#e2e8f0,rx:4

    subgraph Roles["👤 ROLES"]
        R1["🎙️ Caller\n(Public)"]
        R2["👮 Operator\n(Control Room)"]
        R3["🚒 Field Crew\n(Police · Fire · EMS)"]
        R4["📊 Supervisor\n(Management)"]
    end

    subgraph Screens["🖥️ THEIR INTERFACE"]
        S1["Screen: /caller\nMic · GPS · Status updates"]
        S2["Screen: /\nQueue · Map · Approve dispatch"]
        S3["Telegram App\nAlerts · Buttons · Lyzr brief"]
        S4["BAND.ai · /metrics\nLive feed · CSV export"]
    end

    R1 -->|"speaks emergency"| S1
    R2 -->|"monitors & approves"| S2
    R3 -->|"receives & reports"| S3
    R4 -->|"oversees & reviews"| S4

    class R1,R2,R3,R4 role
    class S1,S2,S3,S4 screen
```

---

## 🌐 AI & Platform Ecosystem

| Platform | What It Does in RESQ 4.0 | Code Reference |
|----------|--------------------------|----------------|
| ✨ **Google Gemini** | Two-way live voice (`Gemini Live API`), Pydantic structured extraction, audio re-check on call end | [`gemini_service.py`](backend/services/gemini_service.py) · [`live_agent.py`](backend/services/live_agent.py) |
| 📱 **Telegram** | Pre-alerts to Police / Fire / Ambulance, confirmed dispatch with map link, inline step buttons (`Acknowledge → Assign → En route → On scene`) | [`dispatch_service.py`](backend/services/dispatch_service.py) |
| 🤖 **Lyzr Agent Studio** | `RESQ Handover Agent` — generates a concise 5-line crew brief (hazards, injuries, first task) right after confirmed dispatch | [`lyzr_service.py`](backend/services/lyzr_service.py) |
| 👥 **BAND.ai** | Registers `RESQ` as a co-pilot agent in a live room, streams every incident event, answers `@RESQ status` and `@RESQ <id>` | [`band_service.py`](backend/services/band_service.py) |
| 🚀 **Agent37** | Cloud sandbox deployment path for public HTTPS exposure of `/caller` (local demos use Cloudflare Tunnel) | [`SUBMISSION.md`](SUBMISSION.md) |

---

## 📊 Evaluation Results

> Measured on **30 synthetic multilingual calls** — 10 Tamil · 10 English · 10 Tamil-English  
> Including dropped calls, off-scene callers, and false alarms.

```mermaid
xychart-beta
    title "RESQ vs Keyword Baseline (out of 100%)"
    x-axis ["Category", "Routing", "Injuries", "Off-scene", "Location"]
    y-axis "Accuracy %" 0 --> 100
    bar [60, 53, 68, 50, 20]
    bar [100, 100, 100, 100, 97]
```

| Metric | 🔤 Keyword Baseline | 🤖 RESQ + Gemini |
|--------|---------------------|------------------|
| Category classified | 18 / 30 (60%) | **30 / 30 (100%)** ✅ |
| Departments routed correctly | 16 / 30 (53%) | **30 / 30 (100%)** ✅ |
| Injuries detected | 17 / 25 (68%) | **25 / 25 (100%)** ✅ |
| Off-scene caller detected | 2 / 4 (50%) | **4 / 4 (100%)** ✅ |
| Location captured | 6 / 30 (20%) | **29 / 30 (97%)** ✅ |
| Median latency | < 0.1 s | **2.2 s** (max 7.1 s) |

---

## 🛡️ Safety & Human-in-the-Loop

> [!IMPORTANT]
> RESQ 4.0 is **decision support, not an autonomous dispatcher.** Every dispatch requires human approval.

| Safeguard | How It Works |
|-----------|--------------|
| 🔴 **Human confirms every dispatch** | Pre-alerts are heads-ups only — operator clicks Approve |
| 🟡 **Map pins stay amber** | Geocoded suggestions stay amber until operator verifies → red |
| 🔁 **Gemini fallback chain** | On overload / timeout → fallback model → keyword rules → flagged for review |
| 📵 **Dropped-call protection** | Every turn saved to SQLite instantly — incident stays open if call drops |
| 🔗 **Duplicate merging** | Same-area calls within 15 min flagged → one-click merge + cancel duplicate |
| 🔐 **Privacy isolation** | Caller SSE streams filtered per call token; operator uses HMAC cookies |

---

## ⚡ Quick Start

<details>
<summary><strong>1. Install &amp; Configure</strong></summary>

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

| Variable | Required | Purpose |
|----------|----------|---------|
| `GEMINI_API_KEY` | ✅ Core | Live voice · extraction · transcription (falls back to keywords if omitted) |
| `OPERATOR_PASSWORD` | ✅ Core | Operator login (random printed on startup if blank) |
| `TELEGRAM_BOT_TOKEN` | ⚙️ Optional | Field dispatch bot (SIMULATION mode if omitted) |
| `TELEGRAM_CHAT_AMBULANCE / FIRE / POLICE` | ⚙️ Optional | Target group chat IDs |
| `LYZR_API_KEY` | ⚙️ Optional | Enables crew handover briefs |
| `BAND_API_KEY` | ⚙️ Optional | Enables BAND live feed + @RESQ co-pilot |
| `GEOCODE_VIEWBOX` | ⚙️ Optional | City bounding box — default: Chennai |

</details>

<details>
<summary><strong>2. Run the App</strong></summary>

```powershell
python scripts/reset_demo.py --yes   # Optional: load clean demo incidents
python run_server.py
```

| URL | Who uses it |
|-----|-------------|
| http://localhost:8000 | 👮 Operator Dashboard |
| http://localhost:8000/caller | 🎙️ Caller Screen |
| http://localhost:8000/bridge | 📞 Phone Bridge |
| http://localhost:8000/metrics | 📊 Supervisor Metrics |
| http://localhost:8000/docs | 🔧 Interactive API Docs |

**For mobile mic & GPS (live demo):**
```powershell
cloudflared tunnel --no-autoupdate --url http://localhost:8000
```

</details>

<details>
<summary><strong>3. Run Tests &amp; Evaluation</strong></summary>

```powershell
# 32 offline integration checks
.venv\Scripts\python.exe tests\test_resq.py

# 13 pytest test groups
.venv\Scripts\python.exe -m pytest tests\test_resq.py

# 30-call multilingual evaluation
python tests/eval.py                # Gemini
python tests/eval.py --keywords     # Baseline
```

</details>

---

## 🗂️ Project Structure

```
RESQ-4.0/
├── backend/
│   ├── main.py                    ← FastAPI: HTTP, WebSocket, SSE, Telegram webhook
│   ├── core/
│   │   ├── orchestrator.py        ← advance() state machine — single entry point
│   │   ├── security.py            ← HMAC cookies, caller tokens, rate limits
│   │   ├── checklist.py           ← 6-field dispatcher checklist + place recognition
│   │   ├── events.py              ← Privacy-filtered SSE broadcasting
│   │   ├── persistence.py         ← SQLite incident store
│   │   └── idempotency.py         ← Dispatch deduplication
│   ├── agents/
│   │   ├── voice_agent.py         ← Hybrid Gemini + keyword extraction
│   │   ├── reasoning_agent.py     ← Severity scoring + 15-min duplicate check
│   │   └── coordination_agent.py  ← Deterministic dept routing table
│   └── services/
│       ├── live_agent.py          ← Two-way Gemini Live API + WAV re-check
│       ├── gemini_service.py      ← Pydantic extraction + model fallback chain
│       ├── dispatch_service.py    ← Telegram: pre-alerts, dispatch, inline buttons
│       ├── band_service.py        ← BAND.ai timeline feed + @RESQ handler
│       ├── lyzr_service.py        ← Lyzr 5-line crew handover brief
│       └── geocoding_service.py   ← OpenStreetMap Nominatim lookup
├── static/                        ← Operator UI, Caller, Bridge, Login, Metrics
├── tests/
│   ├── test_resq.py               ← 32 offline checks (13 pytest groups)
│   ├── eval.py                    ← 30-call evaluation runner
│   └── eval_calls.jsonl           ← Multilingual evaluation dataset
├── Dockerfile                     ← Containerised deployment
├── .github/workflows/tests.yml    ← CI test workflow
├── DEMO.md                        ← 3-minute stage walkthrough
└── SUBMISSION.md                  ← Hackathon integration details
```

---

## 📚 More Docs

| Document | Contents |
|----------|----------|
| [DEMO.md](DEMO.md) | 3-minute stage demo walkthrough (script + screenshots) |
| [/docs](http://localhost:8000/docs) | Live interactive FastAPI swagger (run app first) |

---

<div align="center">

**Built for the Diwali Hacks 2024 · Track: Voice — Listen & Act**

*RESQ 4.0 is decision support, not an autonomous system.*  
*Every dispatch is confirmed by a human. All demo dispatches are clearly marked SIMULATION.*

</div>

## 🎥 Demo Video
Watch the full walkthrough here: https://youtu.be/ncQjenYsfic
