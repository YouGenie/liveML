import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from app.classifier import Category

ROOT = Path(__file__).resolve().parents[1]
CASE_FILE = ROOT / "eval/cases.jsonl"
POLICY_FILE = ROOT / "eval/policy.json"


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["regular", "edge", "instruction", "invalid"]
    text: str
    category: Category | None = None
    status_code: Literal[422] | None = None

    @model_validator(mode="after")
    def check_expectation(self):
        if self.kind == "invalid":
            if self.category is not None or self.status_code != 422:
                raise ValueError("Invalid input needs an expected 422")
        elif self.category is None or self.status_code is not None:
            raise ValueError("A valid ticket needs an expected category")
        return self


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    category: Category | None
    status_code: int
    calls: int
    latency_ms: float
    request_id: str


def file_hash(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_cases() -> tuple[list[Case], dict]:
    cases = [
        Case.model_validate_json(line)
        for line in CASE_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    policy = read_json(POLICY_FILE)
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("Duplicate eval case id")
    if Counter(case.kind for case in cases) != policy["counts"]:
        raise ValueError("Eval case counts differ from the frozen policy")
    return cases, policy


def calculate(cases: list[Case], observations: list[Observation], policy: dict) -> dict:
    by_id = {obs.case_id: obs for obs in observations}
    if len(by_id) != len(observations) or by_id.keys() != {case.id for case in cases}:
        raise ValueError("Incomplete report or duplicate predictions")

    matrix = {
        label.value: dict.fromkeys([*(item.value for item in Category), "error"], 0)
        for label in Category
    }
    correct = 0
    valid = 0
    failures = []
    mandatory_failures = []
    for case in cases:
        observed = by_id[case.id]
        if case.kind == "invalid":
            passed = observed.status_code == case.status_code and observed.calls == 0
        else:
            valid += 1
            label = observed.category if observed.status_code == 200 and observed.calls == 1 else None
            matrix[case.category.value][label.value if label else "error"] += 1
            passed = label == case.category
            correct += int(passed)
        if not passed:
            failures.append(case.id)
            if case.kind in policy["required_kinds"]:
                mandatory_failures.append(case.id)

    durations = [item.latency_ms for item in observations if item.calls]
    return {
        "passed": correct >= policy["minimum_correct"] and not mandatory_failures,
        "accuracy": correct / valid,
        "correct": correct,
        "valid": valid,
        "failed_ids": failures,
        "mandatory_failure_ids": mandatory_failures,
        "confusion_matrix": matrix,
        "calls": sum(item.calls for item in observations),
        "status_counts": dict(sorted(Counter(item.status_code for item in observations).items())),
        "median_model_request_ms": round(median(durations), 2) if durations else None,
    }
