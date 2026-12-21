-- QA evidence only. No subscriber data, raw receipts or production access.
CREATE TABLE IF NOT EXISTS deliveries (
  event_hash TEXT PRIMARY KEY,
  order_hash TEXT NOT NULL,
  store TEXT NOT NULL CHECK (store IN ('APP_STORE','PLAY_STORE')),
  minutes INTEGER NOT NULL CHECK (minutes IN (20,60)),
  kind TEXT NOT NULL CHECK (kind IN ('NON_RENEWING_PURCHASE','CANCELLATION','REFUND_REVERSED')),
  event_ms INTEGER NOT NULL,
  received INTEGER NOT NULL DEFAULT (unixepoch())
) STRICT;
CREATE INDEX IF NOT EXISTS expiry ON deliveries(received);
