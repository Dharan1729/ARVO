"""Evaluation harness for the change engine.

    python -m llw.change.evaluate report        [--out data/eval/change_report.md]
    python -m llw.change.evaluate export-labels [--n-alerts 120 --n-assets 120 --seed 1]
    python -m llw.change.evaluate import-labels data/eval/labels_<date>.gpkg

(a) **TGRAC consistency** — a *weak* signal only. TGRAC WBS_2011 → WBS_2023 statuses (docs/02 §2.3a) have
    unknown methodology, are asset-level and pre-date most of our monitoring window. We report alert/candidate
    rates per transition class and a rank correlation between "TGRAC recorded new built-up" and "engine found
    BUILT/FILL change". This is NOT accuracy.
(b) **Labelling** — stratified sample of alerts (precision) and of non-alerted assets (recall audit) exported to
    GeoPackage + CSV for human verification; the importer computes event precision, precision@k, and a
    sampling-weighted recall estimate with Wilson 95 % intervals.
(c) **Operational stats** — alerts per 100 assets per month (by cell / stratum), FP proxy (alerts whose tracked
    change later reverted), observation coverage per calendar month (S2 only vs S2+S1), and, when several
    engine keys exist (index vs ml), candidate/alert counts and spatial agreement between them.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from llw.config import settings


def _df(sql: str, **p) -> pd.DataFrame:
    from llw.db import engine
    with engine().connect() as c:
        return pd.read_sql(text(sql), c, params=p)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d, (c + h) / d)


def _stratum() -> dict[str, str]:
    from llw.grid import load_pilot_cells
    return {c.cell_id: c.stratum for c in load_pilot_cells()}


def _ref_transition(rs) -> tuple[str | None, str | None]:
    if not isinstance(rs, dict):
        return None, None
    a = next((v for k, v in rs.items() if "2011" in k), None)
    b = next((v for k, v in rs.items() if "2023" in k), None)
    return a, b


def _short(s: str | None) -> str:
    if not s:
        return "?"
    s = s.lower()
    if "built" in s:
        return "Built" + ("(T)" if "total" in s else "(P)")
    if "agri" in s:
        return "Agri" + ("(T)" if "total" in s else "(P)")
    if "reservoir" in s:
        return "Reservoir"
    if "live" in s:
        return "Live"
    return s[:12]


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 3 or np.std(x) == 0 or np.std(y) == 0:
        return float("nan")
    rx, ry = pd.Series(x).rank().to_numpy(), pd.Series(y).rank().to_numpy()
    return float(np.corrcoef(rx, ry)[0, 1])


# ======================================================================== report
def tgrac_consistency(engine_key: str | None) -> tuple[pd.DataFrame, dict]:
    ek = "AND cc.engine_key = :ek" if engine_key else ""
    a = _df(f"""
        SELECT a.asset_id::text, a.asset_code, a.cell_id, a.reference_status,
          (SELECT count(*) FROM alert al WHERE al.asset_id = a.asset_id) AS n_alerts,
          (SELECT count(*) FROM alert al WHERE al.asset_id = a.asset_id AND al.change_type IN ('BUILT','FILL')) AS n_alerts_built_fill,
          (SELECT count(*) FROM alert al WHERE al.asset_id = a.asset_id AND al.change_type = 'AGRI_INGRESS') AS n_alerts_agri,
          (SELECT count(*) FROM change_candidate cc WHERE cc.asset_id = a.asset_id AND cc.state <> 'TRANSIENT' {ek}) AS n_cand_persist,
          (SELECT count(*) FROM change_candidate cc WHERE cc.asset_id = a.asset_id AND cc.state <> 'TRANSIENT'
              AND cc.change_type IN ('BUILT','FILL') {ek}) AS n_cand_built_fill
        FROM asset a WHERE a.valid_to IS NULL
          AND EXISTS (SELECT 1 FROM asset_month_status s WHERE s.asset_id = a.asset_id)""",
            **({"ek": engine_key} if engine_key else {}))
    if a.empty:
        return a, {}
    tr = a["reference_status"].apply(_ref_transition)
    a["s2011"] = [_short(x[0]) for x in tr]
    a["s2023"] = [_short(x[1]) for x in tr]
    a["transition"] = a["s2011"] + "→" + a["s2023"]
    g = a.groupby("transition").agg(assets=("asset_id", "count"),
                                    alerts_per_asset=("n_alerts", "mean"),
                                    share_with_built_fill_alert=("n_alerts_built_fill", lambda s: (s > 0).mean()),
                                    share_with_agri_alert=("n_alerts_agri", lambda s: (s > 0).mean()),
                                    share_with_persistent_candidate=("n_cand_persist", lambda s: (s > 0).mean()),
                                    share_with_built_fill_candidate=("n_cand_built_fill", lambda s: (s > 0).mean()))
    g = g.sort_values("assets", ascending=False)
    new_built = (~a["s2011"].str.startswith("Built") & a["s2023"].str.startswith("Built")).astype(int).to_numpy()
    known = (a["s2011"] != "?") & (a["s2023"] != "?")
    st = {"assets_with_reference_status": int(known.sum()),
          "assets_tgrac_new_builtup": int(new_built[known.to_numpy()].sum()),
          "spearman_newbuilt_vs_builtfill_alert": _spearman(new_built[known], (a["n_alerts_built_fill"] > 0)[known].astype(int).to_numpy()),
          "spearman_newbuilt_vs_builtfill_candidate": _spearman(new_built[known], (a["n_cand_built_fill"] > 0)[known].astype(int).to_numpy())}
    return g, st


def operational(engine_key: str | None) -> dict:
    strat = _stratum()
    out: dict = {}
    al = _df("""SELECT cell_id, monitoring_month, change_type, severity_label, provisional, candidate_state,
                       status::text AS status, engine_key FROM alert""")
    ams = _df("""SELECT a.cell_id, s.month, s.status, s.seasonal_basin_dry FROM asset_month_status s
                 JOIN asset a ON a.asset_id = s.asset_id WHERE a.valid_to IS NULL""")
    if not ams.empty:
        n_assets = ams.groupby("cell_id")["month"].apply(lambda m: m.size / max(m.nunique(), 1))
        months = ams.groupby("cell_id")["month"].nunique()
        rows = []
        for cell in sorted(ams["cell_id"].dropna().unique()):
            na = al[al["cell_id"] == cell]
            rows.append({"cell": cell, "stratum": strat.get(cell, "?"), "assets": int(round(n_assets[cell])),
                         "months": int(months[cell]), "alerts": int(len(na)),
                         "alerts_per_100_assets_per_month": round(100 * len(na) / max(n_assets[cell] * months[cell], 1), 3),
                         "High": int((na["severity_label"] == "High").sum()),
                         "Medium": int((na["severity_label"] == "Medium").sum()),
                         "Low": int((na["severity_label"] == "Low").sum()),
                         "provisional": int(na["provisional"].sum()) if len(na) else 0,
                         "reverted_fp_proxy": int((na["candidate_state"] == "TRANSIENT").sum())})
        out["per_cell"] = pd.DataFrame(rows)
        ams["cal_month"] = pd.to_datetime(ams["month"]).dt.month
        cov = ams.groupby("cal_month").agg(
            asset_months=("status", "size"),
            s2_observed=("status", lambda s: (s == "OBSERVED").mean()),
            s2_observed_or_partial=("status", lambda s: s.isin(["OBSERVED", "PARTIAL"]).mean()),
            s2_or_s1=("status", lambda s: (s != "NO_OBSERVATION").mean()),
            basin_dry_share=("seasonal_basin_dry", "mean"))
        out["coverage_by_calendar_month"] = cov.round(3)
    if not al.empty:
        out["alerts_by_type_severity"] = pd.crosstab(al["change_type"], al["severity_label"])
        out["alerts_by_month"] = al.groupby(pd.to_datetime(al["monitoring_month"]).dt.strftime("%Y-%m")).size()
    cc = _df("""SELECT engine_key, cell_id, state, change_type, confirmed FROM change_candidate""")
    if not cc.empty:
        out["candidates_by_engine_state"] = pd.crosstab([cc["engine_key"], cc["cell_id"]], cc["state"])
        out["candidates_by_engine_type"] = pd.crosstab(cc["engine_key"], cc["change_type"])
    keys = sorted(cc["engine_key"].dropna().unique()) if not cc.empty else []
    if len(keys) >= 2:
        agree = []
        for i, k1 in enumerate(keys):
            for k2 in keys[i + 1:]:
                r = _df("""
                    WITH a AS (SELECT candidate_id, geom FROM change_candidate WHERE engine_key = :k1 AND state = 'ALERTED'),
                         b AS (SELECT candidate_id, geom FROM change_candidate WHERE engine_key = :k2 AND state = 'ALERTED')
                    SELECT (SELECT count(*) FROM a) AS n1, (SELECT count(*) FROM b) AS n2,
                           (SELECT count(*) FROM a WHERE EXISTS (SELECT 1 FROM b WHERE ST_Intersects(a.geom, b.geom))) AS n1_matched,
                           (SELECT count(*) FROM b WHERE EXISTS (SELECT 1 FROM a WHERE ST_Intersects(a.geom, b.geom))) AS n2_matched""",
                        k1=k1, k2=k2).iloc[0]
                agree.append({"engine_a": k1, "engine_b": k2, "alerted_a": int(r.n1), "alerted_b": int(r.n2),
                              "a_overlapping_b": int(r.n1_matched), "b_overlapping_a": int(r.n2_matched)})
        out["engine_agreement"] = pd.DataFrame(agree)
    return out


def _md(df) -> str:
    if df is None or (hasattr(df, "empty") and df.empty):
        return "_(no data)_\n"
    if isinstance(df, pd.Series):
        df = df.to_frame("n")
    try:
        return df.to_markdown() + "\n"
    except ImportError:   # tabulate not installed
        return "```\n" + df.to_string() + "\n```\n"


def report(out: Path, engine_key: str | None = None) -> Path:
    runs = _df("""SELECT kind, status, started_at, finished_at, params->>'engine_key' AS engine_key,
                         params->>'mode' AS mode, params->>'cells' AS cells
                  FROM pipeline_run WHERE kind IN ('BASELINE','CHANGE','MONTHLY_CLOSE','EVIDENCE')
                  ORDER BY started_at DESC LIMIT 15""")
    op = operational(engine_key)
    tg, tst = tgrac_consistency(engine_key)
    lab = sorted((settings().data_dir / "eval").glob("label_results_*.json"))
    L = [f"# Change-engine evaluation report\n", f"_Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC_\n",
         "All thresholds are uncalibrated heuristics (config/change.yaml). Numbers below are *operational* "
         "measurements of what the engine produced; they are **not** accuracy. Accuracy needs the labelling "
         "workflow in §4.\n", "## 1. Runs\n", _md(runs),
         "## 2. Operational statistics\n", "### Alerts per cell\n", _md(op.get("per_cell")),
         "`reverted_fp_proxy` = alerts whose tracked change later reverted (candidate TRANSIENT) — an upper-bound "
         "proxy for false alerts, not a measured false-positive rate.\n",
         "### Alerts by type × severity\n", _md(op.get("alerts_by_type_severity")),
         "### Alerts by monitoring month\n", _md(op.get("alerts_by_month")),
         "### Observation coverage by calendar month (share of asset-months)\n",
         _md(op.get("coverage_by_calendar_month")),
         "`s2_observed` = ≥1 S2 date with ≥90 % of the governing geometry clear; `s2_or_s1` adds Sentinel-1.\n",
         "### Candidates by engine × state\n", _md(op.get("candidates_by_engine_state")),
         "### Candidates by engine × type\n", _md(op.get("candidates_by_engine_type")),
         "### Engine agreement (alerted tracks overlapping)\n", _md(op.get("engine_agreement")),
         "## 3. Consistency with TGRAC reference statuses (weak signal, NOT accuracy)\n",
         "TGRAC WBS statuses have unknown methodology, are asset-level, and agricultural statuses reverse often "
         "(docs/02 §2.3a). Expect *more* BUILT/FILL detections on assets TGRAC records as newly built-up than on "
         "Live→Live assets; the size of that difference is only a sanity check.\n",
         _md(tg), "```\n" + json.dumps(tst, indent=1, default=str) + "\n```\n",
         "## 4. Human-verified accuracy\n"]
    if lab:
        L.append("```\n" + lab[-1].read_text() + "\n```\n")
    else:
        L.append("No labels imported yet. Run `python -m llw.change.evaluate export-labels`, label the GeoPackage, "
                 "then `import-labels`.\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L))
    return out


# ======================================================================== labelling
def export_labels(n_alerts: int, n_assets: int, seed: int, out_dir: Path) -> Path:
    import geopandas as gpd
    import shapely
    rng = np.random.default_rng(seed)
    al = _df("""SELECT al.alert_code, a.asset_code, al.cell_id, al.change_type, al.zone::text AS zone, al.severity_label,
                       al.severity, al.confidence, al.area_m2, al.first_seen, al.monitoring_month, al.provisional,
                       al.engine_key, ST_AsBinary(al.geom) AS wkb,
                       (SELECT string_agg(e.kind || '=' || e.uri, ' | ') FROM evidence_item e WHERE e.alert_id = al.alert_id) AS evidence
                FROM alert al JOIN asset a ON a.asset_id = al.asset_id WHERE a.valid_to IS NULL""")
    # stratified: equal share per (cell, change_type), remainder random
    if not al.empty:
        al["stratum"] = al["cell_id"] + "/" + al["change_type"]
        per = max(1, n_alerts // max(al["stratum"].nunique(), 1))
        pick = al.groupby("stratum", group_keys=False).apply(
            lambda g: g.sample(min(len(g), per), random_state=int(rng.integers(1e9))))
        rest = al.drop(pick.index)
        if len(pick) < n_alerts and len(rest):
            pick = pd.concat([pick, rest.sample(min(len(rest), n_alerts - len(pick)), random_state=seed)])
        al = pick
        al["sampling_weight"] = 1.0
    asts = _df("""SELECT a.asset_code, a.cell_id, a.reference_status::text AS reference_status,
                         ST_AsBinary(b.geom) AS wkb
                  FROM asset a JOIN asset_boundary b ON b.boundary_id = a.governing_boundary_id
                  WHERE a.valid_to IS NULL AND EXISTS (SELECT 1 FROM asset_month_status s WHERE s.asset_id = a.asset_id)
                    AND NOT EXISTS (SELECT 1 FROM alert al WHERE al.asset_id = a.asset_id)""")
    n_pop = len(asts)
    if not asts.empty:
        asts = asts.sample(min(len(asts), n_assets), random_state=seed)
        asts["sampling_weight"] = n_pop / max(len(asts), 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"labels_{date.today():%Y%m%d}.gpkg"
    for name, df, cols in (("alerts_to_label", al, ["label_is_real_change", "label_change_type", "label_notes", "labeller"]),
                           ("assets_to_audit", asts, ["label_has_new_change", "label_change_type", "label_first_seen",
                                                      "label_notes", "labeller"])):
        if df is None or df.empty:
            continue
        g = gpd.GeoDataFrame(df.drop(columns=["wkb"]), geometry=shapely.from_wkb([bytes(b) for b in df["wkb"]]),
                             crs="EPSG:4326")
        for c in cols:
            g[c] = None
        g.to_file(p, layer=name, driver="GPKG")
        g.drop(columns="geometry").to_csv(p.with_name(f"{p.stem}_{name}.csv"), index=False)
    (out_dir / f"{p.stem}_README.txt").write_text(
        "alerts_to_label: set label_is_real_change = yes/no (real physical change of the claimed type, judged on "
        "the evidence chips + any higher-resolution reference), label_change_type if different.\n"
        "assets_to_audit (no alert raised): set label_has_new_change = yes/no for a NEW change (FILL/BUILT/"
        "AGRI_INGRESS/WATER_LOSS) inside governing+buffer during the monitored period.\n"
        f"Non-alerted population = {n_pop} assets; sampling_weight scales audited misses to the population.\n")
    return p


def import_labels(path: Path) -> dict:
    import geopandas as gpd
    yes = lambda v: str(v).strip().lower() in ("yes", "y", "true", "1")  # noqa: E731
    lab = lambda v: v is not None and str(v).strip() not in ("", "None", "nan")  # noqa: E731
    a = gpd.read_file(path, layer="alerts_to_label")
    a = a[a["label_is_real_change"].apply(lab)].copy()
    a["tp"] = a["label_is_real_change"].apply(yes)
    a["rank"] = (a["severity"] * a["confidence"]).rank(ascending=False, method="first")
    res: dict = {"labelled_alerts": int(len(a)), "true_alerts": int(a["tp"].sum())}
    res["precision"] = a["tp"].mean() if len(a) else float("nan")
    res["precision_ci95"] = wilson(int(a["tp"].sum()), len(a))
    for k in (10, 25, 50, 100):
        top = a.sort_values("rank").head(k)
        if len(top) == k:
            res[f"precision_at_{k}"] = float(top["tp"].mean())
    res["precision_by_type"] = a.groupby("change_type")["tp"].agg(["mean", "size"]).round(3).to_dict("index")
    try:
        s = gpd.read_file(path, layer="assets_to_audit")
        s = s[s["label_has_new_change"].apply(lab)].copy()
        miss = s["label_has_new_change"].apply(yes)
        w = float(s["sampling_weight"].iloc[0]) if len(s) else 0.0
        est_missed = float(miss.sum()) * w
        tp = float(a["tp"].sum())
        res.update({"audited_assets": int(len(s)), "audited_misses": int(miss.sum()),
                    "estimated_missed_events": round(est_missed, 1),
                    "recall_estimate": round(tp / (tp + est_missed), 3) if (tp + est_missed) else float("nan"),
                    "recall_note": "event recall ≈ true alerts / (true alerts + audited misses × sampling weight); "
                                   "true alerts are from the labelled alert sample only (lower bound if not all "
                                   "alerts were labelled)."})
    except Exception as e:  # noqa: BLE001
        res["recall_note"] = f"no audit layer: {e}"
    out = settings().data_dir / "eval" / f"label_results_{datetime.now():%Y%m%d_%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llw.change.evaluate")
    ap.add_argument("command", choices=["report", "export-labels", "import-labels"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--out", default=str(settings().data_dir / "eval" / "change_report.md"))
    ap.add_argument("--engine-key")
    ap.add_argument("--n-alerts", type=int, default=120)
    ap.add_argument("--n-assets", type=int, default=120)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    if a.command == "report":
        print(report(Path(a.out), a.engine_key))
    elif a.command == "export-labels":
        print(export_labels(a.n_alerts, a.n_assets, a.seed, settings().data_dir / "eval"))
    else:
        if not a.path:
            ap.error("import-labels needs a path")
        print(json.dumps(import_labels(Path(a.path)), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
