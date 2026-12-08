"""Reference corrections, versioned receipts, and the active review decision."""

from psycopg.types.json import Jsonb


CORRECTION_COLUMNS = "run_id, observation_id, reason, created_at, u.username AS actor"


def corrections(conn, run_id):
    return conn.execute(
        f"""SELECT {CORRECTION_COLUMNS} FROM reference_corrections c
        JOIN users u ON u.id=c.actor_id WHERE c.run_id=%s
        ORDER BY c.observation_id""", (run_id,),
    ).fetchall()


def add_correction(conn, run_id, observation_id, reason, actor_id):
    # Content-addressed control selection means replacing a correction is safe:
    # every other control keeps its membership either way.
    return conn.execute(
        """INSERT INTO reference_corrections(run_id,observation_id,reason,actor_id)
        VALUES (%s,%s,%s,%s) ON CONFLICT(run_id,observation_id) DO UPDATE
        SET reason=EXCLUDED.reason, actor_id=EXCLUDED.actor_id, created_at=now()
        RETURNING run_id, observation_id, reason, created_at""",
        (run_id, observation_id, reason, actor_id),
    ).fetchone()


RECEIPT_COLUMNS = ("run_id, version, verdict, note, resolution, dataset_sha256, "
                   "report_sha256, report, created_at, u.username AS reviewer")


def latest_receipt(conn, run_id):
    return conn.execute(
        f"""SELECT {RECEIPT_COLUMNS} FROM review_receipts r JOIN users u ON u.id=r.reviewer_id
        WHERE r.run_id=%s ORDER BY r.version DESC LIMIT 1""", (run_id,),
    ).fetchone()


def receipt(conn, run_id, version):
    return conn.execute(
        f"""SELECT {RECEIPT_COLUMNS} FROM review_receipts r JOIN users u ON u.id=r.reviewer_id
        WHERE r.run_id=%s AND r.version=%s""", (run_id, version),
    ).fetchone()


def receipts(conn, run_id):
    return conn.execute(
        f"""SELECT {RECEIPT_COLUMNS} FROM review_receipts r JOIN users u ON u.id=r.reviewer_id
        WHERE r.run_id=%s ORDER BY r.version DESC""", (run_id,),
    ).fetchall()


def create_receipt(conn, run_id, version, actor_id, data, resolution, dataset_sha256, report_sha256, report):
    conn.execute(
        """INSERT INTO review_receipts(run_id,version,reviewer_id,verdict,note,resolution,
        dataset_sha256,report_sha256,report) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (run_id, version, actor_id, data.verdict.value, data.note, resolution,
         dataset_sha256, report_sha256, Jsonb(report)),
    )
    return receipt(conn, run_id, version)


def resolution(conn, run_id):
    return conn.execute(
        "SELECT resolution, created_at, u.username AS actor FROM review_resolutions x "
        "JOIN users u ON u.id=x.actor_id WHERE x.run_id=%s", (run_id,),
    ).fetchone()


def set_resolution(conn, run_id, choice, actor_id):
    conn.execute(
        """INSERT INTO review_resolutions(run_id,resolution,actor_id) VALUES (%s,%s,%s)
        ON CONFLICT(run_id) DO UPDATE SET resolution=EXCLUDED.resolution,
        actor_id=EXCLUDED.actor_id, created_at=now()""",
        (run_id, choice, actor_id),
    )
    return resolution(conn, run_id)
