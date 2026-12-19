#!/usr/bin/env bash
# EC2 user data: install Docker, clone the repo, pull SSM secrets, start the stack.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/ArnavShelke04/sheikah-slate.git}"
BRANCH="${BRANCH:-main}"
APP_DIR=/opt/tourism

apt-get update
apt-get install -y --no-install-recommends docker.io docker-compose-v2 git awscli
systemctl enable --now docker

mkdir -p "$APP_DIR/data" "$APP_DIR/data/valhalla"
if [ ! -d "$APP_DIR/.git" ]; then
  git clone --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"
git fetch origin "$BRANCH"
git checkout "$BRANCH"
git pull --ff-only origin "$BRANCH"

# Pull secrets from AWS SSM Parameter Store under /tourism/* when available.
if command -v aws >/dev/null 2>&1; then
  if params=$(aws ssm get-parameters-by-path --path "/tourism" --with-decryption \
    --query "Parameters[*].[Name,Value]" --output text 2>/dev/null); then
    if [ -n "$params" ]; then
      : > .env.tmp
      while IFS=$'\t' read -r name value; do
        key="${name##*/}"
        printf '%s=%s\n' "$key" "$value" >> .env.tmp
      done <<< "$params"
      mv .env.tmp .env
      chmod 600 .env
    fi
  fi
fi

# .env.example defaults ROUTING_PROVIDER=valhalla for the deployed stack;
# use ROUTING_PROVIDER=estimated only for a local dev fallback without tiles.
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "WARNING: $APP_DIR/.env created from .env.example; fill in real values." >&2
else
  chmod 600 .env
fi

docker compose up -d --build
