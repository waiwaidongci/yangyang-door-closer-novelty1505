"""Reference-closer review: corrections, resolutions, and immutable receipts."""
import hashlib
import json

from src.database import pool
from src.domain.algorithm import RESOLUTION_LABELS, RESOLUTION_PRESERVE, RESOLUTIONS
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, datasets, reviews, runs


def report_sha256(report):
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _corrections(conn, run_id):
    return [
        {"id": row["observation_id"], "reason": row["reason"],
         "actor": row["actor"], "created_at": row["created_at"]}
        for row in reviews.corrections(conn, run_id)
    ]


def _reference(report):
    """A receipt is only valid if every handed-off control carries its readings."""
    reference = (report or {}).get("reference") or {}
    controls = reference.get("controls") or []
    if not controls:
        raise Problem(409, "reference_incomplete",
                      "The review would hand off no reference controls.")
    for control in controls:
        readings = control.get("readings") or {}
        if control.get("margin") is None or not readings:
            raise Problem(409, "reference_incomplete",
                          "The review would hand off a control without bench readings.")
    return reference


def _payload(receipt):
    """Hand back a receipt exactly as it was issued, in its original order."""
    report = receipt["report"]
    controls = report["reference"]["controls"]
    return {
        "run_id": receipt["run_id"],
        "version": receipt["version"],
        "reviewer": receipt["reviewer"],
        "verdict": receipt["verdict"],
        "note": receipt["note"],
        "resolution": receipt["resolution"],
        "resolution_label": RESOLUTION_LABELS.get(receipt["resolution"]),
        "dataset_sha256": receipt["dataset_sha256"],
        "report_sha256": receipt["report_sha256"],
        "gate": report["handoff"],
        "controls": controls,
        "control_count": len(controls),
        "corrections": report["reference"]["corrected"],
        "created_at": receipt["created_at"],
        "supersedes": receipt["version"] - 1 if receipt["version"] > 1 else None,
    }


def read(run_id, version=None):
    """The latest receipt, or a specific numbered version, verbatim."""
    with pool.connection() as conn:
        receipt = (reviews.receipt(conn, run_id, version) if version is not None
                   else reviews.latest_receipt(conn, run_id))
    if receipt is None:
        raise Problem(404, "review_missing", "The run has no final review.")
    return _payload(receipt)


def history(run_id):
    with pool.connection() as conn:
        records = reviews.receipts(conn, run_id)
    if not records:
        raise Problem(404, "review_missing", "The run has no final review.")
    return [_payload(record) for record in records]


def correct(run_id, actor_id, data):
    """Record a late bench correction and re-run for re-review.

    Reasons: not_commissioned removes the closer; measurement_wrong re-reads it
    as an incoming sample.  Either way the run recalculates before review.
    """
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] == RunState.RUNNING:
            raise Problem(409, "run_busy", "Wait for the current calculation to finish.")
        dataset = datasets.retrieve(conn, run["dataset_id"])
        target = next((row for row in dataset["rows"] if row["id"] == data.observation_id), None)
        if target is None:
            raise Problem(422, "observation_missing",
                          "That observation is not part of this run's batch.")
        if not target["baseline"]:
            raise Problem(422, "not_a_reference_closer",
                          "Corrections apply to commissioned reference closers only.")
        reviews.add_correction(conn, run_id, data.observation_id, data.reason, actor_id)
        audit.record(conn, actor_id, "reference.corrected", run_id,
                     {"observation_id": data.observation_id, "reason": data.reason})
        prior = reviews.latest_receipt(conn, run_id)
        # A corrected batch always recalculates; the previous receipt stays readable.
        conn.execute(
            """UPDATE runs SET state='queued', report=NULL, failure=NULL, finished_at=NULL,
            attempts=0, claim_token=NULL, lease_until=NULL
            WHERE id=%s AND state IN ('succeeded','failed')""", (run_id,),
        )
        corrections = _corrections(conn, run_id)
    return {"run_id": run_id, "corrections": corrections,
            "prior_receipt_version": prior["version"] if prior else None,
            "recalculated": True}


def set_resolution(run_id, actor_id, data):
    """Choose how a corrected holdout is repaired; the choice appears on receipts.

    ``preserve_members`` (default) keeps the surviving control closers.
    ``substitute`` refills the vacated slots from the same batch.  The choice
    is snapshotted per receipt and never rewrites an issued one.
    """
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        reviews.set_resolution(conn, run_id, data.resolution, actor_id)
        audit.record(conn, actor_id, "reference.resolution", run_id,
                     {"resolution": data.resolution})
        if run["state"] in (RunState.SUCCEEDED, RunState.FAILED):
            conn.execute(
                """UPDATE runs SET state='queued', report=NULL, failure=NULL, finished_at=NULL,
                attempts=0, claim_token=NULL, lease_until=NULL WHERE id=%s""", (run_id,),
            )
            requeued = True
        else:
            requeued = False
        record = reviews.resolution(conn, run_id)
    return {"run_id": run_id, "resolution": record["resolution"],
            "resolution_label": RESOLUTION_LABELS[record["resolution"]],
            "actor": record["actor"], "created_at": record["created_at"],
            "requeued": requeued}


def decide(run_id, actor_id, data):
    """Issue the next numbered receipt; earlier receipts are never modified."""
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != RunState.SUCCEEDED:
            raise Problem(409, "run_not_complete", "Review requires a successful run.")
        _reference(run["report"])
        if data.verdict == Verdict.APPROVE and not run["report"]["handoff"]["eligible"]:
            raise Problem(409, "gate_not_met", "The reported value did not meet the handoff rule.")
        latest = reviews.latest_receipt(conn, run_id)
        if (latest is not None and latest["verdict"] == data.verdict and latest["note"] == data.note
                and latest["report_sha256"] == run["report"].get("report_sha256")
                and latest["resolution"] == _active_resolution(conn, run_id)):
            return _payload(latest)
        resolution = _active_resolution(conn, run_id)
        version = (latest["version"] + 1) if latest else 1
        receipt = reviews.create_receipt(
            conn, run_id, version, actor_id, data, resolution,
            run["report"]["dataset_sha256"], report_sha256(run["report"]), run["report"],
        )
        audit.record(conn, actor_id, "review.finalized", run_id,
                     {"verdict": data.verdict.value, "version": version, "resolution": resolution})
        return _payload(receipt)


def _active_resolution(conn, run_id):
    active = reviews.resolution(conn, run_id)
    if active is None:
        return RESOLUTION_PRESERVE
    return active["resolution"] if active["resolution"] in RESOLUTIONS else RESOLUTION_PRESERVE
