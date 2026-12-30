#!/usr/bin/env bash
set -euo pipefail

echo "========================================"
echo "🌐 Extra Sources Pipeline Started"
echo "========================================"

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS_DIR="$ROOT_DIR/scripts"
RESULTS_DIR="$ROOT_DIR/results"
PROCESSED_DIR="$RESULTS_DIR/processed"
DOCS_DIR="$ROOT_DIR/docs"

cd "$ROOT_DIR"
mkdir -p "$PROCESSED_DIR" "$DOCS_DIR"

run_py () {
  local script="$1"
  if [[ -f "$script" ]]; then
    echo "▶️  python3 $(basename "$script")"
    python3 "$script"
    echo
  else
    echo "❌ Missing required script: $script"
    exit 1
  fi
}

# 1) Scrape JAVEnglish and JAVHD -> results/processed/
run_py "$SCRIPTS_DIR/javenglish.py"
run_py "$SCRIPTS_DIR/javhd.py"

# 2) Sanity check outputs
JAVENGLISH_CSV="$PROCESSED_DIR/javenglish.csv"
JAVHD_CSV="$PROCESSED_DIR/javhd.csv"

if [[ ! -s "$JAVENGLISH_CSV" ]]; then
  echo "❌ Missing or empty output: $JAVENGLISH_CSV"
  exit 1
fi

if [[ ! -s "$JAVHD_CSV" ]]; then
  echo "❌ Missing or empty output: $JAVHD_CSV"
  exit 1
fi

echo "========================================"
echo "✅ Extra Sources Pipeline Finished"
echo "📁 Outputs:"
echo "   - results/processed/javenglish.csv ($(wc -l < "$JAVENGLISH_CSV") lines)"
echo "   - results/processed/javhd.csv ($(wc -l < "$JAVHD_CSV") lines)"
echo "========================================"
