"""Learn a door-closing novelty envelope from commissioned bench devices.

Reference controls (the holdout used for acceptance) are chosen from the
measurement content itself, never from row position or observation IDs.  A
batch that is imported in a different order, or whose seal IDs are reissued,
therefore keeps exactly the same control closers, the same holdout readings and
the same handoff conclusion.
"""
import hashlib

import numpy as np
from sklearn.metrics import pairwise_distances_argmin_min
from sklearn.preprocessing import RobustScaler
from sklearn.svm import OneClassSVM

from src.domain.numeric import matrix, number


CHANNELS = ("closing_ms", "rebound_deg", "latch_force_n")
HOLDOUT_BUCKETS = 5
MIN_CONTROLS = 3

RESOLUTION_SUBSTITUTE = "substitute"
RESOLUTION_PRESERVE = "preserve_members"
RESOLUTIONS = (RESOLUTION_SUBSTITUTE, RESOLUTION_PRESERVE)
RESOLUTION_LABELS = {
    RESOLUTION_SUBSTITUTE: "补入同批新件，保持对照名额",
    RESOLUTION_PRESERVE: "保留原成员关系，减少对照人数",
}


def canonical_number(value):
    """Round-trip exact decimal form so equal measurements hash equally."""
    return format(float(value), ".17g")


def observation_digest(row):
    """Content identity of a closer bench record, independent of its seal ID."""
    payload = "|".join(canonical_number(row[field]) for field in CHANNELS)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def readings(row):
    """The original recorded bench readings for a reference closer."""
    return {field: row[field] for field in CHANNELS} | {"baseline": row["baseline"]}


def _rank(indices, rows, digests):
    # Digest first, ID only to make identical measurements deterministic.
    return sorted(indices, key=lambda index: (digests[index], rows[index]["id"]))


def _is_holdout(digest, baseline=1):
    # Baseline closers and incoming samples never share a bucket, so re-reading
    # a corrected closer as incoming cannot pull it back into the holdout.
    return int(digest[:16], 16) % HOLDOUT_BUCKETS == (0 if baseline else 1)


def control_members(rows, reference):
    """Pick controls by content digest, with a deterministic floor.

    Hash buckets are local: removing one corrected closer never changes which
    of the other reference closers belongs to the holdout.
    """
    digests = {index: observation_digest(rows[index]) for index in reference}
    ranked = _rank(reference, rows, digests)
    members = [index for index in ranked
               if rows[index]["baseline"] and _is_holdout(digests[index], rows[index]["baseline"])]
    if len(members) < MIN_CONTROLS:
        chosen = set(members)
        members.extend(index for index in ranked
                       if index not in chosen and rows[index]["baseline"])
        members = members[:MIN_CONTROLS]
    return _rank(members, rows, digests)


def _corrected_map(rows, corrections):
    by_id = {row["id"]: row for row in rows}
    corrected = []
    for correction in corrections:
        row = by_id.get(correction["id"])
        if row is None:
            raise ValueError(f"Correction refers to unknown observation {correction['id']}.")
        if not row["baseline"]:
            raise ValueError(f"Observation {correction['id']} is not a commissioned reference closer.")
        if row["id"] in {item["id"] for item in corrected}:
            continue
        entry = {
            "id": row["id"],
            "digest": observation_digest(row),
            "readings": readings(row),
            "reason": correction.get("reason", "not_commissioned"),
        }
        for field in ("actor", "created_at"):
            if field in correction:
                entry[field] = correction[field]
        corrected.append(entry)
    return corrected


def apply_corrections(rows, corrections):
    """Apply late corrections before fitting.

    ``not_commissioned`` removes the closer from the batch entirely.
    ``measurement_wrong`` keeps it but re-reads it as an incoming sample.
    """
    kinds = {correction["id"]: correction["reason"] for correction in corrections}
    result = []
    for row in rows:
        reason = kinds.get(row["id"])
        if reason == "not_commissioned":
            continue
        if reason == "measurement_wrong" and row["baseline"]:
            result.append({**row, "baseline": 0})
        else:
            result.append(row)
    return result


def evaluate(rows, params, corrections=(), resolution=RESOLUTION_PRESERVE):
    """Fit the envelope and return metrics plus reference-control lineage.

    ``rows`` may already carry late corrections (reference closers reclassified
    as not commissioned).  Uncorrected rows are the same rows; the original
    membership is then diffed out explicitly so a preserve-members decision can
    keep the surviving control closers instead of re-selecting a new holdout.
    """
    if resolution not in RESOLUTIONS:
        raise ValueError("Unknown reference-control resolution.")
    prior_rows = rows
    corrected = _corrected_map(prior_rows, corrections)
    corrected_ids = {item["id"] for item in corrected}
    # Nominal membership comes from the uncorrected batch.  Corrections are
    # filled in later by ID so the control lineage survives index shifts.
    nominal_order = list(prior_rows)
    rows = apply_corrections(rows, corrected)

    bench = matrix(rows, CHANNELS)
    reference = np.array(
        [index for index, row in enumerate(rows) if row["baseline"]], dtype=int,
    )
    inspection = np.array([index for index, row in enumerate(rows) if not row["baseline"]], dtype=int)
    if len(reference) < 25 or len(inspection) < 3:
        raise ValueError("At least 25 reference closers and three incoming closers are required.")

    prior_controls = [
        nominal_order[index]["id"] for index in control_members(
            nominal_order, [index for index, row in enumerate(nominal_order) if row["baseline"]],
        )
    ]
    original_quota = len(prior_controls)
    by_id = {row["id"]: index for index, row in enumerate(rows)}
    controls = [by_id[closer] for closer in prior_controls
                if closer not in corrected_ids and closer in by_id]
    if resolution == RESOLUTION_SUBSTITUTE and len(controls) < original_quota:
        digests = {index: observation_digest(rows[index]) for index in reference}
        chosen = set(controls)
        candidates = _rank((int(index) for index in reference if index not in chosen), rows, digests)
        controls.extend(candidates[:original_quota - len(controls)])
    if not controls:
        raise ValueError("No reference controls remain after applying corrections.")

    control_set = set(controls)
    fit = [int(index) for index in reference if index not in control_set]
    digests = {index: observation_digest(rows[index]) for index in reference}
    fit = np.array(_rank(fit, rows, digests), dtype=int)
    controls = _rank(controls, rows, digests)
    if len(np.unique(bench[fit], axis=0)) < 8:
        raise ValueError("Reference closers have insufficient distinct measurements.")

    scale = RobustScaler().fit(bench[fit])
    transformed = scale.transform(bench)
    gamma = 1 / (4 * len(CHANNELS))
    model = OneClassSVM(kernel="rbf", nu=params.nu, gamma=gamma, max_iter=12_000).fit(transformed[fit])
    if model.fit_status_ != 0:
        raise ValueError("The reference envelope did not converge. Check the reference closer bench data.")
    controls_margin = model.decision_function(transformed[controls])
    test = model.decision_function(transformed[inspection])
    nearest, distances = pairwise_distances_argmin_min(transformed[inspection], model.support_vectors_)
    support = fit[model.support_]

    accepted = controls_margin >= 0
    prior_members = set(prior_controls)
    control_records = [
        {
            "id": rows[index]["id"],
            "digest": observation_digest(rows[index]),
            "readings": readings(rows[index]),
            "margin": number(margin),
            "accepted": bool(is_accepted),
            "source": "holdout" if rows[index]["id"] in prior_members else "substitute",
        }
        for index, margin, is_accepted in zip(controls, controls_margin, accepted)
    ]
    corrected_records = [
        {**item, "was_control": item["id"] in prior_members} for item in corrected
    ]

    return {
        "metrics": {
            "reference_acceptance": number(np.mean(accepted)),
            "incoming_review_fraction": number(np.mean(test < 0)),
            "support_vector_count": len(support),
        },
        "reference": {
            "controls": control_records,
            "corrected": corrected_records,
            "control_count": len(control_records),
            "accepted_count": int(np.sum(accepted)),
            "selection": "content-addressed holdout (SHA-256 of bench readings, one in five)",
            "resolution": resolution,
            "resolution_label": RESOLUTION_LABELS[resolution],
        },
        "diagnostics": {
            "commissioned_training_count": len(fit),
            "reference_control_count": len(controls),
            "reference_control_margin": [record["margin"] for record in control_records],
            "validation_plan": "content-addressed one-in-five holdout hashed from reference closer readings",
            "gamma": gamma,
            "reference_medians": dict(zip(CHANNELS, map(number, scale.center_))),
            "reference_iqrs": dict(zip(CHANNELS, map(number, scale.scale_))),
        },
        "records": [
            {"id": rows[index]["id"], "novelty_margin": number(margin),
             "reference_closer_id": rows[support[anchor]]["id"],
             "reference_scaled_distance": number(distance),
             "bench_decision": "manual_retest" if margin < 0 else "inside_reference",
             "review": bool(margin < 0)}
            for index, margin, anchor, distance in zip(inspection, test, nearest, distances)
        ],
    }
