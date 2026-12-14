#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data

if [[ -f data/app.pid ]] && kill -0 "$(cat data/app.pid)" 2>/dev/null; then
  echo "BTC Hyperliquid volume tape ya esta activo en http://localhost:8791"
else
  nohup python3 app.py > data/app.log 2>&1 &
  echo $! > data/app.pid
  ready=0
  for _ in {1..30}; do
    if curl -fsS http://127.0.0.1:8791/ >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 0.5
  done
  if [[ "$ready" != "1" ]]; then
    echo "No se pudo iniciar BTC Hyperliquid volume tape. Revisa data/app.log"
    exit 1
  fi
  echo "BTC Hyperliquid volume tape iniciado en http://localhost:8791"
fi

if [[ "${NO_OPEN:-0}" != "1" ]] && command -v xdg-open >/dev/null 2>&1; then
  xdg-open http://localhost:8791 >/dev/null 2>&1 &
fi
