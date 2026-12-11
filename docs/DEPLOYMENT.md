# Deployment runbook — Hostinger VPS, Ubuntu 24.04 LTS

Production deployment needs explicit owner approval. These steps are prepared, not executed.

## 1. Provision (once, as root)
```bash
scp -r qivara-factory root@VPS:/root/
ssh root@VPS 'bash /root/qivara-factory/deploy/hostinger-setup.sh qivara'
```
Installs Docker + compose plugin, UFW (22/80/443 only), fail2ban, unattended upgrades, key-only SSH, 2 GB swap.

## 2. Configure
```bash
sudo -iu qivara
cp -r /root/qivara-factory/* /opt/qivara-factory/ && cd /opt/qivara-factory   # or git clone
cp .env.example .env && chmod 600 .env
# fill QF_SECRET_KEY, QF_ENCRYPTION_KEY, POSTGRES_PASSWORD (+ matching QF_DATABASE_URL), STUDIO_DOMAIN,
# ACME_EMAIL, Telegram token/chat id. Keep QF_AI_LIVE_CALLS_ENABLED=false until approved.
```
DNS: point `studio.qivara.fun` (A/AAAA) to the VPS **only when approved** — do not change existing records.

## 3. Start
```bash
docker compose build
docker compose up -d              # migrate runs first, then api/workers/beat/web/caddy
docker compose exec api python -m app.cli create-admin --email you@example.com
docker compose ps && curl -fsS https://$STUDIO_DOMAIN/health/ready
```
Then log in, enrol MFA (required for admins when `QF_REQUIRE_ADMIN_MFA=true`), configure AI providers/models/
routes and budgets, sources and rights.

## 4. Upgrades
```bash
git pull   # or copy files
docker compose build && docker compose up -d   # migrate service applies Alembic migrations before api starts
```
Rollback: `docker compose run --rm migrate alembic downgrade -1` only if the release notes say the downgrade
is safe; otherwise restore from backup.

## 5. Backups and restore test
```bash
crontab -e   # 15 3 * * * cd /opt/qivara-factory && ./deploy/backup.sh >> backups/backup.log 2>&1
./deploy/restore.sh backups/qivara-<stamp>.dump               # restores into qivara_restore_test (safe)
./deploy/restore.sh backups/qivara-<stamp>.dump qivara        # live restore: asks for confirmation
```
Run a restore test at least monthly. Off-site copies: set `BACKUP_S3_*` (e.g. Cloudflare R2).

## 6. Monitoring
- `GET /health/live`, `GET /health/ready` (DB + Redis), container health and restart policies.
- Telegram: critical alerts (dead-letter jobs, parser structure changes, source failures, provider auth errors,
  budgets, rights expiry) and the daily report.
- Logs: `docker compose logs -f api worker-parsing` (JSON, with correlation ids; rotated 5×20 MB).
