"""Named config overlays. `V0_FAST_PERSISTENCE` reproduces the pre-calibration (2026-11-07) persistence rules;
the synthetic mechanics tests use it so they test the state machine, not the current tuned defaults."""
V0_FAST_PERSISTENCE = {
    "persistence": {"k_obs": 2, "d_days": 10, "require_confirmed": ["WATER_LOSS"]},
    "detect": {"built_ref_freq_max": 0.20, "month_majority": 0.50},
    "landstate": {"ml_min_prob": 0.40},
}
