"""Month close: alert planning (pure) and all change-engine DB writes.

Alert rules (FR-C6, FR-C7, FR-C10):
* a tracked candidate becomes an alert when PERSISTENT, zone ≠ OUTSIDE, confidence ≥ `alerts.min_confidence`,
  seasonal test PASS, and its type-specific rule holds (WATER_LOSS needs confirmed-persistent, i.e. survived a
  wet-season refill; AGRI_INGRESS needs support in an expected-wet month);
* **provisional** alerts: single-observation BUILT/FILL inside the governing geometry with severity ≥
  `provisional_min_severity`; they become normal alerts once persistent;
* at most `budget_per_cell_month` *new* alerts per cell per month, ranked by severity × confidence; the rest
  stay PERSISTENT candidates and compete again next month;
* an already-alerted track that grows/changes **updates** its alert (FR-C8), never creates a second one.

Idempotency (see README): alert codes are deterministic per (month, cell, rank); a re-run deletes the
untouched (status NEW, no transition/review/inspection/referral) alerts it previously produced for the
re-run months and re-creates them; anything a human has touched is kept and re-linked, never duplicated.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date

import numpy as np
import shapely
from sqlalchemy import text

from llw.change import scoring as SC
from llw.change.config import ChangeConfig
from llw.change.detect import AssetMonth, Track, polygonize
from llw.change.io import CellGeometry, to_wgs84

log = logging.getLogger("llw.change.alerts")
ACTOR = "llw.change"
CLOSED_STATUSES = ("DISMISSED", "CLOSED", "NO_ENCROACHMENT", "AUTHORISED_WORK", "MERGED")

TYPE_PHRASE = {"BUILT": "new built-up surface", "FILL": "earth fill / disturbed ground",
               "AGRI_INGRESS": "cultivation in a normally-wet part of the waterbody",
               "WATER_LOSS": "loss of water spread beyond the seasonal range"}
GOV_LABEL = {"MAPPED": "mapped waterbody boundary", "FTL_FINAL": "final-notified FTL",
             "FTL_PRELIMINARY": "preliminary FTL", "CADASTRAL_SHIKAM": "cadastral (shikam) boundary",
             "GOVT_PARCEL": "government parcel"}


@dataclass
class AlertPlan:
    track: Track
    action: str            # 'NEW' | 'UPDATE'
    provisional: bool
    alert_code: str | None = None


def eligible(t: Track, cfg: ChangeConfig) -> bool:
    p, a = cfg["persistence"], cfg["alerts"]
    if t.zone == "OUTSIDE" or t.seasonal_test != "PASS" or t.confidence < float(a["min_confidence"]):
        return False
    if t.state != "PERSISTENT":
        return False
    if t.change_type in p["require_confirmed"] and not t.confirmed:
        return False
    if t.change_type in p["require_wet_season_support"] and not t.wet_season_support:
        return False
    return True


def plan_alerts(tracks: list[Track], touched: list[int], month: date, cfg: ChangeConfig, cell_id: str,
                start_seq: int = 1) -> tuple[list[AlertPlan], dict]:
    """Decide new / updated alerts for month M (mutates track.state/alert_code). Pure – no DB."""
    tset = set(touched)
    plans: list[AlertPlan] = []
    for t in tracks:
        if t.alert_code and t.tid in tset:
            if t.state == "PERSISTENT":
                t.state = "ALERTED"
            plans.append(AlertPlan(t, "UPDATE", provisional=(t.state == "NEW")))
    new = [t for t in tracks if t.alert_code is None and (eligible(t, cfg) or t.provisional_ok)]
    new.sort(key=lambda t: (-(t.severity * t.confidence), -t.area_m2, t.key))
    budget = int(cfg["alerts"]["budget_per_cell_month"])
    chosen, deferred = new[:budget], new[budget:]
    seq = start_seq
    for t in chosen:
        prov = t.state == "NEW"
        t.alert_code = f"ALR-{month:%Y-%m}-{cell_id}-{seq:04d}"
        t.alert_month = month
        seq += 1
        if not prov:
            t.state = "ALERTED"
        plans.append(AlertPlan(t, "NEW", prov, t.alert_code))
    return plans, {"alerts_new": len(chosen), "alerts_updated": sum(p.action == "UPDATE" for p in plans),
                   "deferred_by_budget": len(deferred), "provisional": sum(p.provisional for p in plans
                                                                         if p.action == "NEW")}


def summary_text(t: Track, geo: CellGeometry, provisional: bool) -> str:
    a = geo.assets[t.asset_idx].info
    gov = GOV_LABEL.get(a.governing_btype or "", "governing boundary")
    buf = "notified buffer" if a.buffer_btype == "BUFFER_NOTIFIED" else "derived (non-statutory) buffer"
    zone = {"INSIDE_GOVERNING": f"inside {gov}",
            "BOUNDARY_UNCERTAIN": f"on the edge of the {gov} (within boundary uncertainty)",
            "INSIDE_BUFFER": f"inside the {buf}", "ADJACENT_OUTER": "within 100 m outside the buffer",
            "OUTSIDE": "outside the monitored zones"}[t.zone]
    n = t.n_support
    s = (f"~{round(t.area_m2, -2):,.0f} m² of {TYPE_PHRASE[t.change_type]} {zone}, first seen {t.first_seen:%Y-%m-%d}, "
         f"persisted in {n} observation{'s' if n != 1 else ''}")
    if t.n_contra:
        s += f" ({t.n_contra} contradicting)"
    if t.confirmed:
        s += "; still present after a wet-season refill"
    if t.from_class:
        s += f". Reference state {t.from_class} → now {t.to_class}"
    if provisional:
        s += ". PROVISIONAL: single observation, awaiting confirmation"
    ar = geo.assets[t.asset_idx]
    if ar.partial:
        s += (f". NOTE: only {ar.coverage:.0%} of this asset's governing area lies inside processing cell "
              f"{geo.cell.cell_id}; the remainder was not analysed in this run")
    return s + ". Not a legal determination."


# ====================================================================== DB
def _geom_wkb(geo: CellGeometry, pos: np.ndarray) -> str:
    g = to_wgs84(polygonize(geo, pos), geo.cell)
    if g.geom_type == "Polygon":
        g = shapely.MultiPolygon([g])
    return shapely.to_wkb(g, hex=True)


def cleanup_for_rerun(c, cell_id: str, engine_key: str, from_month: date, keep_track_keys: set[str],
                      publish: bool) -> dict:
    """Remove outputs that this re-run will regenerate (see module docstring). Returns counts."""
    out = {"alerts_deleted": 0, "alerts_kept_touched": 0, "candidates_deleted": 0}
    if publish:
        rows = c.execute(text("""
            SELECT al.alert_id, al.alert_code, al.engine_key,
                   (al.status <> 'NEW' OR EXISTS (SELECT 1 FROM alert_transition x WHERE x.alert_id = al.alert_id)
                    OR EXISTS (SELECT 1 FROM review x WHERE x.alert_id = al.alert_id)
                    OR EXISTS (SELECT 1 FROM field_inspection x WHERE x.alert_id = al.alert_id)
                    OR EXISTS (SELECT 1 FROM referral x WHERE x.alert_id = al.alert_id)) AS touched
            FROM alert al WHERE al.cell_id = :c AND al.monitoring_month >= :m"""),
            {"c": cell_id, "m": from_month}).all()
        dels = [r.alert_id for r in rows if not r.touched]
        out["alerts_kept_touched"] = sum(1 for r in rows if r.touched)
        if dels:
            c.execute(text("DELETE FROM evidence_item WHERE alert_id = ANY(:a)"), {"a": dels})
            c.execute(text("DELETE FROM alert_candidate WHERE alert_id = ANY(:a)"), {"a": dels})
            c.execute(text("UPDATE alert SET merged_into = NULL WHERE merged_into = ANY(:a)"), {"a": dels})
            for r in rows:
                if not r.touched:
                    c.execute(text("""INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, before)
                                      VALUES (:act, 'PIPELINE', 'alert', :id, 'DELETE_RERUN', CAST(:b AS jsonb))"""),
                              {"act": ACTOR, "id": str(r.alert_id),
                               "b": json.dumps({"alert_code": r.alert_code, "engine_key": r.engine_key})})
            c.execute(text("DELETE FROM alert WHERE alert_id = ANY(:a)"), {"a": dels})
            out["alerts_deleted"] = len(dels)
    res = c.execute(text("""
        DELETE FROM change_candidate cc WHERE cc.cell_id = :c AND cc.engine_key = :e
          AND NOT (cc.track_key = ANY(:keep))
          AND NOT EXISTS (SELECT 1 FROM alert_candidate ac WHERE ac.candidate_id = cc.candidate_id)"""),
        {"c": cell_id, "e": engine_key, "keep": list(keep_track_keys)})
    out["candidates_deleted"] = res.rowcount or 0
    return out


def upsert_candidates(c, geo: CellGeometry, tracks: list[Track], touched: list[int], month: date,
                      engine_key: str, run_id: str | None) -> dict[int, int]:
    """Insert/update one change_candidate row per touched track. Returns tid → candidate_id."""
    out = {}
    byid = {t.tid: t for t in tracks}
    q = text("""
        INSERT INTO change_candidate (asset_id, run_id, geom, area_m2, from_class, to_class, zone, zone_areas,
            first_seen, last_seen, n_obs_supporting, n_obs_contradicting, seasonal_test, confidence, severity, tier,
            state, supporting_obs, engine_key, track_key, cell_id, change_type, confirmed, contradicting_obs,
            trajectory_support, monitoring_month, closed_month, history, updated_at)
        VALUES (CAST(:asset AS uuid), CAST(:run AS uuid), ST_Multi(ST_GeomFromWKB(decode(:wkb, 'hex'), 4326)), :area,
            :fc, :tc, CAST(:zone AS zone_class), CAST(:za AS jsonb), :fs, :ls, :ns, :nc, :st, :conf, :sev, 'A',
            :state, CAST(:sup AS date[]), :ek, :tk, :cell, :ct, :cf, CAST(:con AS date[]), :traj, :mm, :closed,
            CAST(:hist AS jsonb), now())
        ON CONFLICT (engine_key, track_key) DO UPDATE SET
            run_id = EXCLUDED.run_id, geom = EXCLUDED.geom, area_m2 = EXCLUDED.area_m2, from_class = EXCLUDED.from_class,
            to_class = EXCLUDED.to_class, zone = EXCLUDED.zone, zone_areas = EXCLUDED.zone_areas,
            first_seen = EXCLUDED.first_seen, last_seen = EXCLUDED.last_seen,
            n_obs_supporting = EXCLUDED.n_obs_supporting, n_obs_contradicting = EXCLUDED.n_obs_contradicting,
            seasonal_test = EXCLUDED.seasonal_test, confidence = EXCLUDED.confidence, severity = EXCLUDED.severity,
            state = EXCLUDED.state, supporting_obs = EXCLUDED.supporting_obs, change_type = EXCLUDED.change_type,
            confirmed = EXCLUDED.confirmed, contradicting_obs = EXCLUDED.contradicting_obs,
            trajectory_support = EXCLUDED.trajectory_support, monitoring_month = EXCLUDED.monitoring_month,
            closed_month = EXCLUDED.closed_month, history = EXCLUDED.history, updated_at = now()
        RETURNING candidate_id""")
    for tid in touched:
        t = byid[tid]
        a = geo.assets[t.asset_idx].info
        out[tid] = c.execute(q, {
            "asset": a.asset_id, "run": run_id, "wkb": _geom_wkb(geo, t.footprint), "area": t.area_m2,
            "fc": t.from_class, "tc": t.to_class, "zone": t.zone, "za": json.dumps(t.zone_areas),
            "fs": t.first_seen, "ls": t.last_seen, "ns": t.n_support, "nc": t.n_contra, "st": t.seasonal_test,
            "conf": t.confidence, "sev": t.severity, "state": t.state,
            "sup": "{" + ",".join(d.isoformat() for d in t.support_dates()) + "}",
            "ek": engine_key, "tk": t.key, "cell": geo.cell.cell_id, "ct": t.change_type, "cf": t.confirmed,
            "con": "{" + ",".join(d.isoformat() for d in t.contra_dates()) + "}", "traj": t.traj_frac,
            "mm": month, "closed": t.closed_on, "hist": json.dumps(t.history[-36:])}).scalar()
    return out


def _next_seq(c, cell_id: str, month: date) -> int:
    codes = c.execute(text("SELECT alert_code FROM alert WHERE alert_code LIKE :p"),
                      {"p": f"ALR-{month:%Y-%m}-{cell_id}-%"}).scalars().all()
    seqs = [int(x.rsplit("-", 1)[-1]) for x in codes if x.rsplit("-", 1)[-1].isdigit()]
    return max(seqs, default=0) + 1


def write_alerts(c, geo: CellGeometry, tracks: list[Track], touched: list[int], month: date, cfg: ChangeConfig,
                 run_id: str | None) -> dict:
    """Plan alerts, upsert the touched candidates (with their post-planning state), persist alerts and links.
    Touched (human-reviewed) alerts from earlier runs are re-linked, never duplicated."""
    cell_id = geo.cell.cell_id
    plans, st = plan_alerts(tracks, touched, month, cfg, cell_id, start_seq=_next_seq(c, cell_id, month))
    cand_ids = upsert_candidates(c, geo, tracks, sorted(set(touched) | {p.track.tid for p in plans}), month,
                                 cfg.engine_key, run_id)
    st["relinked_existing"] = 0
    st["skipped_no_governing_id"] = 0
    for pl in plans:
        t = pl.track
        a = geo.assets[t.asset_idx].info
        if a.governing_boundary_id is None:
            st["skipped_no_governing_id"] += 1
            continue
        wkb = _geom_wkb(geo, t.footprint)
        if pl.action == "NEW":
            # a kept (human-touched) alert for the same tracked change / location → re-link instead of duplicating
            ex = c.execute(text("""
                SELECT alert_id, alert_code, status::text FROM alert
                WHERE asset_id = CAST(:a AS uuid) AND (track_key = :tk OR ST_Intersects(geom,
                      ST_GeomFromWKB(decode(:wkb,'hex'),4326)) AND
                      ST_Area(ST_Intersection(geom, ST_GeomFromWKB(decode(:wkb,'hex'),4326))) /
                      NULLIF(ST_Area(ST_Union(geom, ST_GeomFromWKB(decode(:wkb,'hex'),4326))),0) > :iou)
                  AND status::text <> ALL(:closed)
                ORDER BY created_at LIMIT 1"""),
                {"a": a.asset_id, "tk": t.key, "wkb": wkb, "iou": float(cfg["persistence"]["match_iou"]),
                 "closed": list(CLOSED_STATUSES)}).first()
            if ex is not None:
                t.alert_code = ex.alert_code
                pl.action = "UPDATE"
                st["relinked_existing"] += 1
                st["alerts_new"] -= 1
        sev_label = SC.severity_label(t.severity, cfg["scoring"])
        params = {"code": t.alert_code, "asset": a.asset_id, "gb": a.governing_boundary_id, "wkb": wkb,
                  "area": t.area_m2, "ct": t.change_type, "zone": t.zone, "sl": sev_label, "sev": t.severity,
                  "conf": t.confidence, "mm": t.alert_month or month, "fs": t.first_seen, "prov": pl.provisional,
                  "sum": summary_text(t, geo, pl.provisional), "dc": a.district_code, "mc": a.mandal_code,
                  "run": run_id, "ek": cfg.engine_key, "tk": t.key, "cell": cell_id, "cf": t.confirmed,
                  "ns": t.n_support, "ls": t.last_seen, "fc": t.from_class, "tc": t.to_class,
                  "za": json.dumps(t.zone_areas), "cs": t.state,
                  "cov": round(geo.assets[t.asset_idx].coverage, 4)}
        if pl.action == "NEW":
            aid = c.execute(text("""
                INSERT INTO alert (alert_code, asset_id, governing_boundary_id, geom, area_m2, change_type, zone,
                    severity_label, severity, confidence, monitoring_month, first_seen, provisional, summary,
                    district_code, mandal_code, run_id, engine_key, track_key, cell_id, confirmed, n_obs_supporting,
                    last_seen, from_class, to_class, zone_areas, candidate_state, asset_coverage)
                VALUES (:code, CAST(:asset AS uuid), :gb, ST_Multi(ST_GeomFromWKB(decode(:wkb,'hex'),4326)), :area, :ct,
                    CAST(:zone AS zone_class), :sl, :sev, :conf, :mm, :fs, :prov, :sum, :dc, :mc, CAST(:run AS uuid),
                    :ek, :tk, :cell, :cf, :ns, :ls, :fc, :tc, CAST(:za AS jsonb), :cs, :cov)
                RETURNING alert_id"""), params).scalar()
        else:
            # governing_boundary_id and monitoring_month stay frozen at creation; geometry/scores follow the change
            aid = c.execute(text("""
                UPDATE alert SET geom = ST_Multi(ST_GeomFromWKB(decode(:wkb,'hex'),4326)), area_m2 = :area,
                    change_type = :ct, zone = CAST(:zone AS zone_class), severity_label = :sl, severity = :sev,
                    confidence = :conf, provisional = (provisional AND :prov), summary = :sum, run_id = CAST(:run AS uuid),
                    confirmed = :cf, n_obs_supporting = :ns, last_seen = :ls, from_class = :fc, to_class = :tc,
                    zone_areas = CAST(:za AS jsonb), candidate_state = :cs, asset_coverage = :cov, track_key = coalesce(track_key, :tk),
                    updated_at = now()
                WHERE alert_code = :code RETURNING alert_id"""), params).scalar()
        if aid is not None and t.tid in cand_ids:
            c.execute(text("INSERT INTO alert_candidate (alert_id, candidate_id) VALUES (:a, :c) ON CONFLICT DO NOTHING"),
                      {"a": aid, "c": cand_ids[t.tid]})
    # reverted alerted tracks: mirror candidate state on the alert (FP proxy; status itself is the API's)
    for t in tracks:
        if t.alert_code and t.state == "TRANSIENT" and t.tid in set(touched):
            c.execute(text("UPDATE alert SET candidate_state = 'TRANSIENT', updated_at = now() WHERE alert_code = :c"),
                      {"c": t.alert_code})
    return st


def write_asset_months(c, geo: CellGeometry, rows: list[AssetMonth], engine_key: str, run_id: str | None):
    q = text("""
        INSERT INTO asset_month_status (asset_id, month, s2_usable_obs, s2_partial_obs, s1_obs, status, seasonal_dry_m2,
            seasonal_basin_dry, refilled, n_open_candidates, engine_key, run_id, asset_coverage, updated_at)
        VALUES (CAST(:a AS uuid), :m, :u, :p, :s1, :st, :sd, :sb, :rf, :nc, :ek, CAST(:run AS uuid), :cov, now())
        ON CONFLICT (asset_id, month) DO UPDATE SET s2_usable_obs = EXCLUDED.s2_usable_obs,
            s2_partial_obs = EXCLUDED.s2_partial_obs, s1_obs = EXCLUDED.s1_obs, status = EXCLUDED.status,
            seasonal_dry_m2 = EXCLUDED.seasonal_dry_m2, seasonal_basin_dry = EXCLUDED.seasonal_basin_dry,
            refilled = EXCLUDED.refilled, n_open_candidates = EXCLUDED.n_open_candidates,
            engine_key = EXCLUDED.engine_key, run_id = EXCLUDED.run_id, asset_coverage = EXCLUDED.asset_coverage,
            updated_at = now()""")
    params = [{"a": geo.assets[r.asset_idx].info.asset_id, "m": r.month, "u": r.s2_usable_obs, "p": r.s2_partial_obs,
               "s1": r.s1_obs, "st": r.status, "sd": r.seasonal_dry_m2, "sb": r.seasonal_basin_dry,
               "rf": r.refilled, "nc": r.n_candidates, "ek": engine_key, "run": run_id,
               "cov": round(geo.assets[r.asset_idx].coverage, 4)} for r in rows]
    if params:
        c.execute(q, params)
