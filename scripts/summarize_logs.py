"""Summarize request records emitted by the API."""

import json
import sys
from collections import Counter
from statistics import median

records = []
for line in sys.stdin:
    offset = line.find('{"request_id"')
    if offset >= 0:
        records.append(json.loads(line[offset:]))
if not records:
    raise SystemExit("No request records found")
predictions = [item["duration_ms"] for item in records if item["input_chars"] is not None]
print(json.dumps({
    "requests": len(records),
    "versions": dict(Counter(item["version"] for item in records)),
    "status_counts": dict(Counter(item["status"] for item in records)),
    "median_ms": round(median(item["duration_ms"] for item in records), 2),
    "max_ms": max(item["duration_ms"] for item in records),
    "model_requests": len(predictions),
    "median_model_request_ms": round(median(predictions), 2) if predictions else None,
}, ensure_ascii=False, indent=2))
