"""Send locally decoded parcel identifiers to the configured inspection API."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import requests

from backend.app.qr_contract import PUBLIC_ID
from qr.dynamic import Scan


class ResolutionUnavailable(RuntimeError):
    """The caller must hold the operation and retry only with the same identities."""


class MeasurementUnavailable(RuntimeError):
    """Persistence is unconfirmed or the caller's original evidence deadline expired."""


class InspectionClient:
    def __init__(self, api_base_url: str, machine_token: str, *, timeout_s: float = 2, clock=monotonic):
        parsed = urlsplit(api_base_url)
        if (parsed.scheme not in ("https", "http") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "?" in api_base_url or "#" in api_base_url
                or (parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"))
                or parsed.path.rstrip("/") != "/api/v1"):
            raise ValueError("configure an HTTPS inspection API or a loopback HTTP API at /api/v1")
        self.base_url = api_base_url.rstrip("/")
        self._token = machine_token
        self.timeout = timeout_s
        self._clock = clock

    def _submit(self, inspection_id: UUID, operation_id: UUID, endpoint: str, data: dict, timeout: float) -> dict | None:
        response = requests.post(
            f"{self.base_url}/inspections/{inspection_id}/{endpoint}", json=data,
            headers={"Authorization": f"Bearer {self._token}", "Idempotency-Key": str(operation_id)},
            timeout=timeout, allow_redirects=False,
        )
        if response.status_code == 200:
            result = response.json()
            if isinstance(result, dict) and result.get("id") == str(inspection_id):
                return result
        return None

    def resolve_qr(
        self, inspection_id: UUID, operation_id: UUID, scan: Scan, *,
        source: Literal["SIMULATED", "CAMERA"], frame_id: UUID | None = None,
        revision: int | None = None,
    ) -> dict:
        inspection_id = UUID(str(inspection_id))
        if scan.status == "VALID":
            if not scan.public_id or not PUBLIC_ID.fullmatch(scan.public_id):
                raise ValueError("resolution requires a locally validated public ID")
            body = {"public_id": scan.public_id}
        else:
            body = {"failure": scan.status}
        body["source"] = source
        if frame_id is not None:
            body["frame_id"] = str(frame_id)
        if revision is not None:
            body["revision"] = revision
        try:
            result = self._submit(inspection_id, operation_id, "resolve-qr", body, self.timeout)
            if result is not None:
                return result
        except (requests.RequestException, ValueError):
            raise ResolutionUnavailable("QR resolution was not acknowledged") from None
        raise ResolutionUnavailable("QR resolution was not acknowledged")

    def persist_measurement(self, inspection_id: UUID, operation_id: UUID, measurement: dict, *,
                            tracking_id: UUID, evidence_deadline: float) -> dict:
        """Retry one interrupted HTTP call within the original monotonic deadline."""
        try:
            for attempt in range(2):
                remaining = evidence_deadline - self._clock()
                if remaining <= 0:
                    raise MeasurementUnavailable("measurement evidence expired")
                try:
                    result = self._submit(UUID(str(inspection_id)), operation_id, "measurements", measurement,
                                          min(self.timeout, remaining))
                    break
                except (requests.ConnectionError, requests.Timeout):
                    if attempt == 1:
                        raise
            if self._clock() >= evidence_deadline:
                raise MeasurementUnavailable("measurement evidence expired")
            if result and result.get("persisted") is True and result.get("stable") is True:
                fields = ("session_token", "scale_cycle_token", "sample_token", "evidence_source")
                correlated = all(result[field] == measurement[field] for field in fields)
                same_weight = Decimal(result["measured_weight_g"]) == Decimal(measurement["measured_weight_g"])
                same_tracking = UUID(result["tracking_id"]) == tracking_id
                capture = datetime.fromisoformat(measurement["captured_at"])
                acknowledged_capture = datetime.fromisoformat(result["captured_at"])
                same_capture = (capture.utcoffset() is not None and acknowledged_capture.utcoffset() is not None
                                and capture == acknowledged_capture)
                mode = {"SIMULATED": "SIMULATED", "SENSOR": "PHYSICAL"}[measurement["evidence_source"]]
                if (correlated and same_weight and same_tracking and same_capture and result["evidence_mode"] == mode
                        and UUID(result["inspection_id"]) == inspection_id):
                    UUID(result["measurement_id"])
                    return result
        except (requests.RequestException, ValueError, KeyError, TypeError, InvalidOperation):
            raise MeasurementUnavailable("measurement persistence was not acknowledged") from None
        raise MeasurementUnavailable("measurement persistence was not acknowledged")

    def unfinished_inspection(self) -> dict | None:
        try:
            response = requests.get(
                f"{self.base_url}/inspections/unfinished", headers={"Authorization": f"Bearer {self._token}"},
                timeout=self.timeout, allow_redirects=False,
            )
            if response.status_code == 200:
                result = response.json()
                if result is None or isinstance(result, dict):
                    return result
        except (requests.RequestException, ValueError):
            raise ResolutionUnavailable("unfinished inspection could not be read") from None
        raise ResolutionUnavailable("unfinished inspection could not be read")
