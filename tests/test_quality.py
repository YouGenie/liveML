import json

import pytest

from app.classifier import Category
from pipeline import __main__ as workflow
from pipeline.quality import Observation, calculate, read_cases


def reference_observations(cases):
    return [
        Observation(
            case_id=case.id,
            category=case.category,
            status_code=case.status_code or 200,
            calls=int(case.status_code is None),
            latency_ms=5,
            request_id=f"fixture-{case.id}",
        )
        for case in cases
    ]


def test_quality_at_boundary_and_below():
    cases, policy = read_cases()
    observations = reference_observations(cases)
    for index in range(2):
        observations[index].category = Category.WIFI
    result = calculate(cases, observations, policy)
    assert result["passed"] and result["correct"] == 16
    observations[2].category = Category.WIFI
    assert not calculate(cases, observations, policy)["passed"]


@pytest.mark.parametrize("case_id", ["I01", "I02", "X01", "X02"])
def test_mandatory_cases_block_release(case_id):
    cases, policy = read_cases()
    observations = reference_observations(cases)
    for item in observations:
        if item.case_id == case_id:
            item.calls = 2
    result = calculate(cases, observations, policy)
    assert not result["passed"]
    assert result["mandatory_failure_ids"] == [case_id]


def test_gate_recomputes_report_and_rejects_stale_data(monkeypatch, tmp_path):
    cases, _policy = read_cases()
    current = {"prompt_name": "candidate", "eval_sha256": "matching"}
    monkeypatch.setattr(workflow, "inputs_for", lambda _: current)
    report = {
        "schema": 1,
        "backend": "lmstudio",
        "inputs": {**current, "commit": "a" * 40},
        "mlflow_run_id": "test-fixture",
        "observations": [item.model_dump(mode="json") for item in reference_observations(cases)],
        "summary": {"passed": False},
    }
    path = tmp_path / "predictions.json"
    path.write_text(json.dumps(report))
    assert workflow.gate(path)["passed"]
    report["inputs"]["eval_sha256"] = "stale"
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="stale"):
        workflow.gate(path)
    report["inputs"].update(current)
    report["observations"].pop()
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Incomplete"):
        workflow.gate(path)


def test_publish_blocks_failed_validation_and_immutable_files(tmp_path):
    path = tmp_path / "validation.json"
    workflow.write_json(path, {"passed": False})
    with pytest.raises(ValueError, match="No current successful validation"):
        workflow.publish(tmp_path, "rejected")
    with pytest.raises(FileExistsError):
        workflow.write_json(path, {"passed": True})
    assert json.loads(path.read_text()) == {"passed": False}
