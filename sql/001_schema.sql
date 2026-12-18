CREATE TABLE accounts (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('customer', 'merchant', 'system')),
    currency    TEXT NOT NULL DEFAULT 'INR',
    balance     BIGINT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- only customer accounts may not go negative
    CONSTRAINT no_overdraft CHECK (kind = 'system' OR balance >= 0)
);

CREATE TABLE transfers (
    id               BIGSERIAL PRIMARY KEY,
    idempotency_key  TEXT UNIQUE,
    amount           BIGINT NOT NULL CHECK (amount > 0),
    status           TEXT NOT NULL DEFAULT 'completed',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ledger_entries (
    id           BIGSERIAL PRIMARY KEY,
    transfer_id  BIGINT NOT NULL REFERENCES transfers(id),
    account_id   BIGINT NOT NULL REFERENCES accounts(id),
    amount       BIGINT NOT NULL CHECK (amount <> 0),  -- signed: negative = debit
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_entries_account ON ledger_entries(account_id, id);
CREATE INDEX idx_entries_transfer ON ledger_entries(transfer_id);