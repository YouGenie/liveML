"""Record the actual GGUF and runtime after a model has been loaded."""

import argparse
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("gguf", type=Path)
parser.add_argument("--id", required=True)
parser.add_argument("--source", required=True)
parser.add_argument("--studio", required=True)
parser.add_argument("--runtime", required=True)
parser.add_argument("--reasoning-effort", choices=["none"])
parser.add_argument("--context", type=int, default=2048)
parser.add_argument("--gpu-offload", choices=["full", "cpu"], required=True)
args = parser.parse_args()
with args.gguf.open("rb") as file:
    if file.read(4) != b"GGUF":
        parser.error("Expected a complete GGUF model file")
    file.seek(0)
    checksum = hashlib.file_digest(file, "sha256").hexdigest()
generation = {"temperature": 0.0, "max_tokens": 128, "seed": 42}
if args.reasoning_effort:
    generation["reasoning_effort"] = args.reasoning_effort
print(json.dumps({
    "id": args.id,
    "source": args.source,
    "filename": args.gguf.name,
    "sha256": checksum,
    "lm_studio": args.studio,
    "runtime": args.runtime,
    "load": {"context": args.context, "gpu_offload": args.gpu_offload, "thinking": False},
    "generation": generation,
}, ensure_ascii=False, indent=2))
