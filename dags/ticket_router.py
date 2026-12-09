import hashlib
import subprocess
from datetime import datetime, timezone

from airflow.sdk import dag, get_current_context, task

PIPELINE = ["/opt/project/bin/python", "-m", "pipeline"]


@dag(
    dag_id="ticket_router_release",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule=None,
    catchup=False,
    max_active_runs=1,
)
def ticket_router_release():
    @task
    def prepare() -> dict:
        run = get_current_context()["dag_run"]
        conf = run.conf or {}
        run_id = "dag-" + hashlib.sha256(run.run_id.encode()).hexdigest()[:20]
        prompt = conf.get("prompt", "candidate")
        release_id = conf.get("release_id", run_id)
        subprocess.run(
            [*PIPELINE, "prepare", "--run-id", run_id, "--prompt", prompt],
            check=True,
        )
        return {"run_id": run_id, "release_id": release_id}

    @task
    def evaluate(inputs: dict) -> dict:
        subprocess.run([*PIPELINE, "evaluate", "--run-id", inputs["run_id"]], check=True)
        return inputs

    @task
    def validate(inputs: dict) -> dict:
        subprocess.run([*PIPELINE, "validate", "--run-id", inputs["run_id"]], check=True)
        return inputs

    @task
    def publish(inputs: dict):
        subprocess.run(
            [*PIPELINE, "publish", "--run-id", inputs["run_id"], "--release-id", inputs["release_id"]],
            check=True,
        )

    publish(validate(evaluate(prepare())))


ticket_router_release()
