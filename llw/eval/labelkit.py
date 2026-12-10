"""Labelling kit for REAL ground truth on change alerts (precision) and non-alerted assets (recall audit).

    python -m llw.eval.labelkit export [--n 250 --top 30 --n-audit 60 --seed 7]   # sample + sheet + viewer
    python -m llw.eval.labelkit synth  <sheet.csv>                                  # SYNTHETIC filled copy (tests)
    python -m llw.eval.labelkit score  <filled.csv|.gpkg>                           # precision, rates, CIs

Sampling design (alerts in the `alert` table, i.e. the published engine):
  * certainty set: the top `--top` alerts by severity x confidence (the queue order officers see), weight 1;
    precision@k for k <= top is therefore exact for the queue head, not an estimate.
  * the rest: stratified by change_type x severity_label x candidate_state (ALERTED / TRANSIENT = reverted),
    n_h proportional to sqrt(N_h) with a floor of min(N_h, 3); inside a stratum, units are drawn
    systematically after sorting by cell, so every cell is represented. sampling_weight = N_h / n_h.
  * recall audit: `--n-audit` monitored assets with NO alert, simple random sample, weight = N / n.
Population estimates (precision, false alerts per 100 assets per month) use the weights; their Wilson
intervals use the Kish effective sample size. The sheet is a snapshot: it carries geometry, centroid and
every attribute needed, so it stays valid if alerts are later regenerated.

Labels: label = TRUE_CHANGE | NO_CHANGE | UNSURE (see docs/eval/LABELLING.md). Nothing here writes to the DB.
"""
from __future__ import annotations

import argparse
import html
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from llw.config import settings

STRATUM = {"C01": "urban", "C02": "periurban", "C03": "periurban", "C04": "rural", "C05": "rural"}
MONTHS = 46            # monitoring 2023-01 .. 2026-10
LABELS = ("TRUE_CHANGE", "NO_CHANGE", "UNSURE")
EV_KINDS = ["CHIP_BEFORE", "CHIP_AFTER", "SWIR_BEFORE", "SWIR_AFTER", "CLASS_BEFORE", "CLASS_AFTER", "TIMESERIES"]
LABEL_COLS = ["label", "label_change_type", "label_pre_existing", "label_imagery_used", "label_notes", "labeller",
              "labelled_at"]
AUDIT_COLS = ["audit_has_new_change", "audit_change_type", "audit_notes", "labeller", "labelled_at"]


def out_dir() -> Path:
    p = settings().data_dir / "eval" / "labelling"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _df(sql: str, **p) -> pd.DataFrame:
    from llw.db import engine
    with engine().connect() as c:
        return pd.read_sql(text(sql), c, params=p)


def wayback_url(lon: float, lat: float, zoom: int = 18) -> str:
    return f"https://livingatlas.arcgis.com/wayback/#mapCenter={lon:.6f}%2C{lat:.6f}%2C{zoom}"


def wilson(k: float, n: float, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(max(p * (1 - p) / n + z * z / (4 * n * n), 0.0))
    return (max(0.0, (c - h) / d), min(1.0, (c + h) / d))


# ============================================================================ export
def export(n: int, top: int, n_audit: int, seed: int) -> Path:
    rng = np.random.default_rng(seed)
    al = _df("""
        SELECT al.alert_code, a.asset_code, al.cell_id, al.change_type, al.severity_label, al.severity, al.confidence,
               al.candidate_state, al.zone::text AS zone, al.zone_areas::text AS zone_areas, al.area_m2,
               al.first_seen, al.last_seen, al.monitoring_month, al.confirmed, al.provisional, al.n_obs_supporting,
               al.from_class, al.to_class, al.engine_key, al.asset_coverage,
               ST_X(ST_PointOnSurface(al.geom)) AS lon, ST_Y(ST_PointOnSurface(al.geom)) AS lat,
               ST_AsText(al.geom) AS wkt
        FROM alert al JOIN asset a ON a.asset_id = al.asset_id""")
    ev = _df("SELECT al.alert_code, e.kind, e.uri FROM evidence_item e JOIN alert al ON al.alert_id = e.alert_id")
    evw = ev.pivot_table(index="alert_code", columns="kind", values="uri", aggfunc="first")
    for k in EV_KINDS:
        al[f"ev_{k.lower()}"] = al["alert_code"].map(evw[k] if k in evw else {}).fillna("")
    al["stratum_area"] = al["cell_id"].map(STRATUM)
    al["rank_score"] = al["severity"] * al["confidence"]
    al = al.sort_values(["rank_score", "severity", "alert_code"], ascending=[False, False, True]).reset_index(drop=True)
    al["queue_rank"] = np.arange(1, len(al) + 1)
    al["sample_stratum"] = al["change_type"] + "|" + al["severity_label"] + "|" + al["candidate_state"]
    cert = al.head(top).copy()
    cert["design"] = "certainty_top"
    cert["sampling_weight"] = 1.0
    rest = al.iloc[top:]
    N_h = rest.groupby("sample_stratum").size()
    budget = n - top
    raw = np.sqrt(N_h.astype(float))
    n_h = np.maximum(np.minimum(N_h, 3), np.floor(raw / raw.sum() * budget)).astype(int)
    n_h = np.minimum(n_h, N_h)
    while n_h.sum() < budget and (n_h < N_h).any():                   # hand out the remainder
        gap = ((raw / raw.sum() * budget) - n_h).where(n_h < N_h, -np.inf)
        n_h[gap.idxmax()] += 1
    picks = []
    for h, g in rest.groupby("sample_stratum"):
        g = g.sort_values(["cell_id", "queue_rank"])
        k = int(n_h[h])
        step = len(g) / k
        start = rng.uniform(0, step)
        idx = [int(start + i * step) for i in range(k)]
        s = g.iloc[idx].copy()
        s["design"] = "stratified"
        s["sampling_weight"] = len(g) / k
        picks.append(s)
    samp = pd.concat([cert] + picks).sort_values("queue_rank").reset_index(drop=True)
    samp["wayback_url"] = [wayback_url(x, y) for x, y in zip(samp["lon"], samp["lat"])]
    samp["google_maps_url"] = [f"https://www.google.com/maps/@{y:.6f},{x:.6f},18z/data=!3m1!1e3"
                               for x, y in zip(samp["lon"], samp["lat"])]
    for c in LABEL_COLS:
        samp[c] = ""
    snap = {"snapshot_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "engine_keys": sorted(al["engine_key"].dropna().unique().tolist()), "population_alerts": int(len(al)),
            "population_by_stratum": N_h.to_dict(), "population_by_cell": al.groupby("cell_id").size().to_dict(),
            "certainty_top": top, "sample_size": int(len(samp)), "seed": seed}

    asts = _df("""SELECT a.asset_code, a.cell_id, a.priority,
                         ST_X(ST_PointOnSurface(b.geom)) AS lon, ST_Y(ST_PointOnSurface(b.geom)) AS lat,
                         ST_Area(b.geom::geography) AS area_m2, ST_AsText(b.geom) AS wkt
                  FROM asset a JOIN asset_boundary b ON b.boundary_id = a.governing_boundary_id
                  WHERE a.valid_to IS NULL AND EXISTS (SELECT 1 FROM asset_month_status s WHERE s.asset_id = a.asset_id)
                    AND NOT EXISTS (SELECT 1 FROM alert al WHERE al.asset_id = a.asset_id)""")
    snap["population_assets_without_alert"] = int(len(asts))
    aud = asts.sample(min(len(asts), n_audit), random_state=seed).copy()
    aud["sampling_weight"] = len(asts) / max(len(aud), 1)
    aud["stratum_area"] = aud["cell_id"].map(STRATUM)
    aud["wayback_url"] = [wayback_url(x, y, 17) for x, y in zip(aud["lon"], aud["lat"])]
    for c in AUDIT_COLS:
        aud[c] = ""

    od = out_dir()
    stem = f"label_sheet_{datetime.now():%Y%m%d}"
    samp.drop(columns=["wkt"]).to_csv(od / f"{stem}_alerts.csv", index=False)
    aud.drop(columns=["wkt"]).to_csv(od / f"{stem}_audit.csv", index=False)
    try:
        import geopandas as gpd
        from shapely import wkt as W
        for name, df in (("alerts_to_label", samp), ("assets_to_audit", aud)):
            g = gpd.GeoDataFrame(df.drop(columns=["wkt"]), geometry=[W.loads(s) for s in df["wkt"]], crs="EPSG:4326")
            for c in g.columns:
                if g[c].dtype == object and c != "geometry":
                    g[c] = g[c].astype(str)
            g.to_file(od / f"{stem}.gpkg", layer=name, driver="GPKG")
    except Exception as e:  # noqa: BLE001
        snap["gpkg_error"] = str(e)
    (od / f"{stem}_meta.json").write_text(json.dumps(snap, indent=1, default=str))
    write_viewer(samp, od / f"{stem}_review.html")
    return od / f"{stem}_alerts.csv"


def write_viewer(samp: pd.DataFrame, path: Path) -> None:
    """Static HTML page: one card per sampled alert with the evidence chips and the Wayback link."""
    rel = "../../"          # data/eval/labelling -> data/
    cards = []
    for _, r in samp.iterrows():
        imgs = "".join(f'<figure><img loading="lazy" src="{rel}{html.escape(r[f"ev_{k.lower()}"])}">'
                       f"<figcaption>{k.lower()}</figcaption></figure>"
                       for k in EV_KINDS if r.get(f"ev_{k.lower()}"))
        cards.append(
            f'<section id="{r.alert_code}"><h2>#{r.queue_rank} {r.alert_code} &middot; {r.change_type} &middot; '
            f"{r.severity_label} &middot; {r.candidate_state} &middot; {r.cell_id}</h2>"
            f"<p>zone {r.zone} &middot; {r.area_m2:.0f} m&sup2; &middot; {r.from_class}&rarr;{r.to_class} &middot; "
            f"first seen {r.first_seen} &middot; alert month {r.monitoring_month} &middot; centroid {r.lat:.5f}, {r.lon:.5f} "
            f'&middot; <a href="{r.wayback_url}" target="_blank">Esri Wayback</a> &middot; '
            f'<a href="{r.google_maps_url}" target="_blank">Google satellite</a></p><div class="imgs">{imgs}</div></section>')
    path.write_text(
        "<!DOCTYPE html><meta charset='utf-8'><title>Alert labelling viewer</title><style>"
        "body{font:14px system-ui;margin:16px}section{border-top:1px solid #ccc;padding:8px 0}"
        ".imgs{display:flex;flex-wrap:wrap;gap:6px}figure{margin:0}img{width:240px}figcaption{font-size:11px}"
        "</style><h1>Alert labelling viewer</h1><p>Record labels in the CSV/GeoPackage, not here. "
        "Guide: docs/eval/LABELLING.md</p>" + "".join(cards))


# ============================================================================ synthetic
def synth(path: Path, seed: int = 0) -> Path:
    """Fill a sheet with RANDOM labels so the scorer can be tested. Output is marked SYNTHETIC everywhere."""
    rng = np.random.default_rng(seed)
    df = pd.read_csv(path)
    p_true = {"BUILT": 0.55, "FILL": 0.45, "AGRI_INGRESS": 0.35, "WATER_LOSS": 0.2}
    labs = []
    for _, r in df.iterrows():
        p = p_true.get(r["change_type"], 0.4) * (0.6 if r["candidate_state"] == "TRANSIENT" else 1.0)
        u = rng.random()
        labs.append("UNSURE" if u < 0.08 else ("TRUE_CHANGE" if rng.random() < p else "NO_CHANGE"))
    df["label"] = labs
    df["label_change_type"] = np.where(df["label"] == "TRUE_CHANGE", df["change_type"], "")
    df["labeller"] = "SYNTHETIC-TEST"
    df["labelled_at"] = datetime.now(timezone.utc).date().isoformat()
    out = path.with_name(path.stem + "_SYNTHETIC.csv")
    df.to_csv(out, index=False)
    return out


# ============================================================================ score
def _read(path: Path) -> pd.DataFrame:
    if path.suffix == ".gpkg":
        import geopandas as gpd
        return pd.DataFrame(gpd.read_file(path, layer="alerts_to_label").drop(columns="geometry"))
    return pd.read_csv(path)


def _est(g: pd.DataFrame) -> dict:
    """Weighted precision over decided labels (UNSURE excluded) with Kish-effective-n Wilson CI."""
    d = g[g["label"].isin(["TRUE_CHANGE", "NO_CHANGE"])]
    n = len(d)
    if n == 0:
        return {"n_labelled": int(len(g)), "n_decided": 0}
    w = d["sampling_weight"].to_numpy(float)
    y = (d["label"] == "TRUE_CHANGE").to_numpy(float)
    p = float((w * y).sum() / w.sum())
    n_eff = float(w.sum() ** 2 / (w ** 2).sum())
    lo, hi = wilson(p * n_eff, n_eff)
    return {"n_labelled": int(len(g)), "n_decided": n, "n_unsure": int((g["label"] == "UNSURE").sum()),
            "precision_sample": float(y.mean()), "precision_weighted": p, "ci95": [lo, hi], "n_eff": round(n_eff, 1),
            "population_alerts_represented": float(g["sampling_weight"].sum())}


def score(path: Path, assets: dict | None = None) -> dict:
    df = _read(path)
    df["label"] = df["label"].fillna("").astype(str).str.strip().str.upper()
    bad = sorted(set(df["label"]) - set(LABELS) - {""})
    synthetic = df["labeller"].astype(str).str.contains("SYNTHETIC").any()
    lab = df[df["label"].isin(LABELS)].copy()
    res: dict = {"SYNTHETIC": bool(synthetic), "sheet": str(path), "rows": int(len(df)), "labelled": int(len(lab)),
                 "invalid_label_values": bad}
    res["overall"] = _est(lab)
    d = lab[lab["label"].isin(["TRUE_CHANGE", "NO_CHANGE"])]
    res["unsure_as_false"] = wilson(float((lab["label"] == "TRUE_CHANGE").sum()), float(len(lab)))
    top = lab[lab["design"] == "certainty_top"].sort_values("queue_rank")
    res["precision_at_k"] = {}
    for k in (5, 10, 20, 25, 30):
        t = top[top["queue_rank"] <= k]
        t = t[t["label"].isin(["TRUE_CHANGE", "NO_CHANGE"])]
        if len(top[top["queue_rank"] <= k]) == k and len(t):
            kk = int((t["label"] == "TRUE_CHANGE").sum())
            res["precision_at_k"][k] = {"precision": kk / len(t), "n_decided": int(len(t)), "ci95": wilson(kk, len(t))}
    for col in ("change_type", "severity_label", "candidate_state", "cell_id", "stratum_area", "zone"):
        res[f"by_{col}"] = {str(k): _est(g) for k, g in lab.groupby(col)}
    if len(d):
        ct = d[d["label"] == "TRUE_CHANGE"]
        if "label_change_type" in ct and ct["label_change_type"].notna().any():
            res["type_agreement_true_changes"] = float((ct["label_change_type"].fillna(ct["change_type"]) ==
                                                        ct["change_type"]).mean())
    # false alerts per 100 assets per month = N_alerts_h * (1 - precision_h) / (assets_h * months)
    assets = assets or {"C01": 113, "C02": 124, "C03": 115, "C04": 88, "C05": 131}
    meta_p = Path(str(path).replace("_alerts_SYNTHETIC.csv", "_meta.json").replace("_alerts.csv", "_meta.json"))
    pop_cell = json.loads(meta_p.read_text()).get("population_by_cell", {}) if meta_p.exists() else {}
    fa = {}
    for s in ("urban", "periurban", "rural", "all"):
        g = lab if s == "all" else lab[lab["stratum_area"] == s]
        e = _est(g)
        if not e.get("n_decided"):
            continue
        cells = [c for c, v in STRATUM.items() if s == "all" or v == s]
        n_assets = sum(assets[c] for c in cells)
        # known population size of the area stratum when the export meta is available, else the weight sum
        N = sum(pop_cell.get(c, 0) for c in cells) if pop_cell else e["population_alerts_represented"]
        rate = lambda p: 100 * N * (1 - p) / (n_assets * MONTHS)  # noqa: E731
        fa[s] = {"population_alerts": round(N, 1), "assets": n_assets,
                 "false_alerts_per_100_assets_month": rate(e["precision_weighted"]),
                 "ci95": [rate(e["ci95"][1]), rate(e["ci95"][0])],
                 "all_alerts_per_100_assets_month": 100 * N / (n_assets * MONTHS)}
    res["false_alerts_per_100_assets_month"] = fa
    try:
        au = pd.read_csv(Path(str(path).replace("_alerts", "_audit")))
        au = au[au["audit_has_new_change"].astype(str).str.upper().isin(["YES", "NO"])]
        if len(au):
            miss = (au["audit_has_new_change"].str.upper() == "YES")
            res["recall_audit"] = {"audited": int(len(au)), "misses": int(miss.sum()),
                                   "estimated_missed_assets": float(miss.sum() * au["sampling_weight"].iloc[0]),
                                   "miss_rate_ci95": wilson(int(miss.sum()), len(au))}
    except Exception:  # noqa: BLE001
        pass
    return res


def to_markdown(r: dict) -> str:
    L = []
    if r["SYNTHETIC"]:
        L += ["> **SYNTHETIC LABELS - this output tests the scorer only. These are NOT results.**", ""]
    o = r["overall"]
    L += [f"Sheet `{r['sheet']}`: {r['labelled']} labelled of {r['rows']} rows.", ""]
    if o.get("n_decided"):
        L += [f"- Precision (weighted to the alert population): **{o['precision_weighted']:.3f}** "
              f"[{o['ci95'][0]:.3f}, {o['ci95'][1]:.3f}] (n decided {o['n_decided']}, n_eff {o['n_eff']}, "
              f"UNSURE {o['n_unsure']}); unweighted sample precision {o['precision_sample']:.3f}", ""]
    if r["precision_at_k"]:
        L += ["| k | precision@k | 95 % CI | n decided |", "|---|---|---|---|"]
        L += [f"| {k} | {v['precision']:.2f} | {v['ci95'][0]:.2f}-{v['ci95'][1]:.2f} | {v['n_decided']} |"
              for k, v in r["precision_at_k"].items()]
        L.append("")
    for col in ("change_type", "severity_label", "candidate_state", "stratum_area"):
        L += [f"| {col} | n decided | precision (weighted) | 95 % CI |", "|---|---|---|---|"]
        for k, v in r[f"by_{col}"].items():
            if v.get("n_decided"):
                L.append(f"| {k} | {v['n_decided']} | {v['precision_weighted']:.2f} | "
                         f"{v['ci95'][0]:.2f}-{v['ci95'][1]:.2f} |")
        L.append("")
    L += ["| stratum | false alerts / 100 assets / month | 95 % CI | all alerts / 100 assets / month |",
          "|---|---|---|---|"]
    for k, v in r["false_alerts_per_100_assets_month"].items():
        L.append(f"| {k} | {v['false_alerts_per_100_assets_month']:.2f} | {v['ci95'][0]:.2f}-{v['ci95'][1]:.2f} | "
                 f"{v['all_alerts_per_100_assets_month']:.2f} |")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["export", "synth", "score"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--n", type=int, default=250)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--n-audit", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args(argv)
    if a.cmd == "export":
        print(export(a.n, a.top, a.n_audit, a.seed))
    elif a.cmd == "synth":
        print(synth(Path(a.path)))
    else:
        r = score(Path(a.path))
        stem = Path(a.path).with_suffix("")
        Path(f"{stem}_score.json").write_text(json.dumps(r, indent=1, default=float))
        Path(f"{stem}_score.md").write_text(to_markdown(r))
        print(to_markdown(r))


if __name__ == "__main__":
    main()
