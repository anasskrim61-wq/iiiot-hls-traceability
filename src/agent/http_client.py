#!/usr/bin/env python3
"""
http_client.py
==============
HTTP REST API client for the IIoT HLS Traceability Agent.

Wraps the `requests` library with:
  - Persistent Session with keep-alive
  - API key authentication header injection
  - Configurable timeouts
  - Exponential-backoff retry logic
  - Structured request/response logging
  - Endpoint abstraction for all production system API calls

Author: Anass Krim — LEAR Corporation Internship 2025
"""

import logging
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_TIMEOUT = 10          # seconds
DEFAULT_MAX_RETRIES = 5
DEFAULT_BACKOFF_FACTOR = 0.5  # retry delay = backoff_factor * (2 ** retry_number)
API_VERSION = "v1"

# HTTP status codes that should NOT trigger a retry (client errors)
NO_RETRY_STATUS_CODES = frozenset({400, 401, 403, 404, 422})

# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------


class APIAuthenticationError(Exception):
    """Raised when the server returns 401 or 403 (invalid API key)."""


class APINotFoundError(Exception):
    """Raised when the server returns 404 (resource not found)."""


class APIServerError(Exception):
    """Raised on 5xx server-side errors."""


class APIConnectionError(Exception):
    """Raised when the server cannot be reached at all."""


# ---------------------------------------------------------------------------
# ProductionAPIClient
# ---------------------------------------------------------------------------


class ProductionAPIClient:
    """
    Client for the plant production system REST API.

    All public methods return parsed JSON dictionaries/lists, or raise
    a specific exception subclass so the caller can handle errors cleanly.

    Usage:
        config = {
            "base_url": "http://192.168.10.50:8080",
            "api_key": "secret",
            "timeout_seconds": 10,
            "retry_max_attempts": 5,
        }
        client = ProductionAPIClient(config)
        operator = client.get_operator("BADGE001")
    """

    def __init__(self, config: dict):
        self.base_url: str = config["base_url"].rstrip("/")
        self.api_key: str = config["api_key"]
        self.timeout: int = int(config.get("timeout_seconds", DEFAULT_TIMEOUT))
        self.max_retries: int = int(config.get("retry_max_attempts", DEFAULT_MAX_RETRIES))
        self.backoff_factor: float = float(
            config.get("backoff_factor", DEFAULT_BACKOFF_FACTOR)
        )

        self._session = self._build_session()
        logger.info(
            "ProductionAPIClient initialised — base_url=%s timeout=%ds max_retries=%d",
            self.base_url,
            self.timeout,
            self.max_retries,
        )

    # ------------------------------------------------------------------
    # Session setup
    # ------------------------------------------------------------------

    def _build_session(self) -> requests.Session:
        """Create a requests.Session with retry adapter and auth headers."""
        session = requests.Session()

        # Authentication and content-type headers added to every request
        session.headers.update(
            {
                "X-API-Key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "HLS-TraceabilityAgent/1.0",
            }
        )

        # Retry configuration — only retry on connection/read errors and
        # specific 5xx status codes; never retry on client errors (4xx)
        retry = Retry(
            total=self.max_retries,
            backoff_factor=self.backoff_factor,
            status_forcelist={500, 502, 503, 504},
            allowed_methods={"GET", "POST"},
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        return session

    # ------------------------------------------------------------------
    # Low-level request helpers
    # ------------------------------------------------------------------

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        """Execute a GET request and return parsed JSON."""
        url = self._url(path)
        self._log_request("GET", url, params=params)
        try:
            resp = self._session.get(url, params=params, timeout=self.timeout)
            return self._handle_response(resp)
        except requests.ConnectionError as exc:
            raise APIConnectionError(f"Cannot reach API at {url}: {exc}") from exc
        except requests.Timeout as exc:
            raise APIConnectionError(f"Request timed out: {url}") from exc

    def _post(self, path: str, payload: dict) -> Any:
        """Execute a POST request with JSON body and return parsed JSON."""
        url = self._url(path)
        self._log_request("POST", url, body=payload)
        try:
            resp = self._session.post(url, json=payload, timeout=self.timeout)
            return self._handle_response(resp)
        except requests.ConnectionError as exc:
            raise APIConnectionError(f"Cannot reach API at {url}: {exc}") from exc
        except requests.Timeout as exc:
            raise APIConnectionError(f"Request timed out: {url}") from exc

    def _handle_response(self, resp: requests.Response) -> Any:
        """Parse HTTP response and raise appropriate exceptions on error."""
        self._log_response(resp)

        if resp.status_code in (200, 201, 202):
            try:
                return resp.json()
            except ValueError:
                return {"status": "ok", "raw": resp.text}

        if resp.status_code in (401, 403):
            raise APIAuthenticationError(
                f"Authentication failed (HTTP {resp.status_code}): {resp.text}"
            )

        if resp.status_code == 404:
            raise APINotFoundError(
                f"Resource not found (HTTP 404): {resp.url}"
            )

        if resp.status_code >= 500:
            raise APIServerError(
                f"Server error (HTTP {resp.status_code}): {resp.text}"
            )

        # Unexpected status
        logger.warning("Unexpected HTTP %d from %s", resp.status_code, resp.url)
        return None

    def _url(self, path: str) -> str:
        """Construct a full URL from a relative API path."""
        return urljoin(f"{self.base_url}/api/{API_VERSION}/", path.lstrip("/"))

    # ------------------------------------------------------------------
    # Logging helpers
    # ------------------------------------------------------------------

    def _log_request(
        self, method: str, url: str, params: Optional[dict] = None, body: Optional[dict] = None
    ) -> None:
        if body:
            # Avoid logging sensitive fields
            safe_body = {k: v for k, v in body.items() if k != "api_key"}
            logger.debug("→ %s %s | body=%s", method, url, safe_body)
        else:
            logger.debug("→ %s %s | params=%s", method, url, params)

    def _log_response(self, resp: requests.Response) -> None:
        elapsed_ms = int(resp.elapsed.total_seconds() * 1000)
        logger.debug(
            "← HTTP %d | %s | %dms | %d bytes",
            resp.status_code,
            resp.url,
            elapsed_ms,
            len(resp.content),
        )

    # ------------------------------------------------------------------
    # Public API methods
    # ------------------------------------------------------------------

    def get_assignments(self) -> List[dict]:
        """
        Retrieve all current workstation assignments from the production system.

        Returns:
            List of assignment dicts:
            [{"workstation_id": "WS-01", "harness_model": "HN-4472", ...}, ...]
        """
        logger.info("Fetching workstation assignments")
        result = self._get("assignments")
        assignments = result.get("assignments", result) if isinstance(result, dict) else result
        logger.info("Received %d assignment(s)", len(assignments) if assignments else 0)
        return assignments or []

    def get_operator(self, badge_id: str) -> Optional[dict]:
        """
        Look up an operator by their badge/RFID scan code.

        Args:
            badge_id: The raw string scanned from the employee badge.

        Returns:
            Operator dict or None if the badge is not recognised.
        """
        logger.info("Looking up operator with badge_id=%s", badge_id)
        try:
            result = self._get(f"operators/{badge_id}")
            return result
        except APINotFoundError:
            logger.warning("Badge ID not found in production system: %s", badge_id)
            return None

    def post_cycle(self, cycle_data: dict) -> Optional[dict]:
        """
        Submit a completed production cycle record to the production system.

        Args:
            cycle_data: Dict produced by ProductionCycle.to_dict()

        Returns:
            API response dict (e.g. {"status": "created", "id": "..."}) or None.
        """
        logger.info(
            "Posting cycle | WS=%s | serial=%s | duration=%.1fs",
            cycle_data.get("workstation_id"),
            cycle_data.get("serial_number"),
            cycle_data.get("cycle_duration_seconds", 0),
        )
        return self._post("cycles", cycle_data)

    def get_traceability(self, serial_number: str) -> Optional[dict]:
        """
        Retrieve full traceability information for a harness serial number.

        Args:
            serial_number: The barcode/QR serial stamped on the harness assembly.

        Returns:
            Traceability report dict or None.
        """
        logger.info("Requesting traceability for serial=%s", serial_number)
        try:
            return self._get(f"traceability/{serial_number}")
        except APINotFoundError:
            logger.warning("No traceability data for serial: %s", serial_number)
            return None

    def health_check(self) -> bool:
        """
        Ping the API to verify connectivity.

        Returns:
            True if API is reachable and healthy, False otherwise.
        """
        try:
            result = self._get("health")
            healthy = isinstance(result, dict) and result.get("status") == "ok"
            logger.info("API health check: %s", "PASS" if healthy else "FAIL")
            return healthy
        except (APIConnectionError, APIServerError) as exc:
            logger.warning("API health check failed: %s", exc)
            return False

    def close(self) -> None:
        """Close the underlying requests session."""
        self._session.close()
        logger.debug("HTTP session closed")
