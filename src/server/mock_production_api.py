#!/usr/bin/env python3
"""
mock_production_api.py
======================
Mock Production System REST API for the IIoT HLS Traceability Solution.

This Flask application simulates the plant's production system REST API.
Use during development and testing when the real production server is
not accessible (e.g., on a developer laptop or CI environment).

Endpoints:
  GET  /api/v1/health                         — Health check
  GET  /api/v1/assignments                    — List workstation assignments
  GET  /api/v1/operators/<badge_id>           — Get operator by badge ID
  POST /api/v1/cycles                         — Submit a production cycle record
  GET  /api/v1/traceability/<serial_number>   — Trace a harness assembly
  GET  /api/v1/cycles                         — List recorded cycles (admin)

Authentication:
  All endpoints except /health require the header: X-API-Key: dev-secret-key

Run:
  python src/server/mock_production_api.py
  # Starts on http://0.0.0.0:5000

Author: Anass Krim — LEAR Corporation Internship 2025
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Dict, List, Optional

from flask import Flask, jsonify, request, abort

# ---------------------------------------------------------------------------
# Application setup
# ---------------------------------------------------------------------------

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("mock_production_api")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

API_KEY = "dev-secret-key"
API_PREFIX = "/api/v1"

# ---------------------------------------------------------------------------
# In-memory data store
# ---------------------------------------------------------------------------

# Operators — keyed by badge_id
OPERATORS: Dict[str, dict] = {
    "BADGE001": {
        "badge_id": "BADGE001",
        "name": "Fatima Zahra Benali",
        "employee_id": "EMP-1041",
        "shift": "Morning (06:00–14:00)",
        "department": "Assembly Line A",
        "qualification_level": "Level 3",
        "active": True,
    },
    "BADGE002": {
        "badge_id": "BADGE002",
        "name": "Mohammed Amine El Fassi",
        "employee_id": "EMP-0872",
        "shift": "Afternoon (14:00–22:00)",
        "department": "Assembly Line B",
        "qualification_level": "Level 2",
        "active": True,
    },
    "BADGE003": {
        "badge_id": "BADGE003",
        "name": "Khadija Ouahbi",
        "employee_id": "EMP-1193",
        "shift": "Morning (06:00–14:00)",
        "department": "Assembly Line A",
        "qualification_level": "Level 4",
        "active": True,
    },
    "BADGE004": {
        "badge_id": "BADGE004",
        "name": "Youssef Amlal",
        "employee_id": "EMP-0534",
        "shift": "Night (22:00–06:00)",
        "department": "Assembly Line C",
        "qualification_level": "Level 2",
        "active": True,
    },
    "BADGE005": {
        "badge_id": "BADGE005",
        "name": "Soukaina Rachid",
        "employee_id": "EMP-1322",
        "shift": "Morning (06:00–14:00)",
        "department": "Assembly Line A",
        "qualification_level": "Level 3",
        "active": True,
    },
}

# Workstation assignments — keyed by workstation_id
ASSIGNMENTS: Dict[str, dict] = {
    "WS-01": {
        "workstation_id": "WS-01",
        "line": "Line A",
        "board": "Board 1",
        "zone": "Zone Alpha",
        "harness_model": "HN-4472-BMW-X5",
        "task": "Wire laying — trunk zone",
        "takt_time_seconds": 180,
        "daily_target": 42,
        "current_operator_badge": "BADGE001",
        "status": "active",
    },
    "WS-02": {
        "workstation_id": "WS-02",
        "line": "Line A",
        "board": "Board 1",
        "zone": "Zone Alpha",
        "harness_model": "HN-4472-BMW-X5",
        "task": "Terminal crimping — connectors C1–C8",
        "takt_time_seconds": 195,
        "daily_target": 40,
        "current_operator_badge": "BADGE002",
        "status": "active",
    },
    "WS-03": {
        "workstation_id": "WS-03",
        "line": "Line A",
        "board": "Board 2",
        "zone": "Zone Beta",
        "harness_model": "HN-3817-Mercedes-C",
        "task": "Wire laying — engine compartment",
        "takt_time_seconds": 220,
        "daily_target": 36,
        "current_operator_badge": "BADGE003",
        "status": "active",
    },
    "WS-04": {
        "workstation_id": "WS-04",
        "line": "Line B",
        "board": "Board 3",
        "zone": "Zone Gamma",
        "harness_model": "HN-5501-Ford-Transit",
        "task": "Tape wrapping and clip installation",
        "takt_time_seconds": 150,
        "daily_target": 48,
        "current_operator_badge": "BADGE004",
        "status": "active",
    },
    "WS-05": {
        "workstation_id": "WS-05",
        "line": "Line B",
        "board": "Board 3",
        "zone": "Zone Gamma",
        "harness_model": "HN-5501-Ford-Transit",
        "task": "Final inspection and continuity test",
        "takt_time_seconds": 240,
        "daily_target": 30,
        "current_operator_badge": "BADGE005",
        "status": "active",
    },
}

# Production cycle records store (append-only, keyed by generated UUID)
CYCLES: Dict[str, dict] = {}

# ---------------------------------------------------------------------------
# Authentication decorator
# ---------------------------------------------------------------------------


def require_api_key(f):
    """Decorator that enforces X-API-Key header authentication."""
    @wraps(f)
    def decorated(*args, **kwargs):
        provided_key = request.headers.get("X-API-Key", "")
        if provided_key != API_KEY:
            logger.warning(
                "Unauthorized request from %s — key mismatch", request.remote_addr
            )
            return jsonify({"error": "Unauthorized", "message": "Invalid or missing API key"}), 401
        return f(*args, **kwargs)
    return decorated


# ---------------------------------------------------------------------------
# Request logging
# ---------------------------------------------------------------------------


@app.before_request
def log_request():
    logger.info(
        "→ %s %s | IP=%s | Key=%s",
        request.method,
        request.path,
        request.remote_addr,
        request.headers.get("X-API-Key", "—")[:8] + "...",
    )


@app.after_request
def log_response(response):
    logger.info("← HTTP %d | %s %s", response.status_code, request.method, request.path)
    return response


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.route(f"{API_PREFIX}/health", methods=["GET"])
def health_check():
    """
    GET /api/v1/health
    Returns a simple health status. No authentication required.
    """
    return jsonify({
        "status": "ok",
        "timestamp": _utc_now(),
        "version": "1.0.0",
        "service": "HLS Production API (Mock)",
    }), 200


@app.route(f"{API_PREFIX}/assignments", methods=["GET"])
@require_api_key
def get_assignments():
    """
    GET /api/v1/assignments
    Returns all current workstation assignments.
    Optional query param: ?line=A to filter by line.
    """
    line_filter = request.args.get("line")
    result = list(ASSIGNMENTS.values())
    if line_filter:
        result = [a for a in result if a["line"].endswith(line_filter.upper())]

    return jsonify({
        "assignments": result,
        "count": len(result),
        "timestamp": _utc_now(),
    }), 200


@app.route(f"{API_PREFIX}/operators/<badge_id>", methods=["GET"])
@require_api_key
def get_operator(badge_id: str):
    """
    GET /api/v1/operators/<badge_id>
    Returns operator details for the given badge scan code.
    Returns 404 if the badge ID is not found.
    """
    operator = OPERATORS.get(badge_id.upper())
    if not operator:
        return jsonify({
            "error": "Not Found",
            "message": f"Badge ID '{badge_id}' not registered in production system",
        }), 404

    if not operator.get("active", True):
        return jsonify({
            "error": "Forbidden",
            "message": "Operator account is deactivated",
        }), 403

    return jsonify(operator), 200


@app.route(f"{API_PREFIX}/cycles", methods=["POST"])
@require_api_key
def create_cycle():
    """
    POST /api/v1/cycles
    Records a completed production cycle from an edge device.

    Expected JSON body:
    {
        "workstation_id": "WS-01",
        "operator_id": "BADGE001",
        "operator_name": "Fatima Zahra Benali",
        "shift": "Morning",
        "serial_number": "HN4472-2025-001234",
        "start_time": "2025-07-01T06:15:00+00:00",
        "end_time":   "2025-07-01T06:18:12+00:00",
        "cycle_duration_seconds": 192.4,
        "takt_exceeded": false
    }
    """
    if not request.is_json:
        return jsonify({"error": "Content-Type must be application/json"}), 400

    data = request.get_json()
    required_fields = [
        "workstation_id", "operator_id", "serial_number",
        "start_time", "end_time", "cycle_duration_seconds",
    ]
    missing = [f for f in required_fields if f not in data]
    if missing:
        return jsonify({
            "error": "Bad Request",
            "message": f"Missing required fields: {missing}",
        }), 400

    # Generate a server-side record ID
    record_id = str(uuid.uuid4())
    record = {
        "id": record_id,
        "received_at": _utc_now(),
        **data,
    }
    CYCLES[record_id] = record

    logger.info(
        "Cycle recorded | id=%s | WS=%s | serial=%s | duration=%.1fs | takt_exceeded=%s",
        record_id,
        data.get("workstation_id"),
        data.get("serial_number"),
        data.get("cycle_duration_seconds", 0),
        data.get("takt_exceeded", False),
    )

    return jsonify({
        "status": "created",
        "id": record_id,
        "timestamp": _utc_now(),
    }), 201


@app.route(f"{API_PREFIX}/cycles", methods=["GET"])
@require_api_key
def list_cycles():
    """
    GET /api/v1/cycles
    Returns all recorded cycle records (admin/diagnostic endpoint).
    Optional: ?workstation_id=WS-01&limit=50
    """
    ws_filter = request.args.get("workstation_id")
    limit = int(request.args.get("limit", 100))

    result = list(CYCLES.values())
    if ws_filter:
        result = [c for c in result if c.get("workstation_id") == ws_filter]

    result = result[-limit:]  # Most recent N

    return jsonify({
        "cycles": result,
        "count": len(result),
        "timestamp": _utc_now(),
    }), 200


@app.route(f"{API_PREFIX}/traceability/<serial_number>", methods=["GET"])
@require_api_key
def get_traceability(serial_number: str):
    """
    GET /api/v1/traceability/<serial_number>
    Returns full traceability information for a harness serial number.
    """
    # Find matching cycle record
    cycle = next(
        (c for c in CYCLES.values() if c.get("serial_number") == serial_number),
        None,
    )

    if not cycle:
        return jsonify({
            "error": "Not Found",
            "message": f"No traceability data for serial number: {serial_number}",
        }), 404

    # Enrich with operator and assignment info
    operator = OPERATORS.get(cycle.get("operator_id", ""), {})
    assignment = ASSIGNMENTS.get(cycle.get("workstation_id", ""), {})

    report = {
        "serial_number": serial_number,
        "traceability": {
            "cycle": cycle,
            "operator": operator,
            "workstation": assignment,
        },
        "generated_at": _utc_now(),
    }

    return jsonify(report), 200


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="HLS Mock Production API")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host")
    parser.add_argument("--port", type=int, default=5000, help="Bind port")
    parser.add_argument("--debug", action="store_true", help="Enable Flask debug mode")
    args = parser.parse_args()

    logger.info(
        "Starting HLS Mock Production API on http://%s:%d", args.host, args.port
    )
    logger.info("API Key for testing: %s", API_KEY)
    logger.info("Endpoints:")
    for rule in app.url_map.iter_rules():
        logger.info("  %s  %s", list(rule.methods - {"HEAD", "OPTIONS"}), rule.rule)

    app.run(host=args.host, port=args.port, debug=args.debug)
