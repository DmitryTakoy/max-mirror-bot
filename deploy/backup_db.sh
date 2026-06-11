#!/usr/bin/env bash
# Daily PostgreSQL backup; keeps the last 7 dumps.
set -euo pipefail

PROJECT_DIR="/root/max-mirror-bot"
BACKUP_DIR="$PROJECT_DIR/backups"
mkdir -p "$BACKUP_DIR"

cd "$PROJECT_DIR"
docker compose exec -T db pg_dump -U maxmirror maxmirror \
  | gzip > "$BACKUP_DIR/maxmirror_$(date +%Y%m%d_%H%M%S).sql.gz"

ls -1t "$BACKUP_DIR"/maxmirror_*.sql.gz | tail -n +8 | xargs -r rm -f
