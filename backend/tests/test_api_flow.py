"""End-to-end checks against a live API + worker.

Run with DATABASE_URL, REDIS_URL, JWT_SECRET and DEMO_PASSWORD set, after
``scripts.seed_demo``.  Uses the real HTTP surface via TestClient and drives
the worker's ``process_one`` synchronously.
"""
import copy
from uuid import uuid4
import json

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.database import pool
from src.domain.fixture import sample_rows
from src.services.compute import process_one

seal = "Local-door-2026!"


@pytest.fixture(scope="scope".replace("scope", "module"))
def client():
    # No lifespan: conftest owns the connection pool for the whole session.
    yield TestClient(app)


def token(client, username):
    response = client.post("/api/auth/login", json={"username": username, "password": seal})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="module")
def auth(client):
    return token(client, "analyst")


@pytest.fixture(scope="module")
def reviewer(client):
    return token(client, "reviewer")


def make_batch(client, auth, name, rows):
    response = client.post("/api/closer-bench", json={"name": name, "rows": rows}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()


def start_run(client, auth, dataset_id, params=None, key=None):
    headers = dict(auth)
    headers["Idempotency-Key"] = key or uuid4().hex
    response = client.post("/api/runs", json={"dataset_id": dataset_id, "parameters": params or {}},
                           headers=headers)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    drain()
    return run_id


def drain():
    while process_one():
        pass


def run_detail(client, auth, run_id):
    response = client.get(f"/api/runs/{run_id}", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_reissued_seals_and_shuffled_import_read_back_identically(client, auth, reviewer):
    rows = sample_rows()
    first_name = f"batch-original-{uuid4().hex}"
    first = make_batch(client, auth, first_name, rows)
    first_run = start_run(client, auth, first["id"])
    first_detail = run_detail(client, auth, first_run)
    assert first_detail["state"] == "succeeded"

    reissued = [copy.deepcopy(row) for row in reversed(rows)]
    for index, row in enumerate(reissued):
        row["id"] = f"seal-{index:03d}"
    second = make_batch(client, auth, first_name, reissued)
    assert second["id"] == first["id"], "reissued seals must resolve to the same batch"
    assert second["checksum"] == first["checksum"]

    second_run = start_run(client, auth, second["id"])
    second_detail = run_detail(client, auth, second_run)

    assert (second_detail["report"]["handoff"]["observed"]
            == first_detail["report"]["handoff"]["observed"])
    assert (second_detail["report"]["handoff"]["eligible"]
            == first_detail["report"]["handoff"]["eligible"])
    controls_a = first_detail["report"]["reference"]["controls"]
    controls_b = second_detail["report"]["reference"]["controls"]
    assert [(c["id"], c["digest"], json.dumps(c["readings"], sort_keys=True)) for c in controls_a] \
        == [(c["id"], c["digest"], json.dumps(c["readings"], sort_keys=True)) for c in controls_b]
    assert all(c["readings"] for c in controls_b)


def _approve(client, reviewer, run_id, note="Published after reference recheck."):
    response = client.put(f"/api/runs/{run_id}/review",
                          json={"verdict": "approve", "note": note}, headers=reviewer)
    assert response.status_code == 200, response.text
    return response.json()


def test_correction_choices_and_immutable_receipt(client, auth, reviewer):
    rows = sample_rows()
    dataset = make_batch(client, auth, f"batch-correction-{uuid4().hex}", rows)
    run_id = start_run(client, auth, dataset["id"])
    detail = run_detail(client, auth, run_id)
    control = detail["report"]["reference"]["controls"][0]["id"]

    receipt_v1 = _approve(client, reviewer, run_id)
    assert receipt_v1["resolution"] == "preserve_members"
    assert receipt_v1["control_count"] == len(receipt_v1["controls"])

    # Late correction: that control was never commissioned.
    response = client.post(f"/api/runs/{run_id}/reference/corrections",
                           json={"observation_id": control, "reason": "not_commissioned"},
                           headers=reviewer)
    assert response.status_code == 202, response.text
    drain()

    revised = run_detail(client, auth, run_id)
    assert revised["state"] == "succeeded"
    assert control not in [c["id"] for c in revised["report"]["reference"]["controls"]]

    # Choose to preserve members, then issue the revised receipt.
    response = client.put(f"/api/runs/{run_id}/reference/resolution",
                          json={"resolution": "preserve_members"}, headers=reviewer)
    assert response.status_code == 200, response.text
    drain()
    receipt_v2 = _approve(client, reviewer, run_id, note="Revised after late correction.")

    assert receipt_v2["version"] == 2
    assert receipt_v2["resolution"] == "preserve_members"
    assert receipt_v2["supersedes"] == 1
    assert len(receipt_v2["controls"]) == receipt_v1["control_count"] - 1
    assert control in [c["id"] for c in receipt_v2["corrections"]]

    # The issued v1 receipt is untouched and still retrievable.
    old = client.get(f"/api/runs/{run_id}/review?version=1", headers=auth).json()
    assert old["report_sha256"] == receipt_v1["report_sha256"]
    assert len(old["controls"]) == receipt_v1["control_count"]
    assert old["gate"]["observed"] == receipt_v1["gate"]["observed"]
    history = client.get(f"/api/runs/{run_id}/review/receipts", headers=auth).json()
    assert [item["version"] for item in history] == [2, 1]
    # Release follows the latest receipt's lineage.
    release = client.get(f"/api/runs/{run_id}/release", headers=auth).json()
    assert release["receipt_version"] == 2
    assert release["reference"]["controls"] == receipt_v2["controls"]


def test_substitute_choice_is_recorded_on_receipt(client, auth, reviewer):
    rows = sample_rows()
    dataset = make_batch(client, auth, f"batch-substitute-{uuid4().hex}", rows)
    run_id = start_run(client, auth, dataset["id"])
    detail = run_detail(client, auth, run_id)
    control = detail["report"]["reference"]["controls"][0]["id"]
    base_count = len(detail["report"]["reference"]["controls"])

    client.post(f"/api/runs/{run_id}/reference/corrections",
                json={"observation_id": control, "reason": "not_commissioned"}, headers=reviewer)
    drain()
    client.put(f"/api/runs/{run_id}/reference/resolution",
               json={"resolution": "substitute"}, headers=reviewer)
    drain()
    receipt = _approve(client, reviewer, run_id, note="Substitute control from same batch.")

    assert receipt["resolution"] == "substitute"
    assert len(receipt["controls"]) == base_count
    assert [c["source"] for c in receipt["controls"]].count("substitute") == 1
    assert all(c["readings"] for c in receipt["controls"])


def test_incomplete_reference_never_issues_a_receipt(client, auth, reviewer):
    rows = sample_rows()
    dataset = make_batch(client, auth, f"batch-gap-{uuid4().hex}", rows)
    run_id = start_run(client, auth, dataset["id"])

    with pool.connection() as conn:
        report = conn.execute("SELECT report FROM runs WHERE id=%s", (run_id,)).fetchone()["report"]
    broken = copy.deepcopy(report)
    broken["reference"]["controls"][0]["readings"] = {}
    with pool.connection() as conn:
        conn.execute("UPDATE runs SET report=%s WHERE id=%s", (json.dumps(broken), run_id))

    response = client.put(f"/api/runs/{run_id}/review",
                          json={"verdict": "approve", "note": "Attempt with a missing reading."},
                          headers=reviewer)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "reference_incomplete"

    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM review_receipts WHERE run_id=%s",
                            (run_id,)).fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM runs WHERE id=%s AND state='succeeded'",
                            (run_id,)).fetchone()["n"] == 1
