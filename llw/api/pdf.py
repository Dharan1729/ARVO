"""PDF generation with matplotlib only (no extra system deps): alert dossier and monthly report.

A tiny flow-layout helper (:class:`Doc`) handles headings, paragraphs, key/value blocks and paginated tables.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402
from matplotlib.patches import Polygon as MplPolygon, Rectangle  # noqa: E402

from llw.api.common import DISCLAIMER  # noqa: E402
from llw.api.dbutil import rows  # noqa: E402
from llw.config import settings  # noqa: E402

A4 = (8.27, 11.69)
M_L, M_R, M_T, M_B = 0.07, 0.93, 0.95, 0.06
BRAND = "#0b4f6c"
SEV_COLORS = {"HIGH": "#c62828", "MEDIUM": "#ef6c00", "LOW": "#f9a825", "INFO": "#607d8b"}


class Doc:
    def __init__(self, title: str, footer: str):
        self.buf = io.BytesIO()
        self.pdf = PdfPages(self.buf, metadata={"Title": title, "Creator": "Lake & Land Watch"})
        self.title, self.footer = title, footer
        self.page_no = 0
        self.fig = None
        self.y = M_T
        self.new_page()

    # -- page management
    def new_page(self):
        if self.fig is not None:
            self._finish_page()
        self.page_no += 1
        self.fig = plt.figure(figsize=A4)
        self.fig.text(M_L, 0.975, self.title, fontsize=8, color="#555")
        self.fig.add_artist(plt.Line2D([M_L, M_R], [0.968, 0.968], color=BRAND, lw=1))
        self.y = M_T

    def _finish_page(self):
        self.fig.text(M_L, 0.03, self.footer, fontsize=6.5, color="#555")
        self.fig.text(M_R, 0.03, f"page {self.page_no}", fontsize=6.5, color="#555", ha="right")
        self.pdf.savefig(self.fig)
        plt.close(self.fig)

    def need(self, h: float):
        if self.y - h < M_B:
            self.new_page()

    # -- flow elements
    def heading(self, text: str, size: float = 12, keep_with: float = 0.0):
        self.need(0.04 + keep_with)
        self.y -= 0.012
        self.fig.text(M_L, self.y, text, fontsize=size, weight="bold", color=BRAND, va="top")
        self.y -= size / 72 / A4[1] + 0.012

    def para(self, text: str, size: float = 8, color: str = "#222", width: int = 115, box: str | None = None):
        lines = []
        for p in str(text).split("\n"):
            lines += textwrap.wrap(p, width) or [""]
        lh = size * 1.35 / 72 / A4[1]
        self.need(lh * len(lines) + 0.01)
        if box:
            h = lh * len(lines) + 0.012
            self.fig.add_artist(Rectangle((M_L - 0.008, self.y - h + 0.004), M_R - M_L + 0.016, h,
                                          transform=self.fig.transFigure, facecolor=box, edgecolor="none"))
        for ln in lines:
            self.fig.text(M_L, self.y, ln, fontsize=size, color=color, va="top")
            self.y -= lh
        self.y -= 0.006

    def kv(self, pairs: list[tuple[str, object]], size: float = 8, x0: float = M_L, key_w: float = 0.22,
           width: int = 80):
        lh = size * 1.4 / 72 / A4[1]
        for k, v in pairs:
            vlines = textwrap.wrap("—" if v in (None, "") else str(v), width) or ["—"]
            self.need(lh * len(vlines))
            self.fig.text(x0, self.y, k, fontsize=size, color="#555", va="top")
            for ln in vlines:
                self.fig.text(x0 + key_w, self.y, ln, fontsize=size, color="#111", va="top")
                self.y -= lh
        self.y -= 0.005

    def table(self, cols: list[str], data: list[list], widths: list[float], size: float = 7, wrap: int = 40):
        lh = size * 1.45 / 72 / A4[1]
        xs = [M_L]
        for w in widths[:-1]:
            xs.append(xs[-1] + w * (M_R - M_L))

        def header():
            self.need(lh * 2)
            self.fig.add_artist(Rectangle((M_L - 0.004, self.y - lh + 0.002), M_R - M_L + 0.008, lh,
                                          transform=self.fig.transFigure, facecolor="#e3eef3", edgecolor="none"))
            for x, c in zip(xs, cols):
                self.fig.text(x, self.y, c, fontsize=size, weight="bold", va="top")
            self.y -= lh
        header()
        if not data:
            self.para("(none)", size=size, color="#777")
            return
        for r in data:
            cells = [textwrap.wrap("" if v is None else str(v), max(6, int(wrap * w / max(widths)))) or [""]
                     for v, w in zip(r, widths)]
            n = max(len(c) for c in cells)
            if self.y - lh * n < M_B:
                self.new_page()
                header()
            for x, c in zip(xs, cells):
                for i, ln in enumerate(c):
                    self.fig.text(x, self.y - i * lh, ln, fontsize=size, va="top")
            self.y -= lh * n
        self.y -= 0.008

    def axes(self, h: float, x0: float = M_L, w: float | None = None):
        self.need(h)
        ax = self.fig.add_axes((x0, self.y - h, (w or (M_R - M_L)), h))
        return ax

    def advance(self, h: float):
        self.y -= h

    def close(self) -> bytes:
        self._finish_page()
        self.pdf.close()
        return self.buf.getvalue()


# ------------------------------------------------------------------ geometry plotting
def _polys(geom: dict | None):
    if not geom:
        return []
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPolygon":
        return geom["coordinates"]
    return []


def _plot_geom(ax, geom, **kw):
    for poly in _polys(geom):
        for i, ring in enumerate(poly):
            ax.add_patch(MplPolygon(ring, closed=True, **({**kw, "fill": kw.get("fill", False) and i == 0})))


def _map_snapshot(ax, pkg: dict):
    import math
    gov, buf = pkg.get("governing_boundary") or {}, pkg.get("buffer_boundary") or {}
    if buf.get("geometry"):
        _plot_geom(ax, buf["geometry"], fill=False, edgecolor="#00838f", lw=1, ls="--", label="buffer")
    if gov.get("geometry"):
        _plot_geom(ax, gov["geometry"], fill=True, facecolor="#bbdefb", edgecolor="#0d47a1", lw=1.4, alpha=0.8)
    _plot_geom(ax, pkg["geometry"], fill=True, facecolor="#ff00c880", edgecolor="#c2185b", lw=1.5)
    ax.autoscale_view()
    ax.set_aspect(1 / math.cos(math.radians(pkg["centroid"]["lat"] or 17)))
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4))
    ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(5))
    ax.tick_params(labelsize=6)
    ax.set_xlabel("longitude (°E, WGS84)", fontsize=6)
    ax.set_ylabel("latitude (°N)", fontsize=6)
    ax.set_title("Governing boundary (solid), buffer (dashed), change polygon (magenta)", fontsize=7)
    ax.grid(alpha=0.2)


def _img(path: Path):
    try:
        return plt.imread(str(path))
    except Exception:  # noqa: BLE001
        return None


def _fmt_area(v):
    return "—" if v is None else f"{v:,.0f} m²"


def verification_code(*parts: str) -> str:
    h = hashlib.sha256("|".join(parts).encode()).hexdigest()[:12].upper()
    return f"{h[:4]}-{h[4:8]}-{h[8:]}"


def alert_dossier(pkg: dict, user) -> tuple[bytes, str]:
    now = dt.datetime.now(dt.timezone.utc)
    vcode = verification_code(pkg["alert_code"], pkg["status"], now.isoformat(), user.username)
    doc = Doc(f"Lake & Land Watch — Alert dossier {pkg['alert_code']}",
              f"Verification code {vcode} · generated {now:%Y-%m-%d %H:%M UTC} by {user.username} · "
              f"verify at /api/dossiers/verify/{vcode}")
    a = pkg["asset"]
    doc.heading(f"Alert {pkg['alert_code']} — {a.get('primary_name') or a['asset_code']}", 15)
    sev = pkg.get("severity_label") or "UNRATED"
    doc.para(f"Severity {sev} · status {pkg['status']} · monitoring month {pkg['monitoring_month']} · "
             f"verification code {vcode}", size=9, color=SEV_COLORS.get(sev, "#333"))
    doc.para("NOT A LEGAL DETERMINATION. " + DISCLAIMER, size=8, color="#7f0000", box="#fdecea")
    if pkg.get("reverted"):
        doc.para("REVERTED (change-engine state TRANSIENT): the latest satellite observations no longer show this "
                 "change. It is likely a false or temporary detection; the case status above is unchanged until an "
                 "officer closes it.", size=8, color="#6d4c00", box="#fff3cd")

    # map + key metrics side by side
    top = doc.y
    ax = doc.axes(0.30, M_L, 0.42)
    _map_snapshot(ax, pkg)
    doc.y = top
    za = pkg.get("zone_areas_computed") or {}
    pers = pkg.get("persistence") or {}
    doc.kv([
        ("Asset", f"{a['asset_code']} ({a.get('kind')})"),
        ("District / mandal", f"{a.get('district_name') or a.get('district_code') or '—'} / {a.get('mandal_name') or '—'}"),
        ("Village", a.get("village_name")),
        ("Change type", pkg.get("change_type")),
        ("Detection state", (pkg.get("candidate_state") or "—") + (" (reverted)" if pkg.get("reverted") else "")),
        ("Primary zone", pkg.get("zone")),
        ("Change area", _fmt_area(pkg.get("area_m2")) + (f" (latest extent {_fmt_area(pkg['current_area_m2'])})"
                        if pkg.get("current_area_m2") and pkg.get("area_m2")
                        and pkg["current_area_m2"] < 0.8 * pkg["area_m2"] else "")),
        ("Inside governing", _fmt_area(za.get("inside_governing_m2"))),
        ("Inside buffer", _fmt_area(za.get("inside_buffer_m2"))),
        ("Adjacent ≤100 m", _fmt_area(za.get("adjacent_100m_m2"))),
        ("Confidence", f"{pkg['confidence']:.2f}" if pkg.get("confidence") is not None else None),
        ("Severity score", f"{pkg['severity']:.2f}" if pkg.get("severity") is not None else None),
        ("First seen", pers.get("first_seen")),
        ("Persistence", f"{pers.get('n_obs_supporting') or 0} supporting / {pers.get('n_obs_contradicting') or 0} "
                        f"contradicting obs" + (" (PROVISIONAL)" if pkg.get("provisional") else "")),
        ("Centroid", f"{pkg['centroid']['lat']:.5f} N, {pkg['centroid']['lon']:.5f} E"),
        ("Assignee", pkg.get("assignee")),
    ], x0=M_L + 0.46, key_w=0.15, width=38, size=7.5)
    doc.y = min(doc.y, top - 0.32)
    if pkg.get("summary"):
        doc.para(pkg["summary"], size=8)

    # chips
    chips = [e for e in pkg.get("evidence", []) if e["kind"] in ("CHIP_BEFORE", "CHIP_AFTER", "CLASS_BEFORE",
                                                                  "CLASS_AFTER") and e.get("url")]
    order = {"CHIP_BEFORE": 0, "CHIP_AFTER": 1, "CLASS_BEFORE": 2, "CLASS_AFTER": 3}
    chips.sort(key=lambda e: order[e["kind"]])
    imgs = []
    for e in chips[:4]:
        p = settings().data_dir / "evidence" / e["url"].removeprefix("/evidence/")
        im = _img(p)
        if im is not None:
            imgs.append((e, im))
    if imgs:
        doc.heading("Satellite evidence", 11, keep_with=0.24)
        n = len(imgs)
        w = (M_R - M_L - 0.02 * (n - 1)) / max(n, 2)
        h = 0.20
        doc.need(h + 0.03)
        for i, (e, im) in enumerate(imgs):
            axi = doc.fig.add_axes((M_L + i * (w + 0.02), doc.y - h, w, h))
            axi.imshow(im)
            axi.set_xticks([])
            axi.set_yticks([])
            axi.set_title(f"{e['kind'].replace('_', ' ').title()}\n{e.get('obs_date') or ''} {e.get('collection') or ''}",
                          fontsize=6.5)
        doc.advance(h + 0.035)
        doc.para("Chips: Sentinel-2 L2A (Copernicus, ESA) true colour / land-state class map. "
                 "Yellow = governing boundary, cyan dashed = buffer, magenta = change polygon. "
                 "SHA-256 of each chip is recorded in the evidence register below.", size=6.5, color="#555")

    # time series
    ts = rows("""SELECT o.obs_date, o.water_area_m2, o.valid_fraction FROM observation o JOIN asset a USING (asset_id)
                 WHERE a.asset_code = :c AND o.obs_date >= (now() - interval '24 months')::date ORDER BY o.obs_date""",
              {"c": a["asset_code"]})
    if ts:
        doc.heading("Water extent time series (24 months, observed — not legal)", 11, keep_with=0.19)
        axt = doc.axes(0.16)
        vf = settings().min_valid_fraction
        good = [t for t in ts if t["valid_fraction"] >= vf and t["water_area_m2"] is not None]
        bad = [t for t in ts if t["valid_fraction"] < vf and t["water_area_m2"] is not None]
        if good:
            axt.plot([t["obs_date"] for t in good], [t["water_area_m2"] / 1e4 for t in good], "-o", ms=2.5,
                     color="#1f78b4", lw=1, label="usable obs")
        if bad:
            axt.plot([t["obs_date"] for t in bad], [t["water_area_m2"] / 1e4 for t in bad], "x", ms=3,
                     color="#999", label=f"valid fraction < {vf}")
        if pers.get("first_seen"):
            axt.axvline(dt.date.fromisoformat(pers["first_seen"]), color="#c2185b", lw=1, ls="--", label="first seen")
        axt.set_ylabel("water area (ha)", fontsize=7)
        axt.tick_params(labelsize=6)
        axt.legend(fontsize=6, loc="best")
        axt.grid(alpha=0.25)
        doc.advance(0.19)

    # provenance
    doc.heading("Governing geometry & provenance", 11)
    for label, b in (("Governing boundary", pkg.get("governing_boundary")), ("Buffer", pkg.get("buffer_boundary"))):
        if not b:
            continue
        doc.kv([(label, f"{b['btype']} · legal status {b['legal_status']}" +
                 (" · DERIVED (not notified)" if b.get("is_derived") else "")),
                ("  Source", f"{b.get('publisher') or '—'} [{b.get('source_id') or '—'}] record {b.get('native_id') or '—'}"
                             f" · authority {b.get('authority_level') or '—'} · retrieved {b.get('retrieved_at') or '—'}"),
                ("  Legal instrument", " ".join(str(x) for x in (b.get("instrument_kind"), b.get("instrument_reference"),
                                                                b.get("issued_by"), b.get("issued_on")) if x) or None),
                ("  Derivation", b.get("derivation_rule")),
                ("  Area / accuracy", f"{_fmt_area(b.get('area_m2'))} · positional accuracy "
                                      f"{b.get('positional_accuracy_m') or 'unknown'} m")], size=7.5)
    if a.get("governing_reason"):
        doc.kv([("Why this boundary governs", a["governing_reason"])], size=7.5)
    if a.get("identifiers"):
        doc.kv([("Identifiers", "; ".join(f"{i['scheme']}={i['value']}" for i in a["identifiers"]))], size=7.5)

    doc.heading("Processing provenance (reproducibility)", 11)
    models = (pkg.get("provenance") or {}).get("models") or []
    if models:
        doc.para("Segmentation model(s) behind this alert: " + "; ".join(
            f"{m.get('name')} ({m.get('architecture') or m.get('task')}, sha256 {(m.get('artifact_sha256') or '—')[:16]}, "
            f"{m.get('n_products') or 0} land-state products used, approved by {m.get('approved_by') or 'not yet approved'})"
            for m in models), size=7)
    doc.table(["run", "kind", "code version", "params sha256", "model", "model sha256"],
              [[r["run_id"][:8], r["kind"], r["code_version"], (r["params_sha256"] or "")[:16],
                f"{r.get('model_name') or '—'} {r.get('model_architecture') or ''}", (r.get("model_sha256") or "—")[:16]]
               for r in pkg["provenance"]["runs"]], [0.1, 0.12, 0.14, 0.2, 0.24, 0.2])

    doc.heading("Evidence register", 11)
    doc.table(["kind", "date", "collection", "sha256"],
              [[e["kind"], e.get("obs_date"), e.get("collection"), e["sha256"]] for e in pkg.get("evidence", [])] +
              [[p["kind"], str(p.get("captured_at"))[:16], "field", p["sha256"]]
               for i in pkg.get("inspections", []) for p in i.get("photos", [])],
              [0.16, 0.14, 0.16, 0.54], wrap=70)

    doc.heading("Lifecycle", 11)
    doc.table(["when (UTC)", "from", "to", "reason", "actor", "comment"],
              [[str(t["at"])[:16], t["from_status"], t["to_status"], t["reason_code"], t["actor"], t["comment"]]
               for t in pkg.get("transitions", [])], [0.15, 0.15, 0.17, 0.13, 0.12, 0.28])
    if pkg.get("reviews"):
        doc.heading("Reviews", 10)
        doc.table(["when", "reviewer", "stage", "real change?", "decision", "comment"],
                  [[str(r["at"])[:16], r["reviewer"], r["stage"], r["is_real_change"], r["decision"], r["comment"]]
                   for r in pkg["reviews"]], [0.15, 0.13, 0.1, 0.12, 0.15, 0.35])
    if pkg.get("inspections"):
        doc.heading("Field inspections", 10)
        doc.table(["visited", "inspector", "finding", "photos", "far from alert?", "notes"],
                  [[str(i["visited_at"])[:16], i["inspector"], i["finding"], len(i["photos"]),
                    any((p.get("meta") or {}).get("far_from_alert") for p in i["photos"]), i["notes"]]
                   for i in pkg["inspections"]], [0.15, 0.13, 0.15, 0.08, 0.12, 0.37])
    doc.para("This dossier summarises automated satellite screening and recorded human decisions. It is NOT a legal "
             "determination of encroachment, title or boundary. Boundaries are reproduced from the cited sources "
             "with their stated legal status; DERIVED buffers are computed by rule and are not notified.",
             size=7, color="#7f0000")
    return doc.close(), vcode


def monthly_report_pdf(rep: dict) -> bytes:
    s = rep["summary"]
    doc = Doc(f"Lake & Land Watch — Monthly report {rep['month']} · {rep['district']}",
              f"Generated {rep['generated_at'][:16]} UTC by {rep['generated_by']} · suspected changes — not legal determinations")
    doc.heading(f"Monthly monitoring report — {rep['month']}", 16)
    doc.para(f"Scope: {rep['district']}", size=9)
    cov = s["coverage"]
    doc.kv([("New alerts", f"{s['new_alerts']}  " + ", ".join(f"{k}: {v}" for k, v in s["new_alerts_by_severity"].items())
             + (f" · {s['new_alerts_reverted']} since reverted (TRANSIENT)" if s.get("new_alerts_reverted") else "")),
            ("Status changes", f"{s['status_changes']}  " +
             ", ".join(f"{k}: {v}" for k, v in s["status_changes_by_target"].items())),
            ("Closed cases", s["closed_cases"]),
            ("Monitored assets", cov["monitored_assets"]),
            ("With usable observation", f"{cov['with_usable_observation']} "
             f"({(cov['coverage_fraction'] or 0) * 100:.1f} % coverage, valid fraction ≥ {rep['min_valid_fraction']})"),
            ("Without usable observation", f"{s['assets_without_usable_observation']} — reported explicitly, "
             "NOT treated as 'no change' (FR-C9)")], size=9)
    doc.para(DISCLAIMER, size=7.5, color="#7f0000", box="#fdecea")
    doc.heading("1. New alerts", 12)
    doc.table(["alert", "asset", "district / mandal", "sev", "inside / area m²", "zone", "change", "status"],
              [[a["alert_code"], f"{a['asset_code']} {a['asset_name'] or ''}", f"{a['district'] or ''} / {a['mandal'] or ''}",
                a["severity_label"],
                f"{a.get('inside_m2') or 0:,.0f} / {a['area_m2']:,.0f}" if a["area_m2"] else "", a["zone"], a["change_type"],
                a["status"] + (" · REVERTED" if a.get("reverted") else "")] for a in rep["new_alerts"]],
              [0.13, 0.19, 0.15, 0.06, 0.11, 0.13, 0.11, 0.12])
    doc.heading("2. Status changes", 12)
    doc.table(["when (UTC)", "alert", "from → to", "reason", "actor"],
              [[str(c["at"])[:16], c["alert_code"], f"{c['from_status']} → {c['to_status']}", c["reason_code"], c["actor"]]
               for c in rep["status_changes"]], [0.16, 0.18, 0.36, 0.15, 0.15])
    doc.heading("3. Closed cases", 12)
    doc.table(["when (UTC)", "alert", "asset", "closed by"],
              [[str(c["at"])[:16], c["alert_code"], c["asset_code"], c["actor"]] for c in rep["closed_cases"]],
              [0.2, 0.25, 0.3, 0.25])
    doc.heading("4. Monitored assets without a usable observation", 12)
    doc.table(["asset", "name", "district / mandal", "obs in month", "best valid fraction"],
              [[a["asset_code"], a["asset_name"], f"{a['district'] or ''} / {a['mandal'] or ''}", a["n_obs"],
                f"{a['best_valid_fraction']:.2f}" if a["best_valid_fraction"] is not None else "none"]
               for a in rep["assets_without_usable_observation"]], [0.18, 0.3, 0.24, 0.12, 0.16])
    return doc.close()
