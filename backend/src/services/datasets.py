"""Ingestion with content-addressed batch identity.

Seal IDs and import order are not part of a batch's identity.  Recovering the
same physical batch after reissued seals or a shuffled re-import resolves to the
same dataset row, so every existing run keeps the exact same observations.
"""
import hashlib
import json

from src.database import pool
from src.domain.algorithm import observation_digest
from src.domain.contract import MIN_ROWS, normalize
from src.errors import Problem
from src.models import audit, datasets


def content_identity(rows):
    """Batch identity from bench content: seal IDs and import order excluded."""
    return hashlib.sha256(
        json.dumps(
            sorted((observation_digest(row), row["baseline"]) for row in rows),
            separators=(",", ":"),
        ).encode(),
    ).hexdigest()


def prepare(data):
    try:
        rows = normalize([row.model_dump() for row in data.rows])
    except ValueError as error:
        raise Problem(422, "invalid_observations", str(error)) from None
    if len(rows) < MIN_ROWS:
        raise Problem(422, "insufficient_rows", f"This project requires at least {MIN_ROWS} observations.")
    return rows, content_identity(rows)


def ingest(data, actor_id):
    rows, checksum = prepare(data)
    with pool.connection() as conn:
        item, created = datasets.insert(conn, data.name, checksum, rows, actor_id)
        if not created and item["checksum"] != checksum:
            raise Problem(409, "dataset_name_conflict",
                          "That name already identifies different observations.")
        if created:
            audit.record(conn, actor_id, "dataset.ingested", item["id"],
                         {"rows": len(rows), "checksum": checksum})
    return item


def detail(dataset_id):
    with pool.connection() as conn:
        record = datasets.retrieve(conn, dataset_id)
    if record is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return {**record, "preview": record["rows"][:5]}


def list_batches(limit, offset):
    with pool.connection() as conn:
        return datasets.latest(conn, limit, offset)
