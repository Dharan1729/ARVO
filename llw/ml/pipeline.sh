#!/bin/bash
# Detached end-to-end ML pipeline: wait for 2021 S2 ARD -> labels -> train UNet++ -> swap run -> inference.
# Usage: nohup llw/ml/pipeline.sh > data/models/_logs/pipeline.log 2>&1 &
set -u
cd "$(dirname "$0")/../.."
export PYTORCH_ENABLE_MPS_FALLBACK=1
PY=.venv/bin/python
LOG=data/models/_logs
WAIT_MAX_MIN=${WAIT_MAX_MIN:-240}
echo "[$(date)] waiting for data/ard/READY_2021_S2 (max ${WAIT_MAX_MIN} min)"
for i in $(seq 1 $WAIT_MAX_MIN); do [ -f data/ard/READY_2021_S2 ] && break; sleep 60; done
[ -f data/ard/READY_2021_S2 ] && echo "[$(date)] READY" || echo "[$(date)] NOT READY - using whatever 2021 ARD exists"
$PY -m llw.ml.labels --skip-download > $LOG/labels.log 2>&1 || { echo "labels FAILED"; exit 1; }
echo "[$(date)] labels done"
$PY -m llw.ml.train --config unetpp_effb2_s2 --set version=v1 > $LOG/train_unetpp.log 2>&1 || { echo "train unetpp FAILED"; exit 1; }
echo "[$(date)] unetpp trained"
$PY -m llw.ml.train --config segformer_b0_s2 --set version=v1 --set train.max_minutes=40 > $LOG/train_segformer.log 2>&1 || echo "segformer FAILED (continuing)"
echo "[$(date)] swap run done"
$PY -m llw.ml.infer --model data/models/unetpp_effb2_s2/v1 --cells all --start 2019-01-01 --end 2026-12-31 > $LOG/infer.log 2>&1 || echo "infer FAILED"
echo "[$(date)] PIPELINE DONE"
