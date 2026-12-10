"""Co-registration QA for Sentinel-2 ARD (measure + flag only; nothing is resampled).

Method
------
For every S2 ARD date of a cell, the NIR band (B08, 10 m) is compared with the same band of a
fixed *reference date* for that cell (a clear dry-season date, chosen once and persisted in
`data/ard/{cell}/s2/_coreg_ref.json`). Phase correlation (normalised cross-power spectrum, numpy FFT)
gives the integer peak; the sub-pixel peak is refined with the matrix-multiply upsampled DFT of
Guizar-Sicairos et al. (2008, Opt. Lett. 33:156) in a 1.5 px neighbourhood (default 1/100 px).

Masks: filling clouds/nodata creates mask edges that are identical in both images and bias the peak
towards zero shift. We therefore estimate on *tiles*: the cell is cut into 256x256 px tiles (stride
128); tiles with >= 98 % jointly valid pixels are standardised (the few invalid pixels set to the mean),
apodised with a 2-D Hann window, phase-correlated, and kept if their peak >= MIN_PEAK. The cell shift
is the median over tiles; `spread_px` (median absolute deviation of tile shift vectors) and `n_tiles`
are QA. Fewer than `MIN_TILES` usable tiles -> status `insufficient` (no shift reported).

Sign convention: (dx, dy) is the displacement of the date's image content relative to the
reference, in pixels of the cell grid; +dx = content shifted east (+columns), +dy = content shifted
south (+rows). i.e. image(r, c) ~= reference(r - dy, c - dx). |shift| > 0.5 px => flag.

Outputs: GeoTIFF tags `coreg_ref_date, coreg_dx_px, coreg_dy_px, coreg_peak, coreg_status, coreg_flag`
on each ARD, and `data/ard/{cell}/s2/_coreg.csv` (one row per date).
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("llw.imagery.coreg")

FLAG_PX = 0.5
MIN_JOINT_VALID = 0.10
TILE = 256
STRIDE = 128
TILE_MIN_VALID = 0.98
MIN_TILES = 3
MIN_PEAK = 0.03
UPSAMPLE = 100
SPECTRAL_SIGMA = 0.15     # cycles/pixel; weight on the whitened cross-power spectrum
CSV_NAME = "_coreg.csv"
REF_NAME = "_coreg_ref.json"


@dataclass
class CoregResult:
    date: str
    ref_date: str
    dx_px: float
    dy_px: float
    shift_px: float
    peak: float              # median normalised phase-correlation peak height (0..1) over tiles
    joint_valid: float       # fraction of cell pixels valid in both images
    status: str              # 'ok' | 'insufficient' | 'reference'
    flag: bool               # shift > FLAG_PX
    n_tiles: int = 0         # tiles used
    spread_px: float = float("nan")   # median absolute deviation of tile shift vectors (px)

    def tags(self) -> dict[str, str]:
        return {"coreg_ref_date": self.ref_date, "coreg_dx_px": f"{self.dx_px:.3f}", "coreg_dy_px": f"{self.dy_px:.3f}",
                "coreg_peak": f"{self.peak:.4f}", "coreg_status": self.status, "coreg_flag": str(self.flag).lower(),
                "coreg_n_tiles": str(self.n_tiles), "coreg_spread_px": f"{self.spread_px:.3f}",
                "coreg_method": f"median of {TILE}px-tile phase correlations of B08 vs reference; "
                                f"upsampled DFT 1/{UPSAMPLE} px; Hann window; spectral sigma {SPECTRAL_SIGMA}"}


def _upsampled_dft(data: np.ndarray, region: int, factor: int, offsets: np.ndarray) -> np.ndarray:
    """Upsampled inverse DFT of `data` on a `region`x`region` grid around `offsets` (Guizar-Sicairos)."""
    out = data
    for n, off in zip(data.shape[::-1], offsets[::-1]):
        kern = (np.arange(region) - off)[:, None] * np.fft.fftfreq(n, factor)
        kern = np.exp(-2j * np.pi * kern)
        out = np.tensordot(kern, out, axes=(1, -1))
    return out


def phase_correlation(ref: np.ndarray, mov: np.ndarray, upsample: int = UPSAMPLE) -> tuple[float, float, float]:
    """Sub-pixel displacement (dx, dy) of `mov` relative to `ref` and the normalised peak height.

    Inputs must be equally shaped, finite, preconditioned float arrays (see `_precondition`).
    """
    F = np.fft.fft2(ref)
    G = np.fft.fft2(mov)
    R = G * F.conj()
    R /= np.maximum(np.abs(R), 1e-12)
    # Gaussian spectral weighting: whitened high frequencies carry mostly noise/aliasing phase; the
    # weight turns the delta peak into a narrow symmetric blob (unbiased sub-pixel location).
    ky = np.fft.fftfreq(R.shape[0])[:, None]
    kx = np.fft.fftfreq(R.shape[1])[None, :]
    W = np.exp(-(kx ** 2 + ky ** 2) / (2 * SPECTRAL_SIGMA ** 2))
    R *= W
    wsum = float(W.sum())
    cc = np.fft.ifft2(R) * (R.size / wsum)
    peak_idx = np.unravel_index(np.argmax(np.abs(cc)), cc.shape)
    shape = np.array(cc.shape, dtype=float)
    shifts = np.array(peak_idx, dtype=float)
    mid = np.fix(shape / 2)
    shifts[shifts > mid] -= shape[shifts > mid]
    peak = float(np.abs(cc[peak_idx]))
    if upsample > 1:
        shifts = np.round(shifts * upsample) / upsample
        region = int(np.ceil(upsample * 1.5))
        dftshift = np.fix(region / 2.0)
        offsets = dftshift - shifts * upsample
        up = _upsampled_dft(R.conj(), region, upsample, offsets).conj()
        mi = np.unravel_index(np.argmax(np.abs(up)), up.shape)
        shifts = shifts + (np.array(mi, dtype=float) - dftshift) / upsample
        peak = float(np.abs(up[mi]) / wsum)
    dy, dx = shifts
    return float(dx), float(dy), peak


def _precondition(img: np.ndarray, valid: np.ndarray) -> np.ndarray:
    a = img.astype(np.float64)
    v = a[valid]
    mu, sd = float(v.mean()), float(v.std()) or 1.0
    a = (a - mu) / sd
    a[~valid] = 0.0
    wy = np.hanning(a.shape[0])[:, None]
    wx = np.hanning(a.shape[1])[None, :]
    return a * wy * wx


def measure_shift(ref_img: np.ndarray, ref_valid: np.ndarray, img: np.ndarray, valid: np.ndarray,
                  date: str, ref_date: str, min_joint: float = MIN_JOINT_VALID) -> CoregResult:
    """Measure the shift of `img` vs `ref_img` (median over fully-valid tiles)."""
    if date == ref_date:
        return CoregResult(date, ref_date, 0.0, 0.0, 0.0, 1.0, float(ref_valid.mean()), "reference", False, 0, 0.0)
    joint = ref_valid & valid
    jf = float(joint.mean())
    nan = float("nan")
    if jf < min_joint:
        return CoregResult(date, ref_date, nan, nan, nan, nan, jf, "insufficient", False, 0)
    H, W = joint.shape
    t = min(TILE, H, W)
    rows = list(range(0, H - t + 1, STRIDE)) or [0]
    cols = list(range(0, W - t + 1, STRIDE)) or [0]
    est = []
    for r0 in rows:
        for c0 in cols:
            m = joint[r0:r0 + t, c0:c0 + t]
            if m.mean() < TILE_MIN_VALID:
                continue
            a = ref_img[r0:r0 + t, c0:c0 + t]
            b = img[r0:r0 + t, c0:c0 + t]
            if float(a[m].std()) == 0 or float(b[m].std()) == 0:
                continue
            dx, dy, pk = phase_correlation(_precondition(a, m), _precondition(b, m))
            if pk >= MIN_PEAK:
                est.append((dx, dy, pk))
    if len(est) < MIN_TILES:
        return CoregResult(date, ref_date, nan, nan, nan, nan, jf, "insufficient", False, len(est))
    e = np.array(est)
    dx, dy = float(np.median(e[:, 0])), float(np.median(e[:, 1]))
    spread = float(np.median(np.hypot(e[:, 0] - dx, e[:, 1] - dy)))
    mag = float(np.hypot(dx, dy))
    return CoregResult(date, ref_date, dx, dy, mag, float(np.median(e[:, 2])), jf, "ok", mag > FLAG_PX,
                       len(est), spread)


# ------------------------------------------------------------------------------------- reference

class Reference:
    """Per-cell reference image (B08 + valid mask), loaded lazily and shared across threads."""

    def __init__(self, date: str, path: Path):
        self.date = date
        self.path = path
        self._lock = threading.Lock()
        self._data: tuple[np.ndarray, np.ndarray] | None = None

    def arrays(self) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            if self._data is None:
                self._data = read_b08_valid(self.path)
            return self._data


def read_b08_valid(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """B08 and the contract valid mask (SCL not in bad set and all reflectance > 0) from an ARD file."""
    import rasterio

    from llw.imagery.s2_ard import BANDS, valid_mask
    with rasterio.open(path) as src:
        arr = src.read()
    b08 = arr[BANDS.index("B08")]
    return b08, valid_mask(arr[-1], arr[:-1])


def load_reference(sdir: Path) -> Reference | None:
    p = sdir / REF_NAME
    if not p.exists():
        return None
    d = json.loads(p.read_text())
    tif = sdir / f"{d['date']}.tif"
    return Reference(d["date"], tif) if tif.exists() else None


def save_reference(sdir: Path, date: str, valid_fraction: float, reason: str) -> Reference:
    (sdir / REF_NAME).write_text(json.dumps({"date": date, "valid_fraction": valid_fraction, "reason": reason}, indent=1))
    return Reference(date, sdir / f"{date}.tif")


# ------------------------------------------------------------------------------------- csv log

def update_csv(sdir: Path, results: list[CoregResult]) -> None:
    """Merge results into `_coreg.csv` (keyed by date; newest measurement wins)."""
    import pandas as pd
    if not results:
        return
    p = sdir / CSV_NAME
    new = pd.DataFrame([asdict(r) for r in results])
    if p.exists():
        old = pd.read_csv(p, dtype={"date": str, "ref_date": str})
        new = pd.concat([old[~old.date.isin(new.date)], new], ignore_index=True)
    new.sort_values("date").to_csv(p, index=False, float_format="%.4f")
