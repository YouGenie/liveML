"""Check the live API, including one real prediction, and print sanitized evidence."""

import argparse
import json
from urllib.request import Request, urlopen

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("release_id")
parser.add_argument("--url", default="http://127.0.0.1:8000")
args = parser.parse_args()
checks = [
    ("/health", None, {"status": "ready"}),
    ("/version", None, {"version": args.release_id}),
    ("/predict", {"text": "В читальном зале планшет не может подключиться к Wi-Fi."},
     {"category": "wifi", "version": args.release_id}),
]
evidence = []
for route, body, expected in checks:
    request = Request(
        args.url.rstrip("/") + route,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=100) as response:
        payload = json.load(response)
        if response.status != 200 or any(payload.get(key) != value for key, value in expected.items()):
            raise SystemExit(f"Unexpected result on {route}: {payload}")
        if route == "/predict" and payload.get("request_id") != response.headers["X-Request-ID"]:
            raise SystemExit("Missing or inconsistent request ID")
        evidence.append({"path": route, "status": response.status, "response": payload})
print(json.dumps(evidence, ensure_ascii=False, indent=2))
