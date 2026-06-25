# IIoT HLS Traceability Solution

<div align="center">

![Banner](https://img.shields.io/badge/Industry-4.0-0078D4?style=for-the-badge&logo=azure-devops&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Raspberry Pi](https://img.shields.io/badge/Raspberry%20Pi-4B-A22846?style=for-the-badge&logo=raspberry-pi&logoColor=white)
![REST API](https://img.shields.io/badge/REST-API-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)
![Status](https://img.shields.io/badge/Status-Production-brightgreen?style=for-the-badge)

**Industrial IoT traceability system for Harness Labour Synchronization (HLS) in automotive wire harness manufacturing.**

*Developed during internship at LEAR Corporation, 2025*

[Architecture](#architecture) · [Features](#features) · [Hardware BOM](#hardware-bill-of-materials) · [Deployment](#deployment-guide) · [API Reference](#api-integration)

</div>

---

## Table of Contents

- [Context & Background](#context--background)
- [Problem Statement](#problem-statement)
- [Solution Overview](#solution-overview)
- [Architecture](#architecture)
- [Features](#features)
- [Hardware Bill of Materials](#hardware-bill-of-materials)
- [Software Stack](#software-stack)
- [Repository Structure](#repository-structure)
- [Quick Start](#quick-start)
- [Deployment Guide](#deployment-guide)
- [Configuration Reference](#configuration-reference)
- [API Integration](#api-integration)
- [Security Considerations](#security-considerations)
- [Roadmap](#roadmap)
- [License & Author](#license--author)

---

## Context & Background

### Automotive Wire Harness Manufacturing

Wire harnesses are the nervous system of modern vehicles — complex bundles of cables, connectors, and terminals that distribute electrical power and data signals throughout the car. A single vehicle may contain **3–5 km of wiring** across **1,500–3,000 distinct electrical connections**, all assembled in intricate harness sub-assemblies.

**LEAR Corporation** is a Tier-1 global automotive supplier and one of the world's largest wire harness manufacturers. Their plants produce harnesses for OEM customers including BMW, Mercedes-Benz, Ford, and Stellantis at extremely high volumes with strict quality and delivery targets.

### What is HLS — Harness Labour Synchronization?

**Harness Labour Synchronization (HLS)** is a lean manufacturing methodology used in wire harness plants to:

- **Balance assembly lines** so each workstation (operator) completes their task within the *takt time* (the cadence set by customer demand).
- **Synchronize labour** across multi-station assembly boards, ensuring no bottlenecks or idle time.
- **Track individual contributions**: each operator on a shared board is assigned specific wire-laying, crimping, or assembly tasks, and their cycles are individually measured.
- **Detect deviations** in real time when a cycle exceeds its target duration, triggering a supervisor alert.

HLS requires precise, real-time knowledge of **who** is doing **what** at **which workstation**, and **when** each production cycle starts and ends — the exact problem this system solves.

---

## Problem Statement

Prior to this solution, LEAR's HLS monitoring at the target plant relied on:

| Issue | Impact |
|---|---|
| **Manual paper logs** for cycle time recording | Data latency of 1–8 hours; errors in transcription |
| **No real-time operator–workstation binding** | Impossible to attribute a defect to a specific operator assignment |
| **Harness serial numbers not linked to operator IDs** | Warranty recalls cannot be traced to the production source |
| **Offline production system** with batch uploads | Supervisors blind to line imbalances until end-of-shift |
| **No automated alerts** for takt time violations | Bottlenecks discovered reactively, after throughput loss |

These gaps made full digital traceability — as required by **IATF 16949** automotive quality standards — unachievable without significant manual effort.

---

## Solution Overview

This project deploys a fleet of **Raspberry Pi 4 edge devices** — one per workstation — each running a lightweight Python **Traceability Agent** that:

1. **Authenticates operators** by reading their employee badge (RFID/barcode scan).
2. **Pulls the current workstation assignment** from the plant's production system via HTTP REST API.
3. **Tracks each production cycle** from start-button press to completion, recording precise timestamps.
4. **Associates every harness serial number** (scanned at the end of assembly) with the operator, workstation, shift, and cycle time.
5. **Pushes all traceability data** to the central production system in near-real-time.
6. **Buffers data locally in SQLite** when network connectivity is lost, syncing automatically on reconnection.
7. **Drives visual status LEDs and a buzzer** to give operators immediate in-station feedback.
8. **Presents a touchscreen HMI** showing the operator's name, current assignment, cycle count vs. target, and sync status.

---

## Architecture

### System Architecture Diagram

```mermaid
graph TB
    subgraph PLANT_FLOOR["Plant Floor — Production Line"]
        direction LR
        WS1["Workstation 01\nRPi 4 + Display\nLED Status\nWiFi"]
        WS2["Workstation 02\nRPi 4 + Display\nLED Status\nWiFi"]
        WS3["Workstation 03\nRPi 4 + Display\nLED Status\nWiFi"]
        WSN["Workstation N\nRPi 4 + Display\nLED Status\nWiFi"]
    end

    subgraph EDGE["Edge Device per workstation"]
        AGENT["Traceability Agent\nPython 3.10"]
        SCANNER["Barcode/RFID\nScanner USB HID"]
        DB["Local SQLite DB\nOffline Buffer"]
        GPIO["GPIO Controller\nLED + Buzzer"]
        UI["Touchscreen HMI\nTkinter"]
        AGENT --> SCANNER
        AGENT --> DB
        AGENT --> GPIO
        AGENT --> UI
    end

    subgraph NETWORK["Plant Network Infrastructure"]
        SW["Industrial Network Switch\nCisco IE2000"]
        FW["Firewall / VLAN\nSegmentation"]
        SW --> FW
    end

    subgraph BACKEND["Plant Production System"]
        API["REST API Server\nHTTP/HTTPS"]
        PROD_DB["Production Database\nSQL Server"]
        MES["MES / HLS Engine"]
        DASH["Supervisor Dashboard"]
        API --> PROD_DB
        API --> MES
        MES --> DASH
    end

    WS1 & WS2 & WS3 & WSN --> SW
    FW --> API
    AGENT <--> API
```

### Data Synchronization Sequence

```mermaid
sequenceDiagram
    autonumber
    actor OP as Operator
    participant SC as Badge Scanner
    participant AG as Traceability Agent
    participant DB as Local SQLite DB
    participant API as Production API

    OP->>SC: Scan employee badge
    SC->>AG: Badge ID via USB HID
    AG->>API: GET /api/v1/operators/{badge_id}
    API-->>AG: Operator info + shift + workstation assignment
    AG->>DB: Store operator session
    AG-->>OP: Display name and assignment on HMI

    loop Each Production Cycle
        OP->>AG: Press START button
        AG->>DB: Record cycle_start timestamp
        AG-->>OP: Green LED on, timer visible
        OP->>SC: Scan harness serial number
        SC->>AG: Serial number via USB HID
        AG->>DB: Record cycle_end and serial_number
        AG->>API: POST /api/v1/cycles
        alt API reachable
            API-->>AG: 201 Created sync confirmed
            AG->>DB: Mark record as synced
            AG-->>OP: Green LED pulse
        else API unreachable
            AG->>DB: Mark record as pending offline buffer
            AG-->>OP: Yellow LED offline mode
        end
    end

    Note over AG,API: Background sync thread retries pending records every 30s
    AG->>API: POST /api/v1/cycles buffered records
    API-->>AG: 201 Created batch sync confirmed
    AG->>DB: Mark all buffered records as synced
```

### HMI State Machine

```mermaid
stateDiagram-v2
    [*] --> IDLE : System boot
    IDLE --> AUTHENTICATING : Badge scanned
    AUTHENTICATING --> ACTIVE : Operator validated
    AUTHENTICATING --> IDLE : Unknown badge or Auth failed
    ACTIVE --> IN_CYCLE : Start button pressed
    IN_CYCLE --> ACTIVE : Harness serial scanned cycle complete
    IN_CYCLE --> ALERT : Takt time exceeded
    ALERT --> IN_CYCLE : Operator resumes
    ACTIVE --> IDLE : Logout or Shift end
    ACTIVE --> OFFLINE : Network lost
    OFFLINE --> ACTIVE : Network restored
```

---

## Features

| # | Feature | Description |
|---|---|---|
| 1 | **Badge-based authentication** | Operators scan their employee RFID/barcode badge; agent validates against production system |
| 2 | **Real-time workstation assignment** | Agent polls production API and displays current operator–workstation binding |
| 3 | **Cycle time tracking** | Precise start/end timestamps recorded per production cycle |
| 4 | **Harness serial number linking** | Every scanned serial number is permanently linked to operator, workstation, and cycle time |
| 5 | **REST API integration** | Full HTTP client with auth headers, retry logic, and exponential backoff |
| 6 | **Offline buffering** | Local SQLite database queues records when network is unavailable |
| 7 | **Automatic data sync** | Background thread continuously retries failed API pushes |
| 8 | **LED status indicators** | Green (OK), Yellow (syncing/offline), Red (error) via GPIO |
| 9 | **Buzzer alerts** | Audible notification on takt time violation or authentication failure |
| 10 | **Touchscreen HMI** | Clean Tkinter interface with operator info, cycle count, and sync status |
| 11 | **IATF 16949 compliance** | Full audit trail with immutable timestamps and operator traceability |
| 12 | **Systemd service** | Runs as a Linux service with automatic restart on failure |
| 13 | **Configurable via YAML** | All parameters (API endpoint, GPIO pins, intervals) in a single config file |
| 14 | **Unit-tested** | Comprehensive test suite with mocked API responses |
| 15 | **Structured logging** | Rotating log files with configurable verbosity levels |

---

## Hardware Bill of Materials

> One kit required per workstation. Target plant: 48 workstations.

| # | Component | Model / Spec | Unit Price (EUR) | Qty | Total (EUR) |
|---|---|---|---|---|---|
| 1 | **Single-board computer** | Raspberry Pi 4 Model B — 4 GB RAM | 55.00 | 1 | 55.00 |
| 2 | **MicroSD card** | SanDisk Endurance 64 GB industrial-grade | 14.00 | 1 | 14.00 |
| 3 | **Power supply** | Official RPi USB-C PSU 5V/3A | 8.00 | 1 | 8.00 |
| 4 | **Touchscreen display** | Waveshare 7" HDMI Capacitive Touchscreen 1024x600 | 45.00 | 1 | 45.00 |
| 5 | **Barcode/RFID scanner** | Honeywell Voyager 1450g (USB HID, 1D/2D) | 175.00 | 1 | 175.00 |
| 6 | **RGB LED module** | 12mm panel-mount LED Red/Green/Yellow | 2.50 | 3 | 7.50 |
| 7 | **Piezo buzzer** | 85 dB panel-mount buzzer, 5V | 3.00 | 1 | 3.00 |
| 8 | **Enclosure** | IP54 ABS DIN-rail enclosure factory-grade | 22.00 | 1 | 22.00 |
| 9 | **Resistors** | 220 Ohm 1/4W through-hole pack of 10 | 0.50 | 1 | 0.50 |
| 10 | **GPIO breakout** | Adafruit T-Cobbler Plus RPi 40-pin | 8.00 | 1 | 8.00 |
| 11 | **USB hub** | Anker 4-port USB 3.0 hub | 12.00 | 1 | 12.00 |
| 12 | **Ethernet cable** | Cat6 patch cable 3m | 5.00 | 1 | 5.00 |
| 13 | **Velcro mounting tape** | Industrial dual-lock tape strip | 1.50 | 1 | 1.50 |
| | | | **Per-station total** | | **356.50** |
| | | | **Fleet total 48 stations** | | **17,112** |

---

## Software Stack

| Layer | Technology | Version |
|---|---|---|
| **OS** | Raspberry Pi OS Lite 64-bit Debian 12 Bookworm | 2024-11 |
| **Runtime** | Python | 3.10+ |
| **HTTP client** | `requests` | 2.31.0 |
| **Configuration** | `PyYAML` | 6.0.1 |
| **GPIO** | `RPi.GPIO` | 0.7.1 |
| **Local database** | `sqlite3` stdlib | — |
| **HMI** | `tkinter` stdlib | — |
| **Mock API** | `Flask` | 3.0.3 |
| **Logging** | `logging` stdlib with `RotatingFileHandler` | — |
| **Service manager** | `systemd` | — |
| **Testing** | `pytest` + `unittest.mock` | 8.0+ |
| **Linting** | `flake8` + `black` | — |

---

## Repository Structure

```
iiot-hls-traceability/
├── README.md
├── requirements.txt
├── .gitignore
├── LICENSE
├── config/
│   └── agent_config.yml
├── src/
│   ├── agent/
│   │   ├── traceability_agent.py
│   │   ├── http_client.py
│   │   ├── database.py
│   │   └── gpio_controller.py
│   ├── ui/
│   │   └── display_ui.py
│   └── server/
│       └── mock_production_api.py
├── hardware/
│   ├── BOM.md
│   └── deployment_checklist.md
├── docs/
│   ├── architecture.md
│   ├── hls_concept.md
│   ├── deployment_guide.md
│   └── api_integration.md
├── data/
│   └── sample_production_data.json
├── tests/
│   ├── test_traceability_agent.py
│   └── test_http_client.py
├── scripts/
│   ├── setup_rpi.sh
│   └── install_service.sh
└── systemd/
    └── traceability-agent.service
```

---

## Quick Start

### Prerequisites

- Raspberry Pi 4 (4GB) with Raspberry Pi OS 64-bit
- Python 3.10+
- Network access to production API (or run the mock server)

### 1. Clone the repository

```bash
git clone https://github.com/anasskrim/iiot-hls-traceability.git
cd iiot-hls-traceability
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure the agent

```bash
cp config/agent_config.yml config/agent_config.local.yml
nano config/agent_config.local.yml
```

### 4. Run the mock production API (development)

```bash
python src/server/mock_production_api.py
# API available at http://localhost:5000
```

### 5. Run the traceability agent

```bash
python src/agent/traceability_agent.py --config config/agent_config.local.yml
```

---

## Deployment Guide

> See [`docs/deployment_guide.md`](docs/deployment_guide.md) for the complete step-by-step guide.

```bash
# On the Raspberry Pi, as root:
bash scripts/setup_rpi.sh
bash scripts/install_service.sh

# Verify:
systemctl status traceability-agent
journalctl -u traceability-agent -f
```

---

## Configuration Reference

```yaml
api:
  base_url: "http://192.168.10.50:8080"
  api_key: "YOUR_SECRET_API_KEY"
  timeout_seconds: 10
  retry_max_attempts: 5

agent:
  workstation_id: "WS-01"
  polling_interval_seconds: 30
  takt_time_seconds: 180

database:
  path: "/var/lib/traceability-agent/traceability.db"

gpio:
  led_green_pin: 17
  led_yellow_pin: 27
  led_red_pin: 22
  buzzer_pin: 18
  manual_override_button_pin: 23
```

---

## API Integration

> See [`docs/api_integration.md`](docs/api_integration.md) for full endpoint documentation.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/v1/assignments` | Get all current workstation assignments |
| `GET` | `/api/v1/operators/{badge_id}` | Authenticate operator by badge ID |
| `POST` | `/api/v1/cycles` | Submit a completed production cycle record |
| `GET` | `/api/v1/traceability/{serial_number}` | Full traceability report for a harness |

All requests require the `X-API-Key` header. Responses are JSON.

---

## Security Considerations

- **API key authentication**: All requests carry a pre-shared API key in `X-API-Key` header. Keys stored with `chmod 600`.
- **Network segmentation**: Edge devices isolated in a dedicated plant IoT VLAN.
- **No internet exposure**: Production API accessible only within plant intranet.
- **No credentials in code**: All secrets loaded from config file at runtime.
- **Read-only filesystem**: RPi OS partition can be made read-only; only `/var/lib/traceability-agent/` is writable.
- **Immutable audit log**: Production cycle records are append-only; no DELETE operations permitted.
- **Physical security**: Edge devices enclosed in locked IP54 enclosures mounted on assembly board frame.

---

## Roadmap

### Phase 1 — Current (Internship Scope, 2025)
- [x] Raspberry Pi agent with HTTP REST integration
- [x] Badge-based operator authentication
- [x] Cycle time tracking with harness serial linking
- [x] Offline SQLite buffer with auto-sync
- [x] GPIO LED status indicators
- [x] Touchscreen HMI (Tkinter)
- [x] Mock production API for development/testing
- [x] Systemd service with auto-restart
- [x] Unit test suite

### Phase 2 — Proposed Enhancements
- [ ] MQTT broker integration for lower-latency push events
- [ ] OTA (over-the-air) agent software updates
- [ ] Real-time line efficiency dashboard (Grafana + InfluxDB)
- [ ] Computer vision integration for visual defect detection
- [ ] Multi-language HMI (Arabic, French, English)
- [ ] Encrypted HTTPS with mutual TLS (mTLS)
- [ ] Predictive maintenance alerts based on cycle time trends
- [ ] ERP (SAP) integration for production order linking

---

## License & Author

**MIT License** — Copyright (c) 2025 Anass Krim

> **Anass Krim** — Electrical Engineering & Industrial Management student
> Internship at **LEAR Corporation**, 2025

```
This project was developed during an internship at LEAR Corporation (2025)
as part of an Industrial IoT initiative to improve HLS traceability in
automotive wire harness manufacturing. All production system details have
been abstracted and no confidential data is included in this repository.
```

---

<div align="center">

*Built with dedication for Industry 4.0 · LEAR Corporation Internship 2025*

</div>
