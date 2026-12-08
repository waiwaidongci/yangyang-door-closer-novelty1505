import hashlib
import json
import logging

from src.database import pool
from src.domain import algorithm, decision
from src.domain.contract import Parameters
from src.models import audit, datasets, reviews, runs


logger = logging.getLogger(__name__)


def content_checksum(rows):
    """Checksum over measurement content only: seal IDs and row order excluded."""
    canonical = sorted(
        (algorithm.observation_digest(row), row["baseline"]) for row in rows
    )
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()


def report_sha256(report):
    """Hash the report body, excluding the hash field itself."""
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()


def build_report(rows, parameters, corrections, resolution):
    result = algorithm.evaluate(rows, parameters, corrections, resolution)
    records = result["records"]
    if not records or any(set(record) != set(records[0]) for record in records):
        raise ValueError("Calculation returned inconsistent output rows.")
    report = {
        "dataset_sha256": content_checksum(rows),
        "observations": len(rows),
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
        "handoff": decision.handoff(result, result["reference"]),
        "reference": result["reference"],
        "artifact": {"columns": list(records[0]), "records": records},
    }
    json.dumps(report, allow_nan=False)
    report["report_sha256"] = report_sha256(report)
    return report


def process_one():
    with pool.connection() as conn:
        job = runs.claim(conn)
        if job is None:
            return False
        dataset = datasets.retrieve(conn, job["dataset_id"])
        corrections = [
            {"id": row["observation_id"], "reason": row["reason"],
             "actor": row["actor"], "created_at": row["created_at"].isoformat()}
            for row in reviews.corrections(conn, job["id"])
        ]
        active = reviews.resolution(conn, job["id"])
    resolution = active["resolution"] if active else algorithm.RESOLUTION_PRESERVE
    report = None
    failure = None
    try:
        parameters = Parameters.model_validate(job["parameters"])
        report = build_report(dataset["rows"], parameters, corrections, resolution)
        json.dumps(report, allow_nan=False)
        report["report_sha256"] = report_sha256(report)
    except ValueError as error:
        failure = str(error)[:300]
        report = None
    except Exception:
        logger.exception("Run %s failed", job["id"])
        failure = "Calculation failed. Review the runtime log and submit a new run."
        report = None
    with pool.connection() as conn:
        saved = runs.finish(conn, job["id"], job["claim_token"], report, failure)
        if saved:
            audit.record(conn, job["created_by"], "run.failed" if failure else "run.succeeded",
                         job["id"], {"attempt": job["attempts"]})
    return True
