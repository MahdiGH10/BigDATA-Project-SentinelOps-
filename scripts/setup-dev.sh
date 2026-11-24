#!/usr/bin/env bash
# One-time setup on Mahdi's machine. Run from the repo root: ./scripts/setup-dev.sh
set -euo pipefail

git config core.hooksPath .githooks
chmod +x .githooks/*

# Commits in this repo are authored by Mahdi, whatever the global git config says
git config user.name  "Mahdi Gharbi"
git config user.email "mgharbi031@gmail.com"

[ -f .env ] || cp .env.example .env
mkdir -p data/watch/{csv,json,txt} data/staging

echo "✔ hooks: $(git config core.hooksPath)"
echo "✔ author: $(git config user.name) <$(git config user.email)>"
echo "✔ .env ready (edit secrets if needed)"
echo "Next: make up   → http://localhost:8000/health  ·  http://localhost:5601"
