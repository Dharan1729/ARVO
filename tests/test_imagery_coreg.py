"""Co-registration QA: phase correlation recovers known sub-pixel shifts."""
import numpy as np
import pytest

from llw.imagery.coreg import FLAG_PX, measure_shift, phase_correlation, _precondition


def _field(n=700, seed=0):
    rng = np.random.default_rng(seed)
    f = np.fft.fft2(rng.normal(size=(n, n)))
    ky, kx = np.meshgrid(np.fft.fftfreq(n), np.fft.fftfreq(n), indexing="ij")
    f *= np.exp(-(kx ** 2 + ky ** 2) / (2 * 0.08 ** 2))       # smooth, landscape-like texture
    return f


def _shifted_crop(dx, dy, n=700, crop=400, seed=0):
    """Reference and moving crops of one large field; moving content displaced by (+dx, +dy)."""
    f = _field(n, seed)
    ky, kx = np.meshgrid(np.fft.fftfreq(n), np.fft.fftfreq(n), indexing="ij")
    ref = np.real(np.fft.ifft2(f))
    mov = np.real(np.fft.ifft2(f * np.exp(-2j * np.pi * (kx * dx + ky * dy))))
    o = (n - crop) // 2
    rng = np.random.default_rng(seed + 1)
    sd = ref.std()
    ref = ref + rng.normal(0, 0.1 * sd, ref.shape)     # independent sensor noise, SNR 10
    mov = mov + rng.normal(0, 0.1 * sd, mov.shape)
    return ref[o:o + crop, o:o + crop] * 1000 + 3000, mov[o:o + crop, o:o + crop] * 1000 + 3000


@pytest.mark.parametrize("dx,dy", [(0.0, 0.0), (0.3, -0.7), (-1.25, 0.4), (2.6, 1.1)])
def test_recovers_subpixel_shift(dx, dy):
    ref, mov = _shifted_crop(dx, dy)
    v = np.ones(ref.shape, bool)
    mdx, mdy, peak = phase_correlation(_precondition(ref, v), _precondition(mov, v))
    assert abs(mdx - dx) < 0.05 and abs(mdy - dy) < 0.05, (mdx, mdy)
    assert peak > 0.1


def test_measure_shift_with_cloud_mask_and_flag():
    ref, mov = _shifted_crop(0.8, -0.2, n=1000, crop=700, seed=3)
    rv = np.ones(ref.shape, bool)
    mv = np.ones(ref.shape, bool)
    mv[50:180, 60:200] = False                 # a "cloud" in the moving image
    mov[~mv] = 9000                            # bright cloud values must be ignored
    r = measure_shift(ref, rv, mov, mv, "2021-02-01", "2021-01-15")
    assert r.status == "ok" and r.n_tiles >= 3
    assert abs(r.dx_px - 0.8) < 0.05 and abs(r.dy_px + 0.2) < 0.05, r
    assert r.flag == (r.shift_px > FLAG_PX) and r.flag


def test_measure_shift_insufficient_and_reference():
    ref, mov = _shifted_crop(0.1, 0.1)
    rv = np.ones(ref.shape, bool)
    mv = np.zeros(ref.shape, bool)
    mv[:10] = True
    assert measure_shift(ref, rv, mov, mv, "d", "r").status == "insufficient"
    r = measure_shift(ref, rv, ref, rv, "r", "r")
    assert r.status == "reference" and r.shift_px == 0
