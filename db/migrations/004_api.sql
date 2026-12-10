-- Lake & Land Watch — API / dashboard support (idempotent; safe to re-run).
-- Apply: docker compose exec -T db psql -U llw -d llw -f /docker-entrypoint-initdb.d/004_api.sql
--
-- 1. alert_audit(): same semantics as 001, plus
--    * an empty llw.actor (left over from an earlier SET LOCAL on a pooled connection) is treated as unset;
--    * client IP / user agent recorded when the API sets llw.client_ip / llw.user_agent (SA-2).
-- 2. Read-path indexes used by the API.
-- 3. llw_boundary_tiles view, auto-published by Martin as vector tiles for the dashboard map.

CREATE OR REPLACE FUNCTION alert_audit() RETURNS trigger AS $$
DECLARE
  a  text := nullif(current_setting('llw.actor', true), '');
  ip inet;
  ua text := nullif(current_setting('llw.user_agent', true), '');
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
            jsonb_build_object('status', OLD.status), jsonb_build_object('status', NEW.status), ip, ua);
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;

CREATE INDEX IF NOT EXISTS alert_asset_idx            ON alert (asset_id);
CREATE INDEX IF NOT EXISTS alert_district_idx         ON alert (district_code);
CREATE INDEX IF NOT EXISTS alert_transition_alert_idx ON alert_transition (alert_id, at);
CREATE INDEX IF NOT EXISTS alert_transition_at_idx    ON alert_transition (at);
CREATE INDEX IF NOT EXISTS review_alert_idx           ON review (alert_id);
CREATE INDEX IF NOT EXISTS field_inspection_alert_idx ON field_inspection (alert_id);
CREATE INDEX IF NOT EXISTS evidence_item_alert_idx    ON evidence_item (alert_id);
CREATE INDEX IF NOT EXISTS audit_event_entity_idx     ON audit_event (entity, entity_id);
CREATE INDEX IF NOT EXISTS asset_identifier_value_idx ON asset_identifier (lower(value));
CREATE INDEX IF NOT EXISTS asset_district_idx         ON asset (district_code);

-- Current boundaries with display attributes (Martin publishes views that have a typed geometry column).
CREATE OR REPLACE VIEW llw_boundary_tiles AS
SELECT b.boundary_id,
       a.asset_code,
       a.primary_name,
       a.kind::text            AS kind,
       a.district_name,
       a.monitoring_state,
       b.btype::text           AS btype,
       b.lstatus::text         AS lstatus,
       (a.governing_boundary_id = b.boundary_id) AS is_governing,
       b.geom
FROM asset_boundary b
JOIN asset a ON a.asset_id = b.asset_id
WHERE b.valid_to IS NULL AND a.valid_to IS NULL;
