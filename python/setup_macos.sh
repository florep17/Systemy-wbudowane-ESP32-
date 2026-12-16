#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "Tworzenie venv przy użyciu: $(python3 --version)"
python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "Gotowe! Uruchom test na kamerze MacBooka poleceniem:"
echo "  source \"$(pwd)/.venv/bin/activate\" && python \"$(pwd)/gesty.py\""
