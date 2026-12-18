#!/usr/bin/env bash
# EC2 user data: install Docker, clone the repo, start the stack.
# Fill in REPO_URL and BRANCH before launching the instance.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/OWNER/sheikah-slate.git}"
BRANCH="${BRANCH:-main}"
APP_DIR=/opt/tourism

apt-get update
apt-get install -y --no-install-recommends docker.io docker-compose-v2 git
systemctl enable --now docker

mkdir -p "$APP_DIR/data"
if [ ! -d "$APP_DIR/.git" ]; then
  git clone --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"
git pull --ff-only

# Secrets arrive from SSM Parameter Store under /tourism/* in the full deploy.
if [ ! -f .env ]; then
  echo "WARNING: $APP_DIR/.env missing; copy .env.example and fill it in." >&2
fi

docker compose up -d --build
