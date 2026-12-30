"""End-to-end smoke test for a running Hookstream instance.

Usage:
    python scripts/smoke_test.py --api-url http://localhost:8000 \
        --api-key whk_... --endpoint-url http://localhost:9000/hook?fail=1

The script registers a webhook endpoint, publishes an event and polls the
delivery until it reaches a terminal state (or the timeout expires).
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import httpx


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _print_attempts(detail: dict) -> None:
    attempts = detail.get("attempts", [])
    if not attempts:
        print("  (no attempts yet)")
        return
    print("  attempts:")
    for attempt in attempts:
        print(
            f"    #{attempt['attempt_number']}: status={attempt['response_status']} "
            f"error={attempt['error']} duration_ms={attempt['duration_ms']}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Hookstream end-to-end smoke test")
    parser.add_argument("--api-url", default=os.getenv("SMOKE_API_URL", "http://localhost:8000"))
    parser.add_argument("--api-key", default=os.getenv("SMOKE_API_KEY", ""))
    parser.add_argument("--endpoint-url", required=True, help="Public/local URL that will receive webhooks")
    parser.add_argument("--event-type", default="smoke.test")
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()

    if not args.api_key:
        print("--api-key (or SMOKE_API_KEY) is required", file=sys.stderr)
        return 2

    api = args.api_url.rstrip("/")
    headers = _headers(args.api_key)
    client = httpx.Client(timeout=30.0)

    print(f"==> Creating endpoint for {args.endpoint_url}")
    response = client.post(
        f"{api}/v1/endpoints",
        headers=headers,
        json={"name": "smoke-test", "url": args.endpoint_url, "event_types": ["*"]},
    )
    if response.status_code != 201:
        print(f"Failed to create endpoint: HTTP {response.status_code} {response.text}", file=sys.stderr)
        return 1
    endpoint = response.json()
    print(f"    endpoint_id={endpoint['id']} secret={endpoint['secret'][:12]}...")

    print(f"==> Publishing event type '{args.event_type}'")
    response = client.post(
        f"{api}/v1/events",
        headers=headers,
        json={"type": args.event_type, "data": {"hello": "world", "source": "smoke_test"}},
    )
    if response.status_code not in (200, 201):
        print(f"Failed to publish event: HTTP {response.status_code} {response.text}", file=sys.stderr)
        return 1
    event = response.json()
    delivery_ids = event.get("delivery_ids", [])
    print(f"    event_id={event['id']} deliveries={len(delivery_ids)}")
    if not delivery_ids:
        print("No deliveries were created (is the endpoint enabled and matching the event type?)", file=sys.stderr)
        return 1

    delivery_id = delivery_ids[0]
    deadline = time.monotonic() + args.timeout
    detail: dict = {}
    last_status = None
    while time.monotonic() < deadline:
        response = client.get(f"{api}/v1/deliveries/{delivery_id}", headers=headers)
        if response.status_code != 200:
            print(f"Failed to fetch delivery: HTTP {response.status_code} {response.text}", file=sys.stderr)
            return 1
        detail = response.json()
        if detail["status"] != last_status:
            print(f"    delivery status: {detail['status']} (attempts: {detail['attempt_count']})")
            last_status = detail["status"]
        if detail["status"] in ("succeeded", "failed"):
            break
        time.sleep(1.0)

    print(f"==> Delivery {delivery_id}: {detail.get('status')}")
    _print_attempts(detail)
    if detail.get("last_error"):
        print(f"    last_error={detail['last_error']}")

    ok = detail.get("status") == "succeeded"
    print("==> SMOKE TEST PASSED" if ok else "==> SMOKE TEST FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
