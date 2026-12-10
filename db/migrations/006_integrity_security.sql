-- 006_integrity_security.sql — audit-chain serialisation and re-anchor, append-only guards, security support
-- tables, alert inside-area columns. Idempotent; safe to re-run.
-- Apply: docker compose exec -T db psql -U llw -d llw -v ON_ERROR_STOP=1 -f /docker-entrypoint-initdb.d/006_integrity_security.sql
--
-- 1. Audit hash chain v2 (QA B1).
--    Old trigger (001): event_id (bigserial default) and `at` (clock_timestamp default) were assigned BEFORE the
--    trigger took its advisory lock, and the predecessor was "the row with the highest event_id". Under concurrent
--    inserts (parallel change-engine cells) a row with a lower event_id could commit after a higher one, so two rows
--    chained to the same predecessor (a fork). Nothing was tampered with, but verification failed.
--    New trigger: lock a single chain-head row FOR UPDATE, THEN assign event_id / at, chain to the head's hash and
--    move the head. Chain order == event_id order from now on. The v2 hash covers every column (incl. client_ip,
--    user_agent, actor_kind, event_id) over a canonical JSON array with a UTC timestamp (no session-TimeZone
--    dependence). v1 rows keep their original hashes and stay verifiable (hash_version = 1).
-- 2. Re-anchor: existing race forks are NOT rewritten (the table stays append-only). A REANCHOR audit event,
--    itself hash-chained, records each legacy fork's side row (event_id + hash) and the legacy head. The verifier
--    accepts only those listed side rows, only if their own hashes still verify, and only before the re-anchor.
-- 3. Append-only guards: BEFORE TRUNCATE on audit_event; alert_transition UPDATE/DELETE/TRUNCATE blocked;
--    audit_chain_head changeable only from inside the chain trigger.
--    NOTE: the application connects as the database owner, who can still disable triggers. Real separation needs a
--    non-owner application role (documented in deploy/README.md, "Database roles").

-- ---------------------------------------------------------------- 1. hash chain v2
ALTER TABLE audit_event ADD COLUMN IF NOT EXISTS hash_version smallint NOT NULL DEFAULT 1;
ALTER TABLE audit_event ALTER COLUMN hash_version SET DEFAULT 2;

CREATE TABLE IF NOT EXISTS audit_chain_head (
  id            boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_event_id bigint,
  last_hash     text NOT NULL,
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION audit_event_hash_v2(prev text, id bigint, at timestamptz, actor text, actor_kind text,
                                               entity text, entity_id text, action text, before jsonb, after jsonb,
                                               client_ip inet, user_agent text) RETURNS text AS $$
  SELECT encode(digest(jsonb_build_array(
           'v2', prev, id, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
           actor, actor_kind, entity, entity_id, action, before, after, host(client_ip), user_agent)::text, 'sha256'), 'hex')
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION audit_event_chain() RETURNS trigger AS $$
DECLARE p text;
BEGIN
  -- Serialise on the single head row. FOR UPDATE waits for a concurrent inserter to commit and then returns the
  -- row's latest committed version (READ COMMITTED); REPEATABLE READ callers get a serialization error, not a fork.
  SELECT last_hash INTO p FROM audit_chain_head WHERE id FOR UPDATE;
  IF NOT FOUND THEN
    PERFORM pg_advisory_xact_lock(hashtext('audit_event_chain'));
    SELECT last_hash INTO p FROM audit_chain_head WHERE id FOR UPDATE;
    IF NOT FOUND THEN
      SELECT hash INTO p FROM audit_event ORDER BY event_id DESC LIMIT 1;
      INSERT INTO audit_chain_head(id, last_event_id, last_hash) VALUES (true, NULL, coalesce(p, 'GENESIS'));
      p := coalesce(p, 'GENESIS');
    END IF;
  END IF;
  -- Assigned only now, while holding the lock: event_id order == chain order.
  NEW.event_id := nextval(pg_get_serial_sequence('audit_event', 'event_id'));
  NEW.at := clock_timestamp();
  NEW.prev_hash := p;
  NEW.hash_version := 2;
  NEW.hash := audit_event_hash_v2(NEW.prev_hash, NEW.event_id, NEW.at, NEW.actor, NEW.actor_kind, NEW.entity,
                                  NEW.entity_id, NEW.action, NEW.before, NEW.after, NEW.client_ip, NEW.user_agent);
  UPDATE audit_chain_head SET last_event_id = NEW.event_id, last_hash = NEW.hash, updated_at = now() WHERE id;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_chain ON audit_event;
CREATE TRIGGER trg_audit_chain BEFORE INSERT ON audit_event FOR EACH ROW EXECUTE FUNCTION audit_event_chain();

-- chain head: only the chain trigger (trigger depth >= 2) may change it
CREATE OR REPLACE FUNCTION audit_chain_head_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP IN ('DELETE', 'TRUNCATE') OR pg_trigger_depth() < 2 THEN
    RAISE EXCEPTION 'audit_chain_head is maintained by the audit_event trigger only';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_chain_head_guard ON audit_chain_head;
CREATE TRIGGER trg_audit_chain_head_guard BEFORE UPDATE OR DELETE ON audit_chain_head
  FOR EACH ROW EXECUTE FUNCTION audit_chain_head_guard();
DROP TRIGGER IF EXISTS trg_audit_chain_head_truncate ON audit_chain_head;
CREATE TRIGGER trg_audit_chain_head_truncate BEFORE TRUNCATE ON audit_chain_head
  FOR EACH STATEMENT EXECUTE FUNCTION audit_chain_head_guard();

-- ---------------------------------------------------------------- 2. re-anchor legacy race forks (once)
DO $$
DECLARE forks jsonb; head record;
BEGIN
  IF EXISTS (SELECT 1 FROM audit_event WHERE entity = 'audit_chain' AND action = 'REANCHOR') THEN
    RETURN;
  END IF;
  -- Side rows of the old race: a row sharing its predecessor with another row, with no successor of its own, whose
  -- predecessor has a HIGHER event_id (its id was drawn before the lock, the predecessor committed first).
  SELECT coalesce(jsonb_agg(jsonb_build_object('event_id', r.event_id, 'hash', r.hash, 'prev_hash', r.prev_hash,
                                               'parent_event_id', par.event_id) ORDER BY r.event_id), '[]'::jsonb)
    INTO forks
  FROM audit_event r
  JOIN audit_event par ON par.hash = r.prev_hash
  WHERE r.hash_version = 1 AND par.event_id > r.event_id
    AND EXISTS (SELECT 1 FROM audit_event s WHERE s.prev_hash = r.prev_hash AND s.event_id <> r.event_id)
    AND NOT EXISTS (SELECT 1 FROM audit_event k WHERE k.prev_hash = r.hash);
  IF jsonb_array_length(forks) = 0 THEN
    RETURN;   -- fresh install or a clean legacy chain: nothing to acknowledge
  END IF;
  SELECT event_id, hash INTO head FROM audit_event ORDER BY event_id DESC LIMIT 1;
  INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, after)
  VALUES ('migration-006', 'SYSTEM', 'audit_chain', 'v2', 'REANCHOR', jsonb_build_object(
    'reason', 'Legacy trigger race: event_id was assigned before the chain lock, so concurrent pipeline inserts '
              'chained to the same predecessor. Rows were not modified; each listed side row still verifies '
              'against its own hash. Chain v2 (serialised head row) starts after this event.',
    'legacy_race_forks', forks, 'legacy_head_event_id', head.event_id, 'legacy_head_hash', head.hash));
END $$;

-- ---------------------------------------------------------------- 3. append-only guards
CREATE OR REPLACE FUNCTION audit_event_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_truncate ON audit_event;
CREATE TRIGGER trg_audit_truncate BEFORE TRUNCATE ON audit_event
  FOR EACH STATEMENT EXECUTE FUNCTION audit_event_immutable();
DROP TRIGGER IF EXISTS trg_alert_transition_immutable ON alert_transition;
CREATE TRIGGER trg_alert_transition_immutable BEFORE UPDATE OR DELETE ON alert_transition
  FOR EACH ROW EXECUTE FUNCTION audit_event_immutable();
DROP TRIGGER IF EXISTS trg_alert_transition_truncate ON alert_transition;
CREATE TRIGGER trg_alert_transition_truncate BEFORE TRUNCATE ON alert_transition
  FOR EACH STATEMENT EXECUTE FUNCTION audit_event_immutable();

-- Status changes: reason code and comment go into the hashed audit payload (set by the API as transaction-local
-- settings llw.reason_code / llw.comment before the UPDATE).
CREATE OR REPLACE FUNCTION alert_audit() RETURNS trigger AS $$
DECLARE
  a  text := nullif(current_setting('llw.actor', true), '');
  ip inet;
  ua text := nullif(current_setting('llw.user_agent', true), '');
  rc text := nullif(current_setting('llw.reason_code', true), '');
  cm text := nullif(current_setting('llw.comment', true), '');
BEGIN
  BEGIN
    ip := nullif(current_setting('llw.client_ip', true), '')::inet;
  EXCEPTION WHEN others THEN ip := NULL;
  END;
  IF TG_OP = 'INSERT' THEN
    INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, after, client_ip, user_agent)
    VALUES (coalesce(a, 'pipeline'), CASE WHEN ip IS NULL THEN 'PIPELINE' ELSE 'USER' END, 'alert', NEW.alert_id::text,
            'CREATE', jsonb_build_object('status', NEW.status, 'alert_code', NEW.alert_code), ip, ua);
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, before, after, client_ip, user_agent)
    VALUES (coalesce(a, 'unknown'), 'USER', 'alert', NEW.alert_id::text, 'STATUS',
            jsonb_build_object('status', OLD.status),
            jsonb_strip_nulls(jsonb_build_object('status', NEW.status, 'reason_code', rc, 'comment', cm,
                                                 'merged_into', NEW.merged_into, 'assignee',
                                                 CASE WHEN NEW.status = 'ASSIGNED_FIELD' THEN NEW.assignee END)),
            ip, ua);
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;

-- ---------------------------------------------------------------- 4. auth support (security review 3, 6)
-- Per-username failed-login counter shared by all API workers (the per-IP throttle is in-process).
CREATE TABLE IF NOT EXISTS login_failure (
  username     text PRIMARY KEY,               -- lower-case; also recorded for unknown usernames
  failures     int NOT NULL DEFAULT 0,
  window_start timestamptz NOT NULL DEFAULT now(),
  last_ip      inet
);
-- Server-side logout: every token carries a session id (sid); logout puts the sid here until the token expires.
CREATE TABLE IF NOT EXISTS revoked_session (
  sid        text PRIMARY KEY,
  username   text,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS revoked_session_exp_idx ON revoked_session (expires_at);

-- ---------------------------------------------------------------- 5. alert extent columns (QA B2)
-- inside_m2: change area inside the governing boundary interior (zone_areas.INSIDE_GOVERNING); area_m2 stays the
-- cumulative footprint; current_area_m2 is the latest month's extent. Backfilled from zone_areas for old rows.
ALTER TABLE alert ADD COLUMN IF NOT EXISTS inside_m2 double precision;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS current_area_m2 double precision;
-- was_provisional: the alert was raised as PROVISIONAL (single observation); kept after it is confirmed or reverts
ALTER TABLE alert ADD COLUMN IF NOT EXISTS was_provisional boolean NOT NULL DEFAULT false;
UPDATE alert SET inside_m2 = coalesce((zone_areas->>'INSIDE_GOVERNING')::double precision, 0)
 WHERE inside_m2 IS NULL AND zone_areas IS NOT NULL;
CREATE INDEX IF NOT EXISTS alert_candidate_state_idx ON alert (candidate_state);

-- ---------------------------------------------------------------- 6. read-only role for the tile server (security 1)
-- Martin connects as llw_tiles and may read the boundary view only. The role is created without LOGIN here;
-- 006b_tiles_role_login.sh enables LOGIN with $LLW_TILES_DB_PASSWORD on a fresh container. Existing databases:
--   docker compose exec -T db psql -U llw -d llw -c "ALTER ROLE llw_tiles LOGIN PASSWORD '<secret>'"
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'llw_tiles') THEN
    CREATE ROLE llw_tiles NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
  END IF;
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM llw_tiles', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO llw_tiles', current_database());
  REVOKE ALL ON ALL TABLES IN SCHEMA public FROM llw_tiles;
  GRANT USAGE ON SCHEMA public TO llw_tiles;
  GRANT SELECT ON llw_boundary_tiles TO llw_tiles;
EXCEPTION WHEN insufficient_privilege THEN
  -- managed databases where the migration user lacks CREATEROLE: create the role out of band (deploy/README.md)
  RAISE NOTICE 'llw_tiles role not created/granted (insufficient privilege); see deploy/README.md';
END $$;
