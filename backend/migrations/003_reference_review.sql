-- Reference-closer corrections and versioned, immutable review receipts.
-- A receipt snapshots the reviewed report (controls, readings, gate and
-- artifact) so a later correction can never rewrite what was handed off.

CREATE TABLE reference_corrections (
    run_id uuid NOT NULL REFERENCES runs(id),
    observation_id text NOT NULL,
    reason text NOT NULL DEFAULT 'not_commissioned'
        CHECK (reason IN ('not_commissioned', 'measurement_wrong')),
    actor_id uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, observation_id)
);

CREATE TABLE review_resolutions (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    resolution text NOT NULL CHECK (resolution IN ('substitute', 'preserve_members')),
    actor_id uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE review_receipts (
    run_id uuid NOT NULL REFERENCES runs(id),
    version integer NOT NULL CHECK (version >= 1),
    reviewer_id uuid NOT NULL REFERENCES users(id),
    verdict text NOT NULL CHECK (verdict IN ('approve', 'reject')),
    note text NOT NULL CHECK (char_length(note) BETWEEN 8 AND 600),
    resolution text NOT NULL CHECK (resolution IN ('substitute', 'preserve_members')),
    dataset_sha256 char(64) NOT NULL,
    report_sha256 char(64) NOT NULL,
    report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, version)
);

CREATE INDEX review_receipts_recent ON review_receipts (created_at DESC);
CREATE INDEX reference_corrections_recent ON reference_corrections (created_at DESC);

-- Receipts are append-only: a revision adds a version, it never rewrites one.
CREATE FUNCTION review_receipts_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'review receipts are immutable; issue a new version instead';
END;
$$;
CREATE TRIGGER review_receipts_no_change BEFORE UPDATE OR DELETE ON review_receipts
FOR EACH ROW EXECUTE FUNCTION review_receipts_immutable();
