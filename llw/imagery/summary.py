"""Measured summary of ingested ARD (markdown to stdout).

  .venv/bin/python -m llw.imagery.summary [--runs]
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd
from sqlalchemy import text

from llw.config import settings
from llw.db import tx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", action="store_true", help="also list INGEST pipeline_run stats")
    a = ap.parse_args()
    root = settings().data_dir / "ard"
    with tx() as c:
        obs = pd.DataFrame(c.execute(text(
            "SELECT cell_id, obs_date, collection sensor, valid_fraction, ard_uri FROM cell_observation")).mappings().all())
        acq = pd.DataFrame(c.execute(text(
            "SELECT collection, extract(year from acquired_at)::int y, count(*) n FROM acquisition GROUP BY 1,2")).all())
        runs = pd.DataFrame(c.execute(text(
            "SELECT run_id, kind, started_at, finished_at, status, stats FROM pipeline_run "
            "WHERE kind LIKE 'INGEST_%' ORDER BY started_at")).mappings().all())
    out = []
    if obs.empty:
        print("no observations")
        return
    obs["year"] = pd.to_datetime(obs.obs_date).dt.year
    for sensor, g in obs.groupby("sensor"):
        out += [f"### {sensor.upper()} ARD count per year x cell", "",
                g.pivot_table(index="year", columns="cell_id", values="obs_date", aggfunc="count", fill_value=0,
                              margins=True).to_markdown(), ""]
        q = g.valid_fraction.quantile([0, .1, .25, .5, .75, .9, 1]).round(3)
        bins = pd.cut(g.valid_fraction, [0, .05, .25, .5, .75, .9, .99, 1.0001], right=False).value_counts().sort_index()
        out += [f"{sensor.upper()} valid_fraction quantiles: " + ", ".join(f"q{int(k*100)}={v}" for k, v in q.items()),
                "", "| valid_fraction bin | ARDs |", "|---|---|"] + [f"| {k} | {v} |" for k, v in bins.items()] + [""]
    # skipped
    rows = []
    for p in sorted(root.glob("*/*/_skipped.parquet")):
        df = pd.read_parquet(p)
        cell, sensor = p.parts[-3], p.parts[-2]
        if len(df):
            df["year"] = df.obs_date.str[:4].astype(int)
            for y, n in df.groupby("year").size().items():
                rows.append({"sensor": sensor, "cell_id": cell, "year": y, "skipped": n})
    if rows:
        sk = pd.DataFrame(rows)
        for sensor, g in sk.groupby("sensor"):
            out += [f"### {sensor.upper()} skipped (valid < 0.05, no ARD) per year x cell", "",
                    g.pivot_table(index="year", columns="cell_id", values="skipped", fill_value=0, margins=True,
                                  aggfunc="sum").to_markdown(), ""]
    # coreg
    cr = []
    for p in sorted(root.glob("*/s2/_coreg.csv")):
        d = pd.read_csv(p, dtype={"date": str})
        d["cell_id"] = p.parts[-3]
        cr.append(d)
    if cr:
        d = pd.concat(cr)
        ok = d[d.status == "ok"]
        out += ["### S2 co-registration QA (vs per-cell reference)", "",
                f"dates measured ok={len(ok)}, insufficient={int((d.status == 'insufficient').sum())}, "
                f"reference={int((d.status == 'reference').sum())}; flagged |shift|>0.5 px: {int(ok.flag.sum())} "
                f"({100 * ok.flag.mean():.1f} %)", ""]
        if len(ok):
            out += ["| cell | n | median |shift| px | p90 | p99 | max | mean dx | mean dy | flagged |", "|---|---|---|---|---|---|---|---|---|"]
            for cid, g in ok.groupby("cell_id"):
                out.append(f"| {cid} | {len(g)} | {g.shift_px.median():.3f} | {g.shift_px.quantile(.9):.3f} | "
                           f"{g.shift_px.quantile(.99):.3f} | {g.shift_px.max():.3f} | {g.dx_px.mean():+.3f} | "
                           f"{g.dy_px.mean():+.3f} | {int(g.flag.sum())} |")
            out.append("")
    # disk
    out += ["### Disk usage", "", "| cell | sensor | files | GB | MB/file |", "|---|---|---|---|---|"]
    for cdir in sorted(root.glob("C*")):
        for sdir in sorted(cdir.glob("s*")):
            fs = list(sdir.glob("????-??-??.tif"))
            b = sum(f.stat().st_size for f in fs)
            if fs:
                out.append(f"| {cdir.name} | {sdir.name} | {len(fs)} | {b / 1e9:.2f} | {b / 1e6 / len(fs):.1f} |")
    out.append("")
    if not acq.empty:
        out += ["### acquisition rows per collection x year", "",
                acq.pivot_table(index="y", columns="collection", values="n", fill_value=0).to_markdown(), ""]
    if a.runs and not runs.empty:
        out += ["### Ingest runs", ""]
        for r in runs.itertuples():
            st = r.stats or {}
            keep = {k: st.get(k) for k in ("tasks", "ard_written", "skipped_low_valid", "failures", "existing",
                                           "wall_s", "task_seconds_p50", "tasks_per_minute", "net_rx_MBps_machine",
                                           "net_rx_bytes_machine", "bytes_written", "boa_offset_detector_disagreements",
                                           "offset_from_data", "granules_excluded")}
            out.append(f"- {r.kind} {r.status} {r.started_at:%Y-%m-%d %H:%M}: {json.dumps(keep)}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
