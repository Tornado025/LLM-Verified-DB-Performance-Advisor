-- Agmarknet mandi price store: a normalized, *untuned* operational schema.
--
-- Mirrors how a state agricultural-marketing board would hold the daily feed:
-- one row per (market, commodity, variety, grade, arrival date). The only
-- secondary structure is the natural-key UNIQUE constraint that the daily
-- ingest upsert needs. That is deliberate: the benchmark asks whether real
-- dashboard queries are slow on this realistic baseline, and whether advisor
-- candidates (indexes, statistics, rewrites) measurably help.

CREATE TABLE IF NOT EXISTS agm_market (
    market_id   serial PRIMARY KEY,
    state       text NOT NULL,
    district    text NOT NULL,
    market      text NOT NULL,
    UNIQUE (state, district, market)
);

CREATE TABLE IF NOT EXISTS agm_commodity (
    commodity_id integer PRIMARY KEY,          -- Agmarknet Commodity_Code
    name         text NOT NULL
);

CREATE TABLE IF NOT EXISTS agm_price (
    price_id      bigserial PRIMARY KEY,
    market_id     integer NOT NULL REFERENCES agm_market,
    commodity_id  integer NOT NULL REFERENCES agm_commodity,
    variety       text NOT NULL,
    grade         text NOT NULL,
    arrival_date  date NOT NULL,
    min_price     numeric(12, 2),              -- Rs per quintal
    max_price     numeric(12, 2),
    modal_price   numeric(12, 2),
    ingested_at   timestamptz NOT NULL DEFAULT now(),
    -- Ingest upsert key; leads with market_id, so it does not serve
    -- commodity- or date-first report predicates.
    UNIQUE (market_id, commodity_id, variety, grade, arrival_date)
);

-- Staging table for COPY from the downloaded CSV (raw API strings). The first
-- eleven columns follow the CSV order; stage_id preserves file order and
-- src_part names the source part, so every rejected row can be traced back.
CREATE UNLOGGED TABLE IF NOT EXISTS agm_stage (
    arrival_date   text,
    commodity      text,
    commodity_code text,
    district       text,
    grade          text,
    market         text,
    max_price      text,
    min_price      text,
    modal_price    text,
    state          text,
    variety        text,
    stage_id       bigserial,
    src_part       text
);

-- Rows the loader did not put into agm_price, with the reason. Kept in the
-- database so data-quality numbers in the paper can be re-derived.
CREATE TABLE IF NOT EXISTS agm_reject (
    stage_id  bigint,
    src_part  text,
    reason    text NOT NULL,
    raw       jsonb NOT NULL
);
