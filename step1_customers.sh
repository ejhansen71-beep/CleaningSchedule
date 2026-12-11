#!/usr/bin/env bash
# STEP 1: ArrivalTimes input.txt -> customers.csv
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
python3 step1_customers.py "$@"
