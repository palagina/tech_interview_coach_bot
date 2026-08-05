#!/usr/bin/env bash
#
# Daily PostgreSQL backup for the interview bot.
# Dumps the database from the running postgres container, gzips it to
# ./backups/, verifies the file is non-empty, and prunes old backups.
#
# Install as a cron job (see README / deploy notes), e.g. daily at 03:00:
#   0 3 * * * /home/deploy/interview-bot/scripts/backup.sh >> /home/deploy/interview-bot/backups/backup.log 2>&1
#
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/deploy/interview-bot}"
BACKUP_DIR="$PROJECT_DIR/backups"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
DB_USER="${POSTGRES_USER:-interview}"
DB_NAME="${POSTGRES_DB:-interview_bot}"

cd "$PROJECT_DIR"
mkdir -p "$BACKUP_DIR"

STAMP="$(date +%Y%m%d_%H%M%S)"
OUT="$BACKUP_DIR/db_${STAMP}.sql.gz"

# Dump from the running postgres container (local socket → no password needed).
docker compose exec -T postgres pg_dump -U "$DB_USER" "$DB_NAME" | gzip > "$OUT"

# Fail loudly if the dump is empty (this is exactly what silently broke before).
if [ ! -s "$OUT" ]; then
    echo "ERROR: backup file is empty, removing: $OUT" >&2
    rm -f "$OUT"
    exit 1
fi

# Retention: delete gzipped dumps older than RETENTION_DAYS.
find "$BACKUP_DIR" -name 'db_*.sql.gz' -mtime +"$RETENTION_DAYS" -delete

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup OK: $OUT ($(du -h "$OUT" | cut -f1))"
