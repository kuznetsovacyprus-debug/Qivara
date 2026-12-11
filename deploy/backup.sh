#!/usr/bin/env bash
# Database backup: compressed custom-format pg_dump with retention, optional off-site copy (S3-compatible).
# Cron (as deploy user):  15 3 * * *  cd /opt/qivara-factory && ./deploy/backup.sh >> backups/backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
FILE="backups/qivara-${STAMP}.dump"
mkdir -p backups
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-qivara}" -d "${POSTGRES_DB:-qivara}" -Fc -Z 6 > "$FILE"
# verify the archive is readable before trusting it
docker compose exec -T postgres pg_restore --list < "$FILE" > /dev/null
sha256sum "$FILE" > "$FILE.sha256"
echo "$(date -u +%FT%TZ) backup ok: $FILE ($(du -h "$FILE" | cut -f1))"
find backups -name 'qivara-*.dump*' -mtime +"${BACKUP_RETENTION_DAYS:-14}" -delete
if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
  docker run --rm -v "$PWD/backups:/b:ro" -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY amazon/aws-cli \
    s3 cp "/b/$(basename "$FILE")" "s3://${BACKUP_S3_BUCKET}/db/" --endpoint-url "${BACKUP_S3_ENDPOINT}"
fi
