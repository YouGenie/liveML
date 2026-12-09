import argparse
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient

from app.classifier import Classifier, LMStudioClassifier
from app.main import Version, create_app, studio_client
from pipeline.quality import CASE_FILE, POLICY_FILE, ROOT, Observation, calculate, file_hash, read_cases, read_json

PROMPTS = ("baseline", "candidate", "rollback_candidate", "regression")
RUNTIME = Path(os.environ.get("PROJECT_RUNTIME", ".runtime"))
RELEASES = Path(os.environ.get("RELEASE_DIR", str(RUNTIME / "releases")))
EXPERIMENT = "University IT ticket routing"


def checked_id(value: str) -> str:
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) is None:
        raise argparse.ArgumentTypeError("Use lowercase letters, digits, hyphens or underscores")
    return value


def prompt_file(name: str) -> Path:
    if name not in PROMPTS:
        raise ValueError("Unknown prompt")
    return ROOT / "prompts" / f"{name}.txt"


def source_hashes() -> dict:
    files = [ROOT / "requirements.txt"]
    for folder in ("app", "pipeline"):
        files.extend((ROOT / folder).rglob("*.py"))
    return {str(path.relative_to(ROOT)): file_hash(path) for path in sorted(files)}


def model_profile() -> dict:
    path = ROOT / os.environ.get("MODEL_PROFILE", "model_profile.json")
    profile = read_json(path)
    for field in ("id", "source", "filename", "sha256", "lm_studio", "runtime"):
        if not isinstance(profile.get(field), str) or not profile[field].strip():
            raise ValueError(f"model_profile is missing {field}")
    if not re.fullmatch(r"[a-f0-9]{64}", profile["sha256"]):
        raise ValueError("Expected the SHA-256 of the local model file")
    if not isinstance(profile.get("load"), dict):
        raise ValueError("Missing model load settings")
    required = {"temperature", "max_tokens", "seed"}
    generation = set(profile.get("generation", {}))
    if not required <= generation <= (required | {"reasoning_effort"}):
        raise ValueError("Model generation settings must include temperature, max_tokens and seed")
    return profile


def inputs_for(prompt: str) -> dict:
    _, policy = read_cases()
    return {
        "source_hashes": source_hashes(),
        "eval_sha256": file_hash(CASE_FILE),
        "eval_version": policy["eval_version"],
        "policy_sha256": file_hash(POLICY_FILE),
        "prompt_name": prompt,
        "prompt_sha256": file_hash(prompt_file(prompt)),
        "model": model_profile(),
    }


def current_commit() -> str:
    commit = os.environ.get("SOURCE_COMMIT")
    if not commit:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("SOURCE_COMMIT must contain the full Git SHA")
    return commit


def write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            # Linking atomically refuses to replace an already published result.
            os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def check_inputs(inputs: dict):
    expected = inputs_for(inputs["prompt_name"])
    for key, value in expected.items():
        if inputs.get(key) != value:
            raise ValueError(f"Inputs changed or report is stale: {key}")
    if not re.fullmatch(r"[a-f0-9]{40}", inputs.get("commit", "")):
        raise ValueError("Missing source commit")


def prepare(run_dir: Path, prompt: str):
    inputs = inputs_for(prompt)
    inputs["commit"] = current_commit()
    inputs["python_version"] = platform.python_version()
    inputs["libraries"] = {
        name: importlib.metadata.version(name)
        for name in ("fastapi", "httpx", "mlflow", "pydantic")
    }
    inputs["command"] = f"python -m pipeline run --run-id {run_dir.name} --prompt {prompt}"
    write_json(run_dir / "inputs.json", inputs)


class CountedClassifier:
    def __init__(self, adapter: Classifier):
        self.adapter = adapter
        self.calls = 0

    def classify(self, text: str):
        self.calls += 1
        return self.adapter.classify(text)


def run_cases(adapter: Classifier, inputs: dict, run_name: str, mlflow_api):
    cases, _policy = read_cases()
    counted = CountedClassifier(adapter)
    version = Version(
        version=run_name,
        commit=inputs["commit"],
        model=inputs["model"]["id"],
        prompt_version=inputs["prompt_name"],
    )
    observations = []
    trace_id = None
    with TestClient(create_app(counted, version)) as client:
        for index, case in enumerate(cases):
            start = perf_counter()
            previous_calls = counted.calls
            if index == 0:
                with mlflow_api.start_span(
                    name="classify_example_ticket", span_type="LLM",
                    run_id=mlflow_api.active_run().info.run_id,
                    attributes={"eval_case": case.id, "model": version.model}
                ) as span:
                    response = client.post("/predict", json={"text": case.text})
                    span.set_inputs({"text": case.text})
                    span.set_outputs({"status_code": response.status_code, **response.json()})
                    trace_id = span.trace_id
            else:
                response = client.post("/predict", json={"text": case.text})

            observations.append(Observation(
                case_id=case.id,
                category=response.json().get("category"),
                status_code=response.status_code,
                calls=counted.calls - previous_calls,
                latency_ms=round((perf_counter() - start) * 1000, 2),
                request_id=response.headers["X-Request-ID"],
            ))
    mlflow_api.flush_trace_async_logging()
    return observations, trace_id


def evaluate(run_dir: Path):
    import mlflow

    inputs = read_json(run_dir / "inputs.json")
    check_inputs(inputs)
    prompt = prompt_file(inputs["prompt_name"]).read_text(encoding="utf-8")
    mlflow.set_tracking_uri(os.environ.get("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000"))
    mlflow.set_experiment(EXPERIMENT)
    registry_name = f"ticket-router-{inputs['prompt_name']}"
    with mlflow.start_run(run_name=run_dir.name) as run, studio_client() as client:
        registered = mlflow.genai.register_prompt(name=registry_name, template=prompt)
        uri = f"prompts:/{registry_name}/{registered.version}"
        versioned_prompt = mlflow.genai.load_prompt(uri)
        if versioned_prompt.template != prompt:
            raise ValueError("Registry returned a different prompt")
        adapter = LMStudioClassifier(
            client, inputs["model"]["id"], versioned_prompt.template, inputs["model"]["generation"]
        )
        observations, trace_id = run_cases(adapter, inputs, run_dir.name, mlflow)
        cases, policy = read_cases()
        metrics = calculate(cases, observations, policy)
        report = {
            "schema": 1,
            "backend": "lmstudio",
            "inputs": inputs,
            "mlflow_run_id": run.info.run_id,
            "prompt_registry_uri": uri,
            "trace_id": trace_id,
            "observations": [item.model_dump(mode="json") for item in observations],
            "summary": metrics,
        }
        mlflow.log_params({
            "model": inputs["model"]["id"],
            "eval_version": inputs["eval_version"],
            **inputs["model"]["generation"],
        })
        mlflow.set_tags({
            "source_commit": inputs["commit"],
            "prompt_registry_uri": uri,
            "eval_sha256": inputs["eval_sha256"],
            "prompt_sha256": inputs["prompt_sha256"],
            "model_sha256": inputs["model"]["sha256"],
        })
        mlflow.log_metrics({key: metrics[key] for key in ("accuracy", "correct", "valid", "calls")})
        mlflow.log_dict(report, "predictions.json")
        mlflow.log_dict(inputs, "inputs.json")
        write_json(run_dir / "predictions.json", report)
    print(json.dumps({"run_id": run.info.run_id, "trace_id": trace_id, **metrics}, ensure_ascii=False))


def gate(report_file: Path) -> dict:
    report = read_json(report_file)
    if report["schema"] != 1 or report["backend"] != "lmstudio" or not report["mlflow_run_id"]:
        raise ValueError("Expected a complete LM Studio evaluation linked to MLflow")
    check_inputs(report["inputs"])
    observations = [Observation.model_validate(item) for item in report["observations"]]
    cases, policy = read_cases()
    result = calculate(cases, observations, policy)
    return {"report_sha256": file_hash(report_file), **result}


def validate(run_dir: Path) -> bool:
    result = gate(run_dir / "predictions.json")
    write_json(run_dir / "validation.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return result["passed"]


def publish(run_dir: Path, version: str):
    report_path = run_dir / "predictions.json"
    validation = read_json(run_dir / "validation.json")
    if not validation["passed"] or validation != read_back_metrics(report_path):
        raise ValueError("No current successful validation for this release")
    report = read_json(report_path)
    write_json(RELEASES / f"{version}.json", {
        "version": version,
        "inputs": report["inputs"],
        "mlflow_run_id": report["mlflow_run_id"],
        "prompt_registry_uri": report["prompt_registry_uri"],
        "trace_id": report["trace_id"],
        "gate": validation,
        "prompt": prompt_file(report["inputs"]["prompt_name"]).read_text(encoding="utf-8"),
    })


def read_back_metrics(report_path: Path) -> dict:
    result = gate(report_path)
    # JSON object keys are strings, including HTTP statuses.
    return json.loads(json.dumps(result))


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare, evaluate, validate and publish a ticket router")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "evaluate", "validate", "publish", "run"):
        sub = commands.add_parser(command)
        sub.add_argument("--run-id", type=checked_id, required=True)
        if command in {"prepare", "run"}:
            sub.add_argument("--prompt", choices=PROMPTS, required=True)
        if command in {"publish", "run"}:
            sub.add_argument("--release-id", type=checked_id)
    gate_cli = commands.add_parser("gate")
    gate_cli.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "gate":
            result = gate(args.report)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["passed"] else 1
        run_dir = RUNTIME / "runs" / args.run_id
        if args.command in {"prepare", "run"}:
            prepare(run_dir, args.prompt)
        if args.command in {"evaluate", "run"}:
            evaluate(run_dir)
        if args.command in {"validate", "run"} and not validate(run_dir):
            return 1
        if args.command == "publish" or (args.command == "run" and args.release_id):
            publish(run_dir, args.release_id or args.run_id)
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(f"pipeline: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
