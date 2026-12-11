#!/usr/bin/env bash
# Restore a backup into the running postgres container. DESTRUCTIVE for the target database.
# Usage: ./deploy/restore.sh backups/qivara-YYYYMMDDTHHMMSSZ.dump [target_db]
# With a target_db other than the live one this is a restore *test* (the live DB is untouched).
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
FILE="$1"; TARGET="${2:-qivara_restore_test}"
[ -f "$FILE.sha256" ] && sha256sum -c "$FILE.sha256"
U="${POSTGRES_USER:-qivara}"
if [ "$TARGET" = "${POSTGRES_DB:-qivara}" ]; then
  read -r -p "This will overwrite the LIVE database '$TARGET'. Type the database name to continue: " ok
  [ "$ok" = "$TARGET" ] || { echo "aborted"; exit 1; }
  docker compose stop api worker-parsing worker-ai worker-default beat
fi
docker compose exec -T postgres dropdb -U "$U" --if-exists "$TARGET"
docker compose exec -T postgres createdb -U "$U" "$TARGET"
docker compose exec -T postgres pg_restore -U "$U" -d "$TARGET" --no-owner --exit-on-error < "$FILE"
docker compose exec -T postgres psql -U "$U" -d "$TARGET" -tAc \
  "select 'alembic='||version_num from alembic_version; select 'novels='||count(*) from novels; select 'revisions='||count(*) from source_revisions;"
if [ "$TARGET" = "${POSTGRES_DB:-qivara}" ]; then docker compose up -d; fi
echo "restore into $TARGET finished"
