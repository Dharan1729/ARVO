# llw.ml — land-state segmentation, weak labels, change-detection zoo

Per-date land-state segmentation of Sentinel-2 ARD into the taxonomy in `config/classes.yaml`
(W, WV, V, S, I trained in v1; F has no label source yet). Products feed the change engine.

```
llw/ml/
  classes.py        taxonomy loader (single source of truth for ids; other components import from here)
  ard.py            S2 ARD reader, valid mask (SCL), spectral indices NDWI/MNDWI/NDVI/NDBI/BSI
  labels.py         ESA WorldCover 2021 -> land-state ids on the cell grid + spectral cleaning rules
  cfg.py            YAML config loader (defaults + experiment + base inheritance + --set overrides)
  dataset.py        chip index, spatially blocked split, z-score norm stats, class-balanced sampler, augmentation
  losses.py         CE / focal / Dice / Tversky on class-id targets, id 0 ignored
  metrics.py        confusion-matrix metrics (IoU, P, R, F1, mIoU)
  baseline.py       non-learned index-threshold baseline (literature + train-tuned thresholds)
  train.py          generic training loop (any factory model), evaluation, model card, DB registration
  infer.py          sliding-window inference, products, cell_product rows, ONNX export + parity, ORT backend
  synthetic.py      synthetic ARD/labels for tests
  models/
    factory.py      build_model(cfg) — families: smp | hf_segformer | foundation
    adapt.py        multispectral first-layer adaptation of RGB-pretrained weights
    hf_segformer.py HuggingFace SegFormer wrapper
    foundation.py   Prithvi/Clay/DOFA adapter skeleton (extension point)
    change/         bitemporal CD zoo: FC-Siam-diff/conc, TinyCD-style, BIT-style, ChangeStar pairs
config/ml/
  _defaults.yaml    every tweakable knob with comments
  unetpp_effb2_s2.yaml (DEFAULT), unetpp_r34_s2, deeplabv3p_r34_s2, segformer_b0_s2 (HF),
  smp_segformer_b2_s2, upernet_convnext_t_s2, fpn_effb0_s2, manet_r34_s2, prithvi_eo2_s2 (extension point)
  labels.yaml       weak-label mapping and cleaning thresholds
```

## Commands

```bash
export PYTORCH_ENABLE_MPS_FALLBACK=1
.venv/bin/python -m llw.ml.labels                                  # WorldCover + cleaning (+ per-date labels when ARD exists)
.venv/bin/python -m llw.ml.train --config unetpp_effb2_s2          # train default UNet++
.venv/bin/python -m llw.ml.train --config unetpp_effb2_s2 --set model.encoder=resnet34 --set train.epochs=10
.venv/bin/python -m llw.ml.train --config segformer_b0_s2          # swap model by config only
.venv/bin/python -m llw.ml.infer --model data/models/unetpp_effb2_s2/<version> --cells all --start 2019-01-01 --end 2026-12-31
.venv/bin/python -m llw.ml.infer --model data/models/... --export-onnx       # (re)export + parity check
.venv/bin/python -m llw.ml.infer --model data/models/... --backend onnx      # CPU serving path
.venv/bin/python -m pytest -q tests/test_ml_*.py
nohup llw/ml/pipeline.sh > data/models/_logs/pipeline.log 2>&1 &   # detached: wait for ARD -> labels -> train -> swap -> infer
```

## How to add a new architecture / weights (step by step)

1. **Any smp architecture or encoder** (no code): copy `config/ml/unetpp_effb2_s2.yaml`, change
   `model.arch` (Unet, UnetPlusPlus, DeepLabV3, DeepLabV3Plus, FPN, MAnet, Linknet, PAN, PSPNet, UPerNet,
   Segformer, DPT) and `model.encoder` (`resnet34`, `efficientnet-b0..b7`, `mit_b0..b5`, `tu-<any timm model>`
   e.g. `tu-convnext_tiny`), `model.encoder_weights` (`imagenet`, other smp tag, or `null`).
   Run `pytest tests/test_ml_models.py` — every YAML in `config/ml/` is built and forward-checked automatically.
2. **Multispectral input**: nothing to do. `model.first_conv_init: rgb_aware` copies the pretrained R/G/B filters
   onto B04/B03/B02, puts the mean RGB filter on all other bands/indices, and scales by 3/N.
   `smp` uses smp's own scheme (cycle RGB filters, scale 3/N); `random` re-initialises.
3. **HuggingFace SegFormer**: `model.family: hf_segformer`, `model.hf_name: nvidia/mit-b0..b5`.
4. **A new family** (e.g. a custom transformer, a timm-only model, Mask2Former): write a builder
   `def _build_x(cfg) -> nn.Module` whose module maps `[B, C_in, H, W] -> [B, K, H, W]` logits
   (C_in = `len(data.bands)+len(data.indices)`, K = `len(data.classes)`), register it in
   `FAMILIES` in `models/factory.py`, add a YAML. Training, evaluation, inference, ONNX all work unchanged.
5. **Foundation models** (Prithvi-EO-2.0 / Clay / DOFA): see the docstring in `models/foundation.py`
   (install `terratorch`, implement `_build_prithvi`, use Prithvi's HLS band set & normalisation).
6. **Inputs**: change `data.bands` (any subset of B02..B12) and `data.indices` (subset of NDWI, MNDWI, NDVI,
   NDBI, BSI; `[]` to disable). Norm stats are recomputed per run and saved with the model.

## Config reference (see `config/ml/_defaults.yaml` for every key)

| block | keys |
|---|---|
| model | family, arch, encoder, encoder_weights, first_conv_init, kwargs, hf_name, foundation |
| data | bands, indices, classes, split{train,val,test}, chip_size, train_stride, eval_stride, min_valid_frac, min_labeled_frac, norm, sampling{balance,power,max_weight}, augment{hflip,vflip,rot90,gain,offset,noise,p_radiometric} |
| loss | terms[{name: ce/focal/dice/tversky, weight}], class_weights (auto/null/dict), class_weight_power, focal_gamma, tversky, label_smoothing |
| optim / sched | name (adamw/adam/sgd), lr, weight_decay, encoder_lr_mult / cosine/step/none, warmup_epochs, min_lr_ratio |
| train | epochs, batch_size, steps_per_epoch, amp, grad_clip, early_stop_patience, max_minutes, device |
| infer | window, overlap, batch_size, tta |

Override anything from the CLI: `--set a.b=value` (YAML-parsed, e.g. `--set data.indices=[MNDWI]`).

## Measured results (2021 S2, weak labels) — real runs, `data/models/*/v1/metrics.json`

Split (spatially blocked by cell): **train C02, C03, C05** (2 peri-urban + 1 rural), **val C04** (rural, model selection), **test C01** (urban, held out). Rationale: the urban cell is the hardest and most relevant stratum (HYDRAA) and has no twin, so it is the honest out-of-distribution test; rural C04 has a rural twin (C05) in train, so validation is in-stratum. Evaluation is full-raster sliding-window over every labelled 2021 date with date valid fraction >= 0.3 (test 45 dates, val 44 dates), cloud/shadow and ignore pixels excluded. Baselines are evaluated on exactly the same pixels.

**Reference = cleaned WorldCover 2021 weak labels, not ground truth.** W/WV/S labels were partly derived with MNDWI/NDVI/BSI thresholds, which favours the index baseline; the model still wins clearly.

### IoU per class — test (C01, urban)

| method | W | WV | V | S | I | mIoU | OA |
|---|---|---|---|---|---|---|---|
| UNet++ EffNet-B2 (default) | 0.697 | 0.587 | 0.789 | 0.479 | 0.794 | **0.669** | 0.863 |
| SegFormer-B0 (HF, swap via config) | 0.683 | 0.524 | 0.766 | 0.443 | 0.800 | **0.643** | 0.857 |
| Index baseline, train-tuned thresholds | 0.641 | 0.084 | 0.617 | 0.301 | 0.477 | **0.424** | 0.682 |
| Index baseline, literature thresholds | 0.521 | 0.020 | 0.614 | 0.219 | 0.349 | **0.345** | 0.580 |

### IoU per class — val (C04, rural)

| method | W | WV | V | S | I | mIoU | OA |
|---|---|---|---|---|---|---|---|
| UNet++ EffNet-B2 | 0.917 | 0.206 | 0.950 | 0.734 | 0.784 | **0.718** | 0.950 |
| SegFormer-B0 | 0.893 | 0.170 | 0.925 | 0.592 | 0.778 | **0.672** | 0.928 |
| Index baseline, tuned | 0.695 | 0.001 | 0.931 | 0.675 | 0.330 | **0.526** | 0.903 |
| Index baseline, literature | 0.497 | 0.001 | 0.774 | 0.314 | 0.146 | **0.347** | 0.740 |

### Per cell (UNet++; train cells are in-sample, shown for reference only)

| cell | role | mIoU model | mIoU tuned baseline |
|---|---|---|---|
| C02 | train (in-sample) | 0.794 | 0.496 |
| C03 | train (in-sample) | 0.770 | 0.535 |
| C05 | train (in-sample) | 0.799 | 0.520 |
| C04 | val | 0.718 | 0.526 |
| C01 | test | 0.669 | 0.424 |

### Per season, test C01 (UNet++)

| season | mIoU | W IoU | S IoU |
|---|---|---|---|
| dry_jan_may | 0.676 | 0.697 | 0.491 |
| monsoon_jun_sep | 0.613 | 0.627 | 0.420 |
| post_oct_dec | 0.653 | 0.728 | 0.455 |

Test precision / recall (UNet++): W 0.93/0.73, WV 0.82/0.67, V 0.87/0.90, S 0.62/0.68, I 0.90/0.87.
Main confusions on test: I<->V and I<->S (urban mixed pixels), W->I (21% of W reference pixels; urban lake margins / shadows).

### Timings (Apple M4, shared with other jobs)

| item | value |
|---|---|
| UNet++ EffB2 training | 72.1 min, 25 epochs x 150 steps x bs16 (best epoch 24), MPS fp32 (~0.54 s/step; bf16 autocast gave no speedup) |
| SegFormer-B0 training | 14.9 min, 18 epochs, early-stopped (best epoch 12) |
| Inference, PyTorch MPS | ~2.3 s per cell-date (C01 969x900 px, window 256 / overlap 64), measured while another model trained |
| Inference, ONNX Runtime CPU | 1.36 s (8 threads) / 1.54 s (4 threads) per cell-date |
| ONNX parity | 256x256 random input: max prob diff 2.7e-06, argmax agreement 1.000; full rasters (3 C01 dates): 100% class agreement, prob diff <= 1/255 |

## Limitations

- Weak, noisy labels (WorldCover v200 ~77% global OA; annual product vs per-date states). Metrics = agreement with cleaned WorldCover.
- WorldCover has ~0 herbaceous wetland pixels in the pilot cells; **WV is a spectral pseudo-label** (rule R9) and unvalidated. Val C04 has only ~3k WV pixel-dates, so val WV IoU is unstable.
- F (earth fill) is not trained (no label source). Probability band 5 is all zeros.
- Trained on 2021 only. Inference over 2019–2026 assumes the ARD harmonisation holds; temporal generalisation was not measured.
- 5 cells; one test cell. Per-cell numbers carry large spatial variance; leave-one-cell-out CV is the next step.
- SCL-based masking leaves haze and cloud edges unflagged. Those pixels are unlabelled but still get predicted.

## Next experiments

1. Hand-label a small, stratified evaluation set (W/WV/S/F/I polygons on ~200 chips) to replace weak-label evaluation; train F.
2. Leave-one-cell-out CV, and temporal hold-out (train 2021, test 2023/2025 with labels from the same rules).
3. Encoders/weights: `--set model.encoder=tu-convnext_tiny`, `mit_b2`, SSL4EO-S12 / SatlasPretrain multispectral weights (load via a new family).
4. Foundation models (Prithvi-EO-2.0 multi-temporal, DOFA, Clay) via `models/foundation.py`: label-efficiency curves (H5).
5. Temporal models (U-TAE / TSViT) on monthly stacks to separate seasonal dry bed vs agricultural ingress.
6. Tier B high-res CD: train BIT/TinyCD with ChangeStar synthetic pairs from building masks, then fine-tune on real pairs. **There are no real bitemporal labels yet.** The CD zoo is only unit-tested (shapes, overfitting a synthetic batch).

