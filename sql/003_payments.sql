CREATE TABLE IF NOT EXISTS payments (
    id                BIGSERIAL PRIMARY KEY,
    customer_account  BIGINT NOT NULL REFERENCES accounts(id),
    merchant_account  BIGINT NOT NULL REFERENCES accounts(id),
    amount            BIGINT NOT NULL CHECK (amount > 0),
    refunded_amount   BIGINT NOT NULL DEFAULT 0,
    status            TEXT NOT NULL CHECK (status IN
        ('created','authorized','captured','voided','failed',
         'partially_refunded','refunded')),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT refund_within_amount
        CHECK (refunded_amount >= 0 AND refunded_amount <= amount)
);

-- Audit trail: every state change is recorded, never edited
CREATE TABLE IF NOT EXISTS payment_events (
    id           BIGSERIAL PRIMARY KEY,
    payment_id   BIGINT NOT NULL REFERENCES payments(id),
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    transfer_id  BIGINT REFERENCES transfers(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_payment_events_payment
    ON payment_events(payment_id, id);

-- Only one "Holds" account may ever exist
CREATE UNIQUE INDEX IF NOT EXISTS uniq_holds_account
    ON accounts (name) WHERE name = 'Holds';