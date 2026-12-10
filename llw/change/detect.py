"""Monthly candidate detection, persistence state machine and cross-month tracking (docs/04 §4.9 steps 5–9).

For each monitoring month M (replayed in order):

1. **Per-observation change flags** (S2 dates in M, final land state vs frozen reference):
   * FILL        bright/dry signature (high SWIR1, BSI>0, low NDVI, dry) where that signature is historically
                 rare for this calendar month, on a pixel that is historically wet / max-extent / vegetated,
                 now S|F|I. (Class F is not predicted per date – fill is this *transition*.)
   * BUILT       now I on a pixel built in < 20 % of reference observations.
   * AGRI_INGRESS now V (not WV) on a pixel historically wet in this calendar month (seasonal test built in:
                 dry-season cultivation of a normally-dry bed is never flagged).
   * WATER_LOSS  now S (not fill) on a max-extent pixel historically wet this month (wet frequency ≥ θ with
                 enough history) — dryness outside the seasonal envelope. S1 "not water" (and not an aquatic-
                 vegetation VH hint) on such pixels also supports it in cloudy months.
2. **Monthly pixel decision**: flagged in ≥ 50 % of the pixel's valid obs; type = most-supported type.
   Shoreline band of the max extent needs ≥ 2 supporting obs (misregistration). Basin-wide drying (≥ 80 %
   of an asset's expected-wet area dry) is a drought/drawdown → WATER_LOSS/AGRI suppressed as SEASONAL.
3. Morphological closing (connectivity only), connected components split by owning asset, MMU filter.
4. **Tracking** (FR-C8): components are matched to the asset's open (or recently closed) tracks by IoU > 0.3
   or containment ≥ 0.5 (growing change) and update them; unmatched components start NEW tracks.
5. **Per-date evidence** for every touched track: a date *supports* if ≥ 50 % of its valid pixels are
   flagged, *contradicts* (reverted) if ≤ 20 %. S1 water over a water-origin track contradicts.
6. **State machine**: NEW → PERSISTENT (≥ k obs over ≥ d days) → ALERTED (alerts.py);
   NEW + contradiction / PERSISTENT + 2 consecutive contradictions → TRANSIENT; stale NEW → TRANSIENT.
   `confirmed` = survived a wet season: still changed in an expected-wet month in which the asset refilled
   elsewhere, or supported both before and after a wet-season window.
7. Scoring (scoring.py).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import shapely
from affine import Affine
from rasterio.features import shapes
from scipy import ndimage

from llw.change import landstate as LS
from llw.change import scoring as SC
from llw.change.baseline import Baseline
from llw.change.config import CHANGE_TYPES, ChangeConfig
from llw.change.io import CellCache, CellGeometry, month_of, next_month
from llw.ml import classes as C

log = logging.getLogger("llw.change.detect")

T_FILL, T_BUILT, T_AGRI, T_WL = 1, 2, 3, 4
TYPE_NAME = {T_FILL: "FILL", T_BUILT: "BUILT", T_AGRI: "AGRI_INGRESS", T_WL: "WATER_LOSS"}
TYPE_CODE = {v: k for k, v in TYPE_NAME.items()}
TO_CLASS = {"FILL": "F", "BUILT": "I", "AGRI_INGRESS": "V", "WATER_LOSS": "S"}
TIE_ORDER = {T_FILL: 4, T_BUILT: 3, T_AGRI: 2, T_WL: 1}
OPEN_STATES = ("NEW", "PERSISTENT", "ALERTED")
_TAX = C.load_taxonomy()


def code_of(cid: int) -> str | None:
    return _TAX.code_of(int(cid)) if cid else None


@dataclass
class Evidence:
    d: date
    sensor: str          # 'S2' | 'S1'
    kind: str            # 'S' support | 'C' contradict | 'A' ambiguous
    valid_share: float
    flag_share: float
    conf: float = 0.0
    wet_month: bool = False


@dataclass
class Track:
    tid: int
    key: str
    asset_idx: int
    footprint: np.ndarray                       # sorted packed positions (cumulative)
    current: np.ndarray                         # latest month's pixels
    first_seen: date
    last_seen: date
    type_px: dict = field(default_factory=lambda: defaultdict(int))
    evidence: list = field(default_factory=list)
    state: str = "NEW"
    confirmed: bool = False
    consec_contra: int = 0
    closed_on: date | None = None
    from_class: str | None = None
    to_class: str | None = None
    change_type: str | None = None
    water_origin: bool = False
    zone: str = "OUTSIDE"
    zone_areas: dict = field(default_factory=dict)
    seasonal_test: str = "PASS"
    severity: float = 0.0
    confidence: float = 0.0
    traj_frac: float = 0.0
    wet_season_support: bool = False
    provisional_ok: bool = False
    alert_code: str | None = None
    alert_month: date | None = None
    history: list = field(default_factory=list)
    touched_months: list = field(default_factory=list)

    @property
    def area_m2(self) -> float:
        """Cumulative footprint: every pixel ever matched to this track (only grows)."""
        return float(self.footprint.size * SC.PIXEL_M2)

    @property
    def current_area_m2(self) -> float:
        """Latest extent: the pixels matched in the most recent month that saw the change."""
        cur = getattr(self, "current", None)
        return float((cur.size if cur is not None else self.footprint.size) * SC.PIXEL_M2)

    @property
    def inside_m2(self) -> float:
        return SC.inside_m2(self.zone_areas or {})

    @property
    def weighted_area_m2(self) -> float:
        return float(getattr(self, "_weighted_area", self.inside_m2))

    def support_dates(self, sensor: str | None = None) -> list[date]:
        return sorted({e.d for e in self.evidence if e.kind == "S" and (sensor is None or e.sensor == sensor)})

    def contra_dates(self) -> list[date]:
        return sorted({e.d for e in self.evidence if e.kind == "C"})

    @property
    def n_support(self) -> int:
        return len(self.support_dates("S2")) + len(self.support_dates("S1"))

    @property
    def n_contra(self) -> int:
        return len(self.contra_dates())


@dataclass
class AssetMonth:
    asset_idx: int
    month: date
    s2_usable_obs: int = 0
    s2_partial_obs: int = 0
    s1_obs: int = 0
    status: str = "NO_OBSERVATION"
    seasonal_dry_m2: float = 0.0
    seasonal_basin_dry: bool = False
    refilled: bool = False
    expected_wet_m2: float = 0.0
    n_candidates: int = 0


@dataclass
class MonthResult:
    month: date
    touched: list[int]                         # track ids touched this month
    asset_months: list[AssetMonth]
    stats: dict


def polygonize(geo: CellGeometry, pos: np.ndarray):
    """Packed positions → MultiPolygon (cell CRS), pixel-exact."""
    if pos.size == 0:
        return shapely.MultiPolygon()
    W = geo.cell.width
    flat = geo.flat_idx[pos]
    r, c = flat // W, flat % W
    r0, r1, c0, c1 = r.min(), r.max() + 1, c.min(), c.max() + 1
    m = np.zeros((r1 - r0, c1 - c0), np.uint8)
    m[r - r0, c - c0] = 1
    tf = geo.cell.transform @ Affine.translation(int(c0), int(r0))
    polys = [shapely.geometry.shape(g) for g, v in shapes(m, mask=m.astype(bool), transform=tf, connectivity=8) if v]
    u = shapely.union_all(polys)
    if u.geom_type == "Polygon":
        u = shapely.MultiPolygon([u])
    return u


def _inter(a: np.ndarray, b: np.ndarray) -> int:
    return int(np.intersect1d(a, b, assume_unique=True).size)


class Detector:
    """Stateless with respect to tracks (they are passed in/out) so replays can resume from snapshots."""

    def __init__(self, geo: CellGeometry, cache: CellCache, bl: Baseline, cfg: ChangeConfig, min_valid_fraction: float):
        self.geo, self.cache, self.bl, self.cfg = geo, cache, bl, cfg
        self.d = cfg["detect"]
        self.p = cfg["persistence"]
        self.sc = cfg["scoring"]
        self.ls = cfg["landstate"]
        self.min_valid_fraction = float(min_valid_fraction)
        self.state = cache.state(cfg.mode)
        self.conf = cache.conf(cfg.mode)
        self.flags = cache.arr("s2_flags")
        self.s2d = cache.s2_dates
        self.s1d = cache.s1_dates
        self.has_s1 = len(self.s1d) > 0 and cache.has("s1_code")
        if self.has_s1:
            self.s1code = cache.arr("s1_code")
            self.s1vh = cache.arr("s1_vh")
        self.rows2: dict[date, list[int]] = defaultdict(list)
        for t, d in enumerate(self.s2d):
            self.rows2[month_of(d)].append(t)
        self.rows1: dict[date, list[int]] = defaultdict(list)
        for t, d in enumerate(self.s1d):
            self.rows1[month_of(d)].append(t)
        self.wet_thr = float(cfg["baseline"]["wet_freq_min"])
        self.mmu = int(self.d["mmu_px"])
        self.wet_months = set(int(m) for m in self.d["wet_months"])
        self.enabled = set(self.d.get("types", CHANGE_TYPES))
        self._next_tid = 1
        self._refilled: dict[tuple[int, date], bool] = {}

    # ------------------------------------------------------------------ flags
    def month_flags(self, month: date):
        """Return per-observation type codes and helpers for month M."""
        bl, d = self.bl, self.d
        m = month.month - 1
        rows2 = self.rows2.get(month, [])
        N = self.geo.n
        st = np.asarray(self.state[rows2]) if rows2 else np.zeros((0, N), np.uint8)
        cf = np.asarray(self.conf[rows2]) if rows2 else np.zeros((0, N), np.uint8)
        fl = np.asarray(self.flags[rows2]) if rows2 else np.zeros((0, N), np.uint8)
        valid = st != C.IGNORE
        bright = ((fl & LS.F_BRIGHT) > 0) & valid
        wet_hist = bl.wet_hist(m, self.wet_thr)
        expect_wet = wet_hist & bl.max_extent
        fill = bright & (bl.bright_freq[m] < d["fill_ref_bright_freq_max"]) \
            & (bl.max_extent | np.isin(bl.modal_all, [C.W, C.WV, C.V])) & np.isin(st, [C.S, C.F, C.I])
        built = (st == C.I) & ~fill & (bl.built_freq < d["built_ref_freq_max"])
        agri = (st == C.V) & expect_wet
        wl = (st == C.S) & ~fill & expect_wet
        tc = np.zeros(st.shape, np.uint8)
        for code, f in ((T_WL, wl), (T_AGRI, agri), (T_BUILT, built), (T_FILL, fill)):
            if TYPE_NAME[code] in self.enabled:
                tc[f] = code
        wet_obs = (st == C.W) | (st == C.WV)
        # S1
        rows1 = self.rows1.get(month, []) if self.has_s1 else []
        if rows1:
            c1 = np.asarray(self.s1code[rows1])
            vh_raw = np.asarray(self.s1vh[rows1])
            vh = vh_raw.astype(np.float32) / 100.0
            vh[vh_raw == np.iinfo(np.int16).min] = np.nan
            s1valid = c1 != LS.S1_INVALID
            hint = LS.s1_wv_hint(c1, vh, wet_hist[None, :], self.ls)
            s1wet = (c1 == LS.S1_WATER) | hint
            s1dry = (c1 == LS.S1_DRY) & ~hint
        else:
            s1valid = s1wet = s1dry = np.zeros((0, N), bool)
        return dict(m=m, rows2=rows2, rows1=rows1, st=st, cf=cf, valid=valid, tc=tc, wet_obs=wet_obs,
                    wet_hist=wet_hist, expect_wet=expect_wet, s1valid=s1valid, s1wet=s1wet, s1dry=s1dry)

    # ------------------------------------------------------------------ month
    def run_month(self, month: date, tracks: list[Track]) -> MonthResult:
        geo, bl, d, p = self.geo, self.bl, self.d, self.p
        N = geo.n
        F = self.month_flags(month)
        tc, valid, st = F["tc"], F["valid"], F["st"]
        expect_wet = F["expect_wet"]
        stats: dict = {"s2_obs": len(F["rows2"]), "s1_obs": len(F["rows1"]), "components": 0,
                       "components_below_mmu": 0, "seasonal_basin_dry_assets": 0, "edge_suppressed_px": 0}
        # ---- per-pixel monthly counts
        sup = np.zeros((5, N), np.int16)
        for k in (T_FILL, T_BUILT, T_AGRI, T_WL):
            sup[k] = (tc == k).sum(axis=0)
        nval = valid.sum(axis=0).astype(np.int16)
        s1_rel_valid = (F["s1valid"] & expect_wet[None, :]).sum(axis=0).astype(np.int16)
        s1_dry_sup = (F["s1dry"] & expect_wet[None, :]).sum(axis=0).astype(np.int16)
        if "WATER_LOSS" in self.enabled:
            sup[T_WL] += s1_dry_sup
        sup_any = sup.sum(axis=0)
        maj = float(d["month_majority"])
        sup_s2 = sup_any - (s1_dry_sup if "WATER_LOSS" in self.enabled else 0)
        # S2 decides where it saw the pixel this month; S1 (water/not-water only) decides WATER_LOSS where S2 is blind.
        # S1 evidence against an S2-flagged change is applied per track (contradicting observations), not here.
        flagged = np.where(nval > 0, (sup_s2 >= 1) & (sup_s2 >= maj * nval),
                           (s1_dry_sup >= 1) & (s1_dry_sup >= maj * s1_rel_valid))
        score = sup.astype(np.int32) * 10
        for k, o in TIE_ORDER.items():
            score[k] += o
        score[0] = -1
        ptype = np.where(flagged, score.argmax(axis=0), 0).astype(np.uint8)
        # ---- pixel wetness this month (S2 + S1) for drought guard / refill / seasonal log
        nwet = F["wet_obs"].sum(axis=0) + (F["s1wet"] & F["s1valid"]).sum(axis=0)
        nobs = nval + F["s1valid"].sum(axis=0)
        observed = nobs > 0
        wet_now = observed & (nwet >= 0.5 * nobs)
        # ---- per-asset month status, drought guard, refill
        asset_months: list[AssetMonth] = []
        rows2 = F["rows2"]
        for a in geo.assets:
            am = AssetMonth(a.index, month)
            g = a.gov_pos
            if g.size:
                if rows2:
                    vs = valid[:, g].mean(axis=1)
                    am.s2_usable_obs = int((vs >= self.min_valid_fraction).sum())
                    am.s2_partial_obs = int(((vs >= 0.25) & (vs < self.min_valid_fraction)).sum())
                if F["rows1"]:
                    am.s1_obs = int((F["s1valid"][:, g].mean(axis=1) >= 0.5).sum())
            am.status = ("OBSERVED" if am.s2_usable_obs else "PARTIAL" if am.s2_partial_obs
                         else "S1_ONLY" if am.s1_obs else "NO_OBSERVATION")
            ow = a.owned_pos
            E = ow[expect_wet[ow] & observed[ow]]
            am.expected_wet_m2 = float(E.size * SC.PIXEL_M2)
            if E.size >= 20:
                dry_share = 1.0 - float(wet_now[E].mean())
                am.refilled = (1.0 - dry_share) >= float(d["refill_wet_share"])
                self._refilled[(a.index, month)] = am.refilled
                if dry_share >= float(d["drought_dry_share"]):
                    am.seasonal_basin_dry = True
                    stats["seasonal_basin_dry_assets"] += 1
                    kill = E[np.isin(ptype[E], [T_WL, T_AGRI])]
                    ptype[kill] = 0
                    flagged[kill] = False
            # FR-C5 log: expected-dry-this-month max-extent pixels observed dry = seasonal drawdown (no alert)
            sd = ow[bl.max_extent[ow] & ~F["wet_hist"][ow] & observed[ow] & ~wet_now[ow]]
            am.seasonal_dry_m2 = float(sd.size * SC.PIXEL_M2)
            asset_months.append(am)
        # ---- shoreline edge suppression
        open_fp = np.zeros(N, bool)
        for t in tracks:
            if t.state in ("PERSISTENT", "ALERTED"):
                open_fp[t.footprint] = True
        weak_edge = bl.edge & flagged & (sup_any < int(d["edge_min_support"])) & ~open_fp
        stats["edge_suppressed_px"] = int(weak_edge.sum())
        flagged &= ~weak_edge
        ptype[~flagged] = 0
        # ---- components
        comps = self._components(ptype, stats)
        # ---- tracking
        touched = self._update_tracks(month, F, comps, tracks)
        for am in asset_months:
            am.n_candidates = sum(1 for t in tracks if t.asset_idx == am.asset_idx and t.state in OPEN_STATES)
        stats["tracks_touched"] = len(touched)
        stats["flagged_px"] = int(flagged.sum())
        return MonthResult(month, touched, asset_months, stats)

    def _components(self, ptype: np.ndarray, stats: dict) -> list[tuple[int, np.ndarray, dict]]:
        geo = self.geo
        mask2 = geo.to_2d((ptype > 0).astype(np.uint8)).astype(bool)
        if not mask2.any():
            return []
        r = int(self.d["close_px"])
        st = ndimage.generate_binary_structure(2, 2 if int(self.d["connectivity"]) == 8 else 1)
        lab_src = ndimage.binary_closing(mask2, st, iterations=r) | mask2 if r > 0 else mask2
        lab2, _ = ndimage.label(lab_src, structure=st)
        lab = geo.from_2d(lab2)
        sel = np.flatnonzero(ptype > 0)
        key = lab[sel].astype(np.int64) * (len(geo.assets) + 1) + geo.owner[sel]
        uk, inv = np.unique(key, return_inverse=True)
        order = np.argsort(inv, kind="stable")
        bounds = np.searchsorted(inv[order], np.arange(uk.size + 1))
        out = []
        for i in range(uk.size):
            pos = np.sort(sel[order[bounds[i]:bounds[i + 1]]]).astype(np.int32)
            if pos.size < self.mmu:
                stats["components_below_mmu"] += 1
                continue
            types = np.bincount(ptype[pos], minlength=5)
            out.append((int(geo.owner[pos[0]]), pos, {TYPE_NAME[k]: int(types[k]) for k in TYPE_NAME if types[k]}))
        stats["components"] = len(out)
        return out

    # ------------------------------------------------------------------ evidence
    def _date_evidence(self, F: dict, pos: np.ndarray, water_origin: bool, month: date) -> list[Evidence]:
        d = self.d
        out = []
        m = F["m"]
        # "wet-season" evidence: a configured wet-season month in which these pixels are normally wet
        wet_month = bool(month.month in self.wet_months and pos.size and F["expect_wet"][pos].mean() >= 0.5)
        for i, t in enumerate(F["rows2"]):
            v = F["valid"][i, pos]
            vs = float(v.mean())
            if vs < d["obs_valid_share_min"]:
                continue
            fl = F["tc"][i, pos][v] > 0
            fs = float(fl.mean())
            kind = "S" if fs >= d["support_share_min"] else "C" if fs <= d["contradict_share_max"] else "A"
            conf = float(F["cf"][i, pos][v][fl].mean() / 255.0) if fl.any() else 0.0
            out.append(Evidence(self.s2d[t], "S2", kind, round(vs, 3), round(fs, 3), round(conf, 3), wet_month))
        if water_origin and F["rows1"]:
            for i, t in enumerate(F["rows1"]):
                v = F["s1valid"][i, pos]
                vs = float(v.mean())
                if vs < d["obs_valid_share_min"]:
                    continue
                ws = float(F["s1wet"][i, pos][v].mean())
                if ws >= 0.5:
                    kind = "C"
                elif ws <= d["contradict_share_max"] and wet_month:
                    kind = "S"
                else:
                    kind = "A"
                out.append(Evidence(self.s1d[t], "S1", kind, round(vs, 3), round(1 - ws, 3), 0.0, wet_month))
        return out

    # ------------------------------------------------------------------ tracking
    def _update_tracks(self, month: date, F: dict, comps, tracks: list[Track]) -> list[int]:
        p = self.p
        month_end = next_month(month) - timedelta(days=1)
        by_asset: dict[int, list[Track]] = defaultdict(list)
        for t in tracks:
            if t.state in OPEN_STATES or (t.state == "TRANSIENT" and t.closed_on is not None
                                          and (month - t.closed_on).days <= int(p["reactivate_days"])):
                by_asset[t.asset_idx].append(t)
        matched: dict[int, list] = defaultdict(list)       # tid → comps
        new_comps = []
        for a_idx, pos, types in comps:
            best, best_score = None, 0.0
            for t in by_asset.get(a_idx, []):
                inter = _inter(pos, t.footprint)
                if inter == 0:
                    continue
                union = pos.size + t.footprint.size - inter
                iou = inter / union
                cont = inter / min(pos.size, t.footprint.size)
                ok = iou > float(p["match_iou"]) or cont >= float(p["match_containment"])
                sc = iou + cont
                if ok and sc > best_score:
                    best, best_score = t, sc
            if best is not None:
                matched[best.tid].append((pos, types))
            else:
                new_comps.append((a_idx, pos, types))
        touched = []
        byid = {t.tid: t for t in tracks}
        for tid, lst in matched.items():
            t = byid[tid]
            cur = np.unique(np.concatenate([c[0] for c in lst])).astype(np.int32)
            t.current = cur
            t.footprint = np.union1d(t.footprint, cur).astype(np.int32)
            for _, types in lst:
                for k, v in types.items():
                    t.type_px[k] += v
            if t.state == "TRANSIENT":
                t.state, t.closed_on, t.consec_contra = ("PERSISTENT" if t.alert_code is None else "ALERTED"), None, 0
                if t.n_support < int(p["k_obs"]):
                    t.state = "NEW"
            self._apply_evidence(t, F, month)
            touched.append(tid)
        for a_idx, pos, types in new_comps:
            ev = self._date_evidence(F, pos, self._water_origin(pos, F["m"]), month)
            sup = [e.d for e in ev if e.kind == "S"]
            first = min(sup) if sup else (min(e.d for e in ev) if ev else month)
            code = self.geo.assets[a_idx].info.asset_code
            t = Track(self._next_tid, f"{code}-{first:%Y%m%d}-{self._next_tid:05d}", a_idx, pos, pos, first, first)
            self._next_tid += 1
            for k, v in types.items():
                t.type_px[k] += v
            t.water_origin = self._water_origin(pos, F["m"])
            tracks.append(t)
            self._apply_evidence(t, F, month, ev=ev)
            touched.append(t.tid)
        # open tracks not matched: evaluate their current pixels on this month's observations
        for t in tracks:
            if t.tid in touched or t.state not in OPEN_STATES:
                continue
            if F["rows2"] or F["rows1"]:
                self._apply_evidence(t, F, month)
                if any(e.d >= month for e in t.evidence):
                    touched.append(t.tid)
            if t.state == "NEW" and (month_end - t.last_seen).days > int(p["new_expiry_days"]):
                t.state, t.closed_on = "TRANSIENT", month
                touched.append(t.tid)
        for tid in set(touched):
            self._rescore(byid.get(tid) or next(x for x in tracks if x.tid == tid), F, month)
        return sorted(set(touched))

    def _water_origin(self, pos: np.ndarray, m: int) -> bool:
        bl = self.bl
        ref = bl.modal_m[m, pos]
        ref = np.where(ref == 0, bl.modal_all[pos], ref)
        return bool(np.isin(ref, [C.W, C.WV]).mean() >= 0.5 or bl.max_extent[pos].mean() >= 0.5)

    def _apply_evidence(self, t: Track, F: dict, month: date, ev: list[Evidence] | None = None):
        p = self.p
        ev = ev if ev is not None else self._date_evidence(F, t.current, t.water_origin, month)
        have = {(e.d, e.sensor) for e in t.evidence}
        for e in sorted(ev, key=lambda e: e.d):
            if (e.d, e.sensor) in have:
                continue
            t.evidence.append(e)
            if e.kind == "S":
                t.consec_contra = 0
                t.last_seen = max(t.last_seen, e.d)
                t.first_seen = min(t.first_seen, e.d)
                if e.wet_month:
                    t.wet_season_support = True
            elif e.kind == "C":
                t.consec_contra += 1
        sup = t.support_dates()
        n_sup = len(sup)
        if t.state == "NEW":
            if t.consec_contra >= int(p["revert_k_new"]):
                t.state, t.closed_on = "TRANSIENT", month
            elif n_sup >= int(p["k_obs"]) and (sup[-1] - sup[0]).days >= int(p["d_days"]):
                t.state = "PERSISTENT"
        elif t.state in ("PERSISTENT", "ALERTED"):
            if t.consec_contra >= int(p["revert_k_persistent"]):
                t.state, t.closed_on = "TRANSIENT", month
        # confirmed-persistent: survived a wet season
        if not t.confirmed and t.state in ("PERSISTENT", "ALERTED"):
            refilled = self._refilled.get((t.asset_idx, month), False)
            if t.water_origin and any(e.kind == "S" and e.wet_month and month_of(e.d) == month for e in ev) \
                    and refilled:
                t.confirmed = True
            else:
                wm = sorted(self.wet_months)
                for y in {s.year for s in sup}:
                    before = any(s < date(y, wm[0], 1) for s in sup if s.year == y)
                    after = any(s >= date(y + (wm[-1] == 12), wm[-1] % 12 + 1, 1) for s in sup)
                    if before and after:
                        t.confirmed = True
                        break

    def _rescore(self, t: Track, F: dict, month: date):
        geo, bl, sc = self.geo, self.bl, self.sc
        m = F["m"]
        a = geo.assets[t.asset_idx]
        t.zone_areas = SC.zone_areas(geo.zone[t.footprint])
        t.zone = SC.zone_label(t.zone_areas, float(sc["min_zone_area_m2"]))
        # change type: most supported; a material type (FILL/BUILT) wins if it holds >= 30 % of pixel-months
        tp = dict(t.type_px)
        tot = sum(tp.values()) or 1
        mat = [(k, tp.get(k, 0)) for k in ("FILL", "BUILT") if tp.get(k, 0) >= 0.3 * tot]
        t.change_type = max(mat, key=lambda kv: kv[1])[0] if mat else max(tp.items(), key=lambda kv: kv[1])[0]
        t.to_class = TO_CLASS[t.change_type]
        ref = bl.modal_m[m, t.footprint]
        ref = np.where(ref == 0, bl.modal_all[t.footprint], ref)
        ref = ref[ref > 0]
        t.from_class = code_of(np.bincount(ref, minlength=7).argmax()) if ref.size else None
        if t.from_class == t.to_class:
            t.from_class = code_of(np.bincount(bl.modal_all[t.footprint], minlength=7)[1:].argmax() + 1)
        sup_ev = [e for e in t.evidence if e.kind == "S"]
        s2_sup = [e for e in sup_ev if e.sensor == "S2"]
        signal = float(np.mean([e.conf for e in s2_sup])) if s2_sup else 0.6
        quality = float(np.mean([e.valid_share for e in sup_ev])) if sup_ev else 0.0
        mend = next_month(month).toordinal() - 1
        bc = bl.brk_confirm_ord[t.footprint]
        t.traj_frac = float(((bc > 0) & (bc <= mend)).mean()) if t.footprint.size else 0.0
        boost = float(self.cfg["trajectory"]["confidence_boost"]) if self.cfg["trajectory"]["enabled"] else 0.0
        t.confidence = SC.confidence(signal, t.n_support, t.n_contra, quality, t.traj_frac, boost)
        t.severity = SC.severity(t.zone, t.change_type, t.area_m2, a.info.priority, t.state, t.confirmed, sc,
                                 self.mmu * SC.PIXEL_M2, zone_areas=t.zone_areas)
        t._weighted_area = SC.weighted_area(t.zone_areas, sc)
        if t.change_type in ("WATER_LOSS", "AGRI_INGRESS"):
            t.seasonal_test = "PASS"
            hok = bl.hist_ok[m, t.footprint].mean() if t.footprint.size else 0
            if hok < 0.5 and not t.support_dates():
                t.seasonal_test = "INSUFFICIENT_HISTORY"
        else:
            t.seasonal_test = "PASS"
        t.provisional_ok = (t.state == "NEW" and t.n_support == 1 and t.zone == "INSIDE_GOVERNING"
                            and t.change_type in ("BUILT", "FILL")
                            and t.severity >= float(sc["provisional_min_severity"]))
        t.history.append({"month": month.isoformat(), "state": t.state, "area_m2": t.area_m2,
                          "inside_m2": t.inside_m2, "current_area_m2": t.current_area_m2,
                          "n_sup": t.n_support, "n_con": t.n_contra, "type": t.change_type,
                          "sev": t.severity, "conf": t.confidence})
        if month not in t.touched_months:
            t.touched_months.append(month)

    # ------------------------------------------------------------------ replay
    def run(self, months: list[date], tracks: list[Track] | None = None, on_month=None) -> list[Track]:
        tracks = tracks if tracks is not None else []
        if tracks:
            self._next_tid = max(t.tid for t in tracks) + 1
        for month in months:
            res = self.run_month(month, tracks)
            if on_month:
                on_month(res, tracks)
        return tracks
