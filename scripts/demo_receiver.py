"""Demo webhook receiver for local experiments.

Run with:
    uvicorn scripts.demo_receiver:app --host 0.0.0.0 --port 9000

Endpoint: POST /hook
    ?fail=N         return HTTP 500 for the first N attempts of each delivery
    DEMO_WEBHOOK_SECRET env var: when set, the receiver verifies the
                    X-Webhook-Signature header and reports signature_valid.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.security import verify_signature

app = FastAPI(title="Hookstream demo receiver")

_attempts: dict[str, int] = {}
_received: list[dict] = []


def _log(record: dict) -> None:
    print(json.dumps(record, ensure_ascii=False, default=str), flush=True)


@app.get("/")
async def index() -> dict:
    return {
        "service": "Hookstream demo receiver",
        "received_events": len(_received),
        "hint": "POST /hook?fail=2 simulates two failed attempts, then succeeds",
    }


@app.post("/hook")
async def hook(request: Request, fail: int = 0) -> JSONResponse:
    body = await request.body()
    headers = request.headers
    delivery_id = headers.get("x-webhook-delivery", "unknown")
    attempt = _attempts.get(delivery_id, 0) + 1
    _attempts[delivery_id] = attempt

    secret = os.getenv("DEMO_WEBHOOK_SECRET", "")
    timestamp = headers.get("x-webhook-timestamp", "")
    signature = headers.get("x-webhook-signature", "")
    signature_valid: bool | None = None
    if secret and timestamp and signature:
        try:
            signature_valid = verify_signature(secret, int(timestamp), body, signature)
        except ValueError:
            signature_valid = False

    try:
        payload = json.loads(body)
    except ValueError:
        payload = None

    record = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "delivery": delivery_id,
        "attempt": attempt,
        "event_id": headers.get("x-webhook-id"),
        "event_type": payload.get("type") if isinstance(payload, dict) else None,
        "signature_valid": signature_valid,
        "received_attempts": attempt,
    }

    if fail > 0 and attempt <= fail:
        record["result"] = f"simulated failure {attempt}/{fail} -> 500"
        _log(record)
        return JSONResponse(status_code=500, content={"detail": "simulated failure", "attempt": attempt})

    record["result"] = "accepted -> 200"
    _log(record)
    _received.append(record)
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "delivery": delivery_id,
            "attempt": attempt,
            "signature_valid": signature_valid,
        },
    )
