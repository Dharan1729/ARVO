"""Label-free OPERATIONAL PROXIES for the change engine, read from the final tracker snapshots.

Reads data/baselines/{cell}/{engine_key}/tracker/<last month>.pkl (the engine's own Track objects, written by
every replay, shadow or published) and, read-only, the DB for asset counts. Nothing is written to the DB.

Per engine key:
  * would-be alerts (Track.alert_code set by plan_alerts, incl. budget and provisional path), one per alert code
  * revert rate = alerted tracks whose final state is TRANSIENT (upper-bound FP proxy, NOT a measured FP rate)
  * alerted tracks per 100 assets per month by cell / stratum, by change type
  * seasonality: alerted tracks and their revert rate by calendar month of the alert month
  * latency: first_seen -> end of alert month (days); share first seen in the first 3 monitoring months
    (probably pre-existing change picked up at monitoring start)
  * time from alert month to revert (closed_on) for reverted tracks
Pairwise (same AOI hash -> packed footprints comparable):
  * share of A's alerted tracks overlapping >= 1 pixel of any B alerted track, asset-level Jaccard,
    pixel IoU of the union of alerted footprints, type agreement of overlapping pairs.

  python -m llw.eval.change_proxies --engines ml-438b51b1,index-4def11bc [--pairs ml-438b51b1:index-4def11bc]
"""
from __future__ import annotations

import argparse
import copy
import json
import pickle
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import numpy as np

from llw.config import settings

CELLS = ["C01", "C02", "C03", "C04", "C05"]
STRATUM = {"C01": "urban", "C02": "periurban", "C03": "periurban", "C04": "rural", "C05": "rural"}
MON_START, MON_END, N_MONTHS = date(2023, 1, 1), date(2026, 10, 31), 46


def asset_counts() -> dict[str, int]:
    try:
        import pandas as pd
        from sqlalchemy import text

        from llw.db import engine
        with engine().connect() as c:
            df = pd.read_sql(text("""SELECT a.cell_id, count(DISTINCT s.asset_id) n FROM asset_month_status s
                                     JOIN asset a ON a.asset_id = s.asset_id WHERE a.valid_to IS NULL GROUP BY 1"""), c)
        return dict(zip(df["cell_id"], df["n"].astype(int)))
    except Exception:  # noqa: BLE001
        return {"C01": 113, "C02": 124, "C03": 115, "C04": 88, "C05": 131}


def load_tracks(engine_key: str, cell: str):
    d = settings().data_dir / "baselines" / cell / engine_key
    snaps = sorted((d / "tracker").glob("*.pkl"))
    if not snaps:
        return None, None
    s = pickle.loads(snaps[-1].read_bytes())
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    return s["tracks"], {"snapshot": snaps[-1].name, "aoi": meta.get("aoi_hash")}


def month_end(d: date) -> date:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def alert_month(t) -> date | None:
    if t.alert_month:
        return t.alert_month
    if t.alert_code:
        y, m = t.alert_code.split("-")[1:3]
        return date(int(y), int(m), 1)
    return None


def dedupe_by_alert(tracks) -> list:
    """One record per alert code (several tracks can be re-linked to one alert). The representative is the
    earliest-alerted track; the alert counts as reverted only if ALL its tracks ended TRANSIENT."""
    by = defaultdict(list)
    for t in tracks:
        if t.alert_code:
            by[t.alert_code].append(t)
    out = []
    for code, ts in by.items():
        ts = sorted(ts, key=lambda t: (alert_month(t), t.tid))
        r = copy.copy(ts[0])
        r.state = "TRANSIENT" if all(t.state == "TRANSIENT" for t in ts) else next(
            t.state for t in ts if t.state != "TRANSIENT")
        r.first_seen = min(t.first_seen for t in ts)
        r.closed_on = max((t.closed_on for t in ts if t.closed_on), default=None)
        r.footprint = np.unique(np.concatenate([t.footprint for t in ts]))
        out.append(r)
    return out


def q(v, p):
    return float(np.percentile(v, p)) if len(v) else None


def engine_stats(engine_key: str, assets: dict[str, int]) -> dict:
    out = {"engine_key": engine_key, "cells": {}}
    al_all = []
    for cell in CELLS:
        tracks, meta = load_tracks(engine_key, cell)
        if tracks is None:
            continue
        al = dedupe_by_alert(tracks)
        al_all += [(cell, t) for t in al]
        out["cells"][cell] = {"snapshot": meta["snapshot"], "tracks": len(tracks),
                              "final_state": dict(Counter(t.state for t in tracks)), "alerted": len(al),
                              "alerted_reverted": sum(t.state == "TRANSIENT" for t in al)}
    if not al_all:
        return out
    n = len(al_all)
    rev = [t.state == "TRANSIENT" for _, t in al_all]
    out["alerted"] = n
    out["revert_rate"] = float(np.mean(rev))
    old = [t.state == "TRANSIENT" for _, t in al_all if alert_month(t) <= date(2025, 10, 1)]
    out["revert_rate_alerts_with_12m_followup"] = float(np.mean(old)) if old else None
    out["n_alerts_with_12m_followup"] = len(old)
    out["by_type"] = {}
    for ty in ("BUILT", "FILL", "AGRI_INGRESS", "WATER_LOSS"):
        s = [t for _, t in al_all if t.change_type == ty]
        if s:
            out["by_type"][ty] = {"alerted": len(s), "revert_rate": float(np.mean([t.state == "TRANSIENT" for t in s])),
                                  "confirmed_share": float(np.mean([t.confirmed for t in s]))}
    out["by_zone"] = {z: {"alerted": c, "revert_rate": float(np.mean([t.state == "TRANSIENT" for _, t in al_all
                                                                       if t.zone == z]))}
                      for z, c in Counter(t.zone for _, t in al_all).items()}
    strat = defaultdict(lambda: [0, 0, 0])
    for cell, v in out["cells"].items():
        s = strat[STRATUM[cell]]
        s[0] += v["alerted"]
        s[1] += assets.get(cell, 0)
        s[2] += v["alerted_reverted"]
        v["per_100_assets_month"] = 100 * v["alerted"] / max(assets.get(cell, 1) * N_MONTHS, 1)
        v["revert_rate"] = v["alerted_reverted"] / max(v["alerted"], 1)
    out["by_stratum"] = {k: {"alerted": a, "assets": na, "per_100_assets_month": 100 * a / max(na * N_MONTHS, 1),
                             "revert_rate": r / max(a, 1)} for k, (a, na, r) in strat.items()}
    tot_assets = sum(assets.get(c, 0) for c in out["cells"])
    out["per_100_assets_month"] = 100 * n / max(tot_assets * N_MONTHS, 1)
    out["non_reverted_per_100_assets_month"] = 100 * (n - sum(rev)) / max(tot_assets * N_MONTHS, 1)
    cal = defaultdict(lambda: [0, 0])
    for _, t in al_all:
        m = alert_month(t).month
        cal[m][0] += 1
        cal[m][1] += t.state == "TRANSIENT"
    out["by_alert_calendar_month"] = {m: {"alerted": a, "revert_rate": r / a} for m, (a, r) in sorted(cal.items())}
    fs = Counter(t.first_seen.month for _, t in al_all)
    out["by_first_seen_calendar_month"] = dict(sorted(fs.items()))
    lat = np.array([(month_end(alert_month(t)) - t.first_seen).days for _, t in al_all], float)
    out["latency_days"] = {"median": q(lat, 50), "p25": q(lat, 25), "p75": q(lat, 75), "p90": q(lat, 90)}
    out["latency_days_by_type"] = {ty: {"median": q(np.array([(month_end(alert_month(t)) - t.first_seen).days
                                                              for _, t in al_all if t.change_type == ty], float), 50)}
                                   for ty in out["by_type"]}
    early = [t.first_seen < date(2023, 4, 1) for _, t in al_all]
    out["first_seen_in_first_3_monitoring_months_share"] = float(np.mean(early))
    rv = np.array([(t.closed_on - alert_month(t)).days for _, t in al_all if t.state == "TRANSIENT" and t.closed_on], float)
    out["alert_to_revert_days"] = {"median": q(rv, 50), "p25": q(rv, 25), "p75": q(rv, 75), "n": int(rv.size)}
    return out


def pair_stats(ka: str, kb: str) -> dict:
    res = {"a": ka, "b": kb, "cells": {}}
    tot = defaultdict(float)
    type_pairs = Counter()
    for cell in CELLS:
        ta, ma = load_tracks(ka, cell)
        tb, mb = load_tracks(kb, cell)
        if ta is None or tb is None:
            continue
        if ma["aoi"] != mb["aoi"]:
            res["cells"][cell] = {"error": "AOI hash differs; footprints not comparable"}
            continue
        A = dedupe_by_alert(ta)
        B = dedupe_by_alert(tb)
        ua = np.unique(np.concatenate([t.footprint for t in A])) if A else np.zeros(0, np.int64)
        ub = np.unique(np.concatenate([t.footprint for t in B])) if B else np.zeros(0, np.int64)
        a_hit = sum(np.intersect1d(t.footprint, ub, assume_unique=False).size > 0 for t in A)
        b_hit = sum(np.intersect1d(t.footprint, ua, assume_unique=False).size > 0 for t in B)
        for t in A:
            best, bo = None, 0
            for u in B:
                o = np.intersect1d(t.footprint, u.footprint).size
                if o > bo:
                    best, bo = u, o
            if best is not None:
                type_pairs[(t.change_type, best.change_type)] += 1
        inter = np.intersect1d(ua, ub).size
        uni = np.union1d(ua, ub).size
        sa, sb = {t.asset_idx for t in A}, {t.asset_idx for t in B}
        c = {"alerted_a": len(A), "alerted_b": len(B), "a_overlapping_b": int(a_hit), "b_overlapping_a": int(b_hit),
             "pixel_iou_alerted_union": inter / uni if uni else None,
             "asset_jaccard": len(sa & sb) / len(sa | sb) if sa | sb else None,
             "assets_a": len(sa), "assets_b": len(sb), "assets_both": len(sa & sb)}
        res["cells"][cell] = c
        for k in ("alerted_a", "alerted_b", "a_overlapping_b", "b_overlapping_a", "assets_a", "assets_b", "assets_both"):
            tot[k] += c[k]
        tot["inter"] += inter
        tot["union"] += uni
    res["total"] = {**{k: int(v) for k, v in tot.items()},
                    "share_a_overlapping_b": tot["a_overlapping_b"] / max(tot["alerted_a"], 1),
                    "share_b_overlapping_a": tot["b_overlapping_a"] / max(tot["alerted_b"], 1),
                    "pixel_iou_alerted_union": tot["inter"] / max(tot["union"], 1),
                    "asset_jaccard": tot["assets_both"] / max(tot["assets_a"] + tot["assets_b"] - tot["assets_both"], 1)}
    matched = sum(type_pairs.values())
    res["type_agreement_of_overlapping_a"] = (sum(v for (x, y), v in type_pairs.items() if x == y) / matched
                                              if matched else None)
    res["type_pairs"] = {f"{x}->{y}": v for (x, y), v in type_pairs.most_common()}
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engines", required=True)
    ap.add_argument("--pairs", default="")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    assets = asset_counts()
    res = {"assets": assets, "months": N_MONTHS, "engines": {}, "pairs": []}
    for k in a.engines.split(","):
        res["engines"][k] = engine_stats(k, assets)
    for p in filter(None, a.pairs.split(",")):
        x, y = p.split(":")
        res["pairs"].append(pair_stats(x, y))
    out = Path(a.out or settings().data_dir / "eval" / "change_proxies.json")
    out.write_text(json.dumps(res, indent=1, default=str))
    for k, e in res["engines"].items():
        print(k, {kk: e.get(kk) for kk in ("alerted", "revert_rate", "per_100_assets_month", "latency_days")})
    for p in res["pairs"]:
        print(p["a"], p["b"], p["total"], p["type_agreement_of_overlapping_a"])
    print(out)


if __name__ == "__main__":
    main()
