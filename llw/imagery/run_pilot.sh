#!/usr/bin/env bash
# Detached, resumable pilot ingestion chain. Every step is idempotent: re-running this script after a
# crash/interruption resumes where it stopped (existing ARD skipped by sha/acquisition ids).
#   nohup llw/imagery/run_pilot.sh s2 > data/ard/_logs/pilot_s2.log 2>&1 &
#   nohup llw/imagery/run_pilot.sh s1 > data/ard/_logs/pilot_s1.log 2>&1 &
set -u
cd "$(dirname "$0")/../.."
export PYTHONWARNINGS=ignore::DeprecationWarning
PY=.venv/bin/python
ingest() { for attempt in 1 2 3; do $PY -m llw.imagery.cli ingest "$@" && return 0; echo "attempt $attempt failed; retry in 60s"; sleep 60; done; return 1; }
case "${1:-}" in
  s2)
    # wait for any other S2 ingest (e.g. the 2021 priority run) to finish: one S2 writer at a time
    while pgrep -f "llw.imagery.cli ingest.*--sensor s2" >/dev/null; do sleep 30; done
    ingest --cells all --sensor s2 --start 2021-01-01 --end 2021-12-31 --workers 14 --ready-file READY_2021_S2
    ingest --cells all --sensor s2 --start 2019-01-01 --end 2026-10-31 --workers 14 --ready-file READY_S2_ALL ;;
  s1)
    while pgrep -f "llw.imagery.cli ingest.*--sensor s1" >/dev/null; do sleep 30; done
    ingest --cells all --sensor s1 --start 2019-01-01 --end 2026-10-31 --months 6-11 --workers 8
    ingest --cells all --sensor s1 --start 2019-01-01 --end 2026-10-31 --workers 8 --ready-file READY_S1_ALL ;;
  *) echo "usage: $0 s2|s1"; exit 2 ;;
esac
