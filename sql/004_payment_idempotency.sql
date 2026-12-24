-- For creating payments: same trick as Day 4
ALTER TABLE payments ADD COLUMN IF NOT EXISTS idempotency_key TEXT UNIQUE;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS request_hash TEXT;

-- For authorize / capture / void / refund: a notebook of keys already used
CREATE TABLE IF NOT EXISTS payment_operations (
    id               BIGSERIAL PRIMARY KEY,
    payment_id       BIGINT NOT NULL REFERENCES payments(id),
    idempotency_key  TEXT NOT NULL,
    action           TEXT NOT NULL,
    request_hash     TEXT NOT NULL,
    transfer_id      BIGINT REFERENCES transfers(id),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (payment_id, idempotency_key)
);