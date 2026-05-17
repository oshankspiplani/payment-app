

import logging
from typing import Any
import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://se-payment-verification-api.service.external.usea2.aws.prodigaltech.com"
TIMEOUT = 15  # seconds


class APIError(Exception):
    """Raised for all API failures (4xx, 5xx, network errors)."""

    def __init__(self, error_code: str, message: str, status_code: int = 0):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.status_code = status_code

    def __repr__(self):
        return f"APIError(code={self.error_code!r}, msg={self.message!r}, status={self.status_code})"


def _post(endpoint: str, payload: dict) -> dict:
    """
    POST to an endpoint. Returns parsed JSON on 200.
    Raises APIError on any failure.
    """
    url = f"{BASE_URL}{endpoint}"
    try:
        resp = requests.post(url, json=payload, timeout=TIMEOUT)
    except requests.exceptions.Timeout:
        raise APIError("timeout", "The request timed out. Please try again.", 0)
    except requests.exceptions.ConnectionError as e:
        raise APIError("connection_error", f"Could not connect to the server: {e}", 0)
    except requests.exceptions.RequestException as e:
        raise APIError("network_error", f"A network error occurred: {e}", 0)

    logger.debug("POST %s → %s: %s", url, resp.status_code, resp.text[:300])

    if resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            raise APIError("invalid_response", "Server returned an invalid response.", resp.status_code)


    try:
        body = resp.json()
        error_code = body.get("error_code", f"http_{resp.status_code}")
        message = body.get("message", f"HTTP {resp.status_code}")
    except ValueError:
        error_code = f"http_{resp.status_code}"
        message = f"HTTP {resp.status_code}: {resp.text[:200]}"

    raise APIError(error_code, message, resp.status_code)


def lookup_account(account_id: str) -> dict:
    """
    Look up an account by ID.
    Returns account data dict on success.
    Raises APIError on failure (including account_not_found).
    """
    return _post("/api/lookup-account", {"account_id": account_id})


def process_payment(payload: dict) -> dict:
    """
    Process a card payment.
    Returns result dict (with transaction_id) on success.
    Raises APIError on failure (invalid_card, invalid_cvv, etc.).
    """
    return _post("/api/process-payment", payload)
