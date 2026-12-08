"""Pure-domain regression tests for reference-closer review.

No database needed: these exercise the algorithm's content-addressed holdout,
correction handling, and receipt completeness gate.
"""
import pytest

from src.domain.algorithm import (
    RESOLUTION_PRESERVE,
    RESOLUTION_SUBSTITUTE,
    evaluate,
    observation_digest,
)
from src.domain.contract import Parameters
from src.domain.decision import handoff
from src.domain.fixture import sample_rows


@pytest.fixture(scope="module")
def rows():
    return sample_rows()


@pytest.fixture(scope="module")
def baseline(rows):
    return evaluate(rows, Parameters())


def accepted(controls):
    return [(c["digest"], c["margin"], c["accepted"]) for c in controls]


def test_holdout_is_content_addressed(rows, baseline):
    controls = baseline["reference"]["controls"]
    assert len(controls) >= 3
    for control in controls:
        assert int(control["digest"][:16], 16) % 5 == 0
        assert control["readings"]["baseline"] == 1


def test_reordered_import_keeps_controls_and_conclusion(rows, baseline):
    reordered = evaluate(list(reversed(rows)), Parameters())
    assert reordered["metrics"] == baseline["metrics"]
    assert accepted(reordered["reference"]["controls"]) == accepted(baseline["reference"]["controls"])


def test_reissued_seals_keep_controls_and_readings(rows, baseline):
    resealed = [dict(row, id=f"seal-{i:03d}") for i, row in enumerate(rows)]
    resealed_result = evaluate(resealed, Parameters())
    assert resealed_result["metrics"] == baseline["metrics"]
    assert ([c["id"] for c in resealed_result["reference"]["controls"]]
            != [c["id"] for c in baseline["reference"]["controls"]])
    assert ([c["readings"] for c in resealed_result["reference"]["controls"]]
            == [c["readings"] for c in baseline["reference"]["controls"]])


def test_shuffled_and_renumbered_import_matches(rows, baseline):
    import random

    shuffled = list(rows)
    random.Random(41).shuffle(shuffled)
    renamed = [dict(row, id=f"lot-{i:04d}") for i, row in enumerate(shuffled)]
    result = evaluate(renamed, Parameters())
    assert result["metrics"] == baseline["metrics"]
    assert accepted(result["reference"]["controls"]) == accepted(baseline["reference"]["controls"])


def test_late_correction_defaults_to_preserving_members(rows, baseline):
    control = baseline["reference"]["controls"][0]["id"]
    result = evaluate(rows, Parameters(), [{"id": control, "reason": "not_commissioned"}])
    assert result["reference"]["resolution"] == RESOLUTION_PRESERVE
    assert control not in [c["id"] for c in result["reference"]["controls"]]
    survivors = [c["id"] for c in result["reference"]["controls"]]
    original = [c["id"] for c in baseline["reference"]["controls"]]
    assert survivors == [closer for closer in original if closer != control]


def test_substitute_keeps_quota_from_same_batch(rows, baseline):
    control = baseline["reference"]["controls"][0]["id"]
    result = evaluate(rows, Parameters(), [{"id": control, "reason": "not_commissioned"}],
                      RESOLUTION_SUBSTITUTE)
    controls = result["reference"]["controls"]
    assert len(controls) == len(baseline["reference"]["controls"])
    substitutes = [c for c in controls if c["source"] == "substitute"]
    assert len(substitutes) == 1
    assert substitutes[0]["id"] in {row["id"] for row in rows}


def test_corrected_closer_is_recorded_with_original_readings(rows, baseline):
    control = baseline["reference"]["controls"][0]
    result = evaluate(rows, Parameters(), [{"id": control["id"], "reason": "not_commissioned"}])
    corrected = result["reference"]["corrected"]
    assert corrected[0]["id"] == control["id"]
    assert corrected[0]["readings"] == control["readings"]
    assert corrected[0]["was_control"] is True


def test_gate_requires_every_control_reading(rows, baseline):
    handoff_ok = handoff(baseline, baseline["reference"])
    assert handoff_ok["eligible"] is True
    incomplete = {
        **baseline["reference"],
        "controls": [c for c in baseline["reference"]["controls"][:3]]
                    + [{"id": "gap", "margin": None, "readings": {}}],
    }
    handoff_bad = handoff(baseline, incomplete)
    assert handoff_bad["eligible"] is False
    assert handoff_bad["action"] == "repeat_reference_closer_bench"


def test_digest_ignores_seal_id(rows):
    row = rows[0]
    assert observation_digest(row) == observation_digest({**row, "id": "other-seal"})
