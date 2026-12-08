from src.cache import wake_worker
from src.database import pool
from src.domain.algorithm import RESOLUTION_LABELS, RESOLUTION_PRESERVE
from src.errors import Problem
from src.models import audit, datasets, reviews, runs


def submit(data, actor_id, key):
    with pool.connection() as conn:
        if datasets.retrieve(conn, data.dataset_id) is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        run, created = runs.enqueue(conn, data, actor_id, key)
        if run["dataset_id"] != data.dataset_id or run["parameters"] != data.parameters.model_dump():
            raise Problem(409, "request_key_conflict", "Use a different idempotency key for this run.")
        if created:
            audit.record(conn, actor_id, "run.queued", run["id"], {"dataset_id": str(data.dataset_id)})
    if created:
        wake_worker()
    return run


def _corrections(conn, run_id):
    return [
        {"id": row["observation_id"], "reason": row["reason"], "actor": row["actor"],
         "created_at": row["created_at"]}
        for row in reviews.corrections(conn, run_id)
    ]


def _resolution_view(conn, run_id, reference=None):
    active = reviews.resolution(conn, run_id)
    choice = active["resolution"] if active else (reference or {}).get("resolution", RESOLUTION_PRESERVE)
    return {
        "run_id": run_id,
        "resolution": choice,
        "resolution_label": RESOLUTION_LABELS[choice],
        "actor": active["actor"] if active else None,
        "created_at": active["created_at"] if active else None,
    }


def detail(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        reference = (run["report"] or {}).get("reference") or {}
        corrections = _corrections(conn, run_id)
        resolution = _resolution_view(conn, run_id, reference)
        receipt = reviews.latest_receipt(conn, run_id)
    return {
        "id": run["id"], "dataset_id": run["dataset_id"], "state": run["state"],
        "parameters": run["parameters"], "attempts": run["attempts"],
        "created_at": run["created_at"], "finished_at": run["finished_at"],
        "failure": run["failure"],
        "report": {**(run["report"] or {}), "reference": reference} if run["report"] else None,
        "corrections": corrections,
        "resolution": resolution,
        "review_version": receipt["version"] if receipt else None,
    }


def list_runs(state, limit, offset):
    with pool.connection() as conn:
        return runs.latest(conn, state.value if state else None, limit, offset)


def reference_review(run_id):
    """Controls, their original readings, corrections and the chosen resolution."""
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        reference = (run["report"] or {}).get("reference") or {}
        corrections = _corrections(conn, run_id)
        resolution = _resolution_view(conn, run_id, reference)
    return {"run_id": run_id, "state": run["state"], "reference": reference,
            "corrections": corrections, "resolution": resolution}
