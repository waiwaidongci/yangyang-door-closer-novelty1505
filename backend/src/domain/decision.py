"""Handoff criterion for 闭门器回位性能台架筛查."""


RULE = {"metric": 'reference_acceptance', "operator": '>=', "threshold": 0.7,
        "success_action": 'publish_closer_bench_envelope', "fallback_action": 'repeat_reference_closer_bench'}


def handoff(result, reference=None):
    """Hand off a conclusion that is complete enough to be trusted.

    A conclusion is only publishable when every reference control carries its
    original readings: a missing control or reading invalidates the receipt.
    """
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    reference = reference or {}
    controls = reference.get("controls") or []
    complete = bool(controls) and all(
        control.get("readings") and control.get("margin") is not None for control in controls
    )
    return {
        **RULE, "observed": value, "eligible": eligible and complete,
        "action": RULE["success_action"] if eligible and complete else RULE["fallback_action"],
        "control_count": len(controls),
        "accepted_count": reference.get("accepted_count", 0),
        "reference_complete": complete,
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
