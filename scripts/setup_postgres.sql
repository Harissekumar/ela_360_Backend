-- =============================================================================
-- Ela 360 / Green Gold  —  PostgreSQL Database Setup
-- Run this in pgAdmin 4 Query Tool on your postgres server
-- =============================================================================

-- 1. Create the database (run this connected to the default 'postgres' DB)
CREATE DATABASE ela360
    WITH
    OWNER      = postgres
    ENCODING   = 'UTF8'
    LC_COLLATE = 'en_US.UTF-8'
    LC_CTYPE   = 'en_US.UTF-8'
    TEMPLATE   = template0
    CONNECTION LIMIT = -1;

-- =============================================================================
-- Switch to the ela360 database before running the rest.
-- In pgAdmin: right-click ela360 → Query Tool, then paste from here down.
-- =============================================================================

-- 2. Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";   -- uuid_generate_v4()
CREATE EXTENSION IF NOT EXISTS "pg_trgm";     -- future: fast text search on notes

-- =============================================================================
-- 3. financial_transactions
--    Every farmer-confirmed expense or revenue.
--    idempotency_key is UNIQUE — the same scan / voice entry can never be
--    double-saved even if the app retries.
-- =============================================================================
CREATE TABLE IF NOT EXISTS financial_transactions (
    id               VARCHAR(36)  PRIMARY KEY DEFAULT uuid_generate_v4()::text,
    idempotency_key  VARCHAR(128) NOT NULL,
    farmer_uid       VARCHAR(128) NOT NULL,
    amount           FLOAT        NOT NULL,
    category         VARCHAR(64)  NOT NULL,
    type             VARCHAR(32)  NOT NULL DEFAULT 'expense',   -- expense | revenue
    activity_date    DATE         NOT NULL,
    notes            TEXT,
    voice_note_url   VARCHAR(512),
    bill_photo_url   VARCHAR(512),
    bill_id          VARCHAR(128),                              -- SHA-256 of bill image
    source           VARCHAR(32)  NOT NULL DEFAULT 'manual',   -- voice | scan | manual
    status           VARCHAR(32)  NOT NULL DEFAULT 'saved',    -- saved | reversed
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    reversed_at      TIMESTAMPTZ
);

-- Prevent duplicate saves for the same idempotency key per farmer
ALTER TABLE financial_transactions
    ADD CONSTRAINT uq_idempotency_key UNIQUE (idempotency_key);

-- Fast lookups by farmer + date (dashboard, history)
CREATE INDEX IF NOT EXISTS idx_farmer_activity_date
    ON financial_transactions (farmer_uid, activity_date DESC);

-- Fast lookups by farmer + status (filtering reversed entries)
CREATE INDEX IF NOT EXISTS idx_farmer_status
    ON financial_transactions (farmer_uid, status);

-- Fast lookups by bill_id (duplicate-bill detection)
CREATE INDEX IF NOT EXISTS idx_bill_id
    ON financial_transactions (bill_id)
    WHERE bill_id IS NOT NULL;

-- =============================================================================
-- 4. farmer_season_balances
--    Rolling totals per farmer for the current season.
--    Updated atomically on every transaction save / reverse.
-- =============================================================================
CREATE TABLE IF NOT EXISTS farmer_season_balances (
    farmer_uid      VARCHAR(128) PRIMARY KEY,
    total_spent     FLOAT        NOT NULL DEFAULT 0.0,
    total_received  FLOAT        NOT NULL DEFAULT 0.0,
    money_left      FLOAT        NOT NULL DEFAULT 0.0,
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 5. saved_bill_parts
--    Tracks which category of which bill each farmer already saved —
--    mirrors SavedBillsStore on the phone, but server-authoritative.
--    Key: farmer_uid + bill_id + category (e.g. 'fertilizer')
-- =============================================================================
CREATE TABLE IF NOT EXISTS saved_bill_parts (
    id          SERIAL       PRIMARY KEY,
    farmer_uid  VARCHAR(128) NOT NULL,
    bill_id     VARCHAR(128) NOT NULL,
    category    VARCHAR(64)  NOT NULL,
    saved_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_farmer_bill_category
    ON saved_bill_parts (farmer_uid, bill_id, category);

-- =============================================================================
-- 6. Verify
-- =============================================================================
SELECT
    table_name,
    (SELECT COUNT(*) FROM information_schema.columns c
     WHERE c.table_name = t.table_name
       AND c.table_schema = 'public') AS column_count
FROM information_schema.tables t
WHERE table_schema = 'public'
ORDER BY table_name;
