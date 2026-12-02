# Qiosk A1: Operations Runbook (Ubuntu)

## 1. One-time setup

```bash
# Docker Compose plugin (only docker.io is installed today)
sudo apt update && sudo apt install -y docker-compose-v2
# Let your user run docker without sudo, then log out and back in
sudo usermod -aG docker $USER

cd ~/Desktop/Qiosk_manager
cp .env.example .env && chmod 600 .env
# Generate a value for each CHANGE_ME (DJANGO_SECRET_KEY, DB_PASSWORD, SYNC_DEVICE_SECRET):
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
nano .env
```

## 2. First start (moving existing SQLite data into PostgreSQL)

```bash
docker compose build
docker compose up -d db redis mongo
./scripts/migrate-sqlite-to-postgres.sh     # refuses to overwrite a non-empty PostgreSQL
docker compose up -d
docker compose ps                            # all services "healthy"
```

Open http://localhost:8080/admin, then go to **SYSTEM → Server Monitor**.

## 3. Daily commands

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Stop | `docker compose down` (**never** `down -v`: it deletes the database volumes) |
| Logs | `docker compose logs -f` (one service: `docker compose logs -f worker`) |
| Status | `docker compose ps` |
| Queue status | `docker compose exec backend python manage.py sync_status` |
| Retry failed ops | `docker compose exec backend python manage.py sync_retry` |
| Rebuild Mongo mirror | `docker compose exec backend python sync_to_mongo.py` |
| Update code | `git pull && docker compose up -d --build` |

## 4. Development without Docker (SQLite)

```bash
cd ~/Desktop/Qiosk_manager
.venv/bin/pip install -r requirements.txt
cp backend/.env.example backend/.env        # set DJANGO_SECRET_KEY and SYNC_DEVICE_SECRET
cd backend
../.venv/bin/python manage.py migrate
../.venv/bin/python manage.py register_device
../.venv/bin/python manage.py runserver 8001            # terminal 1
../.venv/bin/python manage.py run_sync_worker           # terminal 2
cd ../frontend && npm run dev                            # terminal 3: http://localhost:5173
```

Live WebSocket order updates need Redis (`sudo apt install redis-server`).
The Mongo mirror needs MongoDB; without it the app still works, and mirror writes
are skipped by the circuit breaker.

### Trying sync against the local mock (no Azure needed)

```bash
# In backend/.env: AZURE_SYNC_API_URL=http://127.0.0.1:8765  (allowed only while DJANGO_DEBUG=true)
../.venv/bin/python manage.py mock_azure --port 8765     # terminal 4
```

Create an order, and the dashboard shows it go PENDING → SYNCED. Stop the mock
(Ctrl+C) and new orders stay PENDING, with Azure shown as DISCONNECTED. Restart the
mock and they sync on their own.

## 5. Connecting to the real Azure Sync API (Phase 2)

1. Store the same `SYNC_DEVICE_SECRET` in Azure Key Vault for device `A1`.
2. Set `AZURE_SYNC_API_URL=https://<your-app>.azurewebsites.net` in `.env`.
3. Queue a full baseline once: `docker compose exec backend python manage.py sync_snapshot`.
4. Restart the worker: `docker compose up -d worker`.

## 6. Backups

**Automatic:** every `BACKUP_INTERVAL_SECONDS` (6 h by default).

| Database | Written to | Verification |
|---|---|---|
| PostgreSQL | `backups/postgres/` | Restore-tested into a scratch database; row counts compared with the manifest |
| MongoDB | `backups/mongo/` | `mongorestore --dryRun` |

Each backup has a SHA-256 manifest and is made read-only (0440). Retention is
`BACKUP_RETENTION_DAYS`, but the newest `BACKUP_KEEP_MIN` backups are always kept.

The PostgreSQL backup includes the sync queue, so **pending (unsynced) operations
are backed up too**.

**Manual:**

```bash
docker compose exec db-backup python manage.py backup_database --dir /backups/postgres --verify-restore
docker compose exec mongo-backup /scripts/mongo-backup.sh
# Without Docker (SQLite):
cd backend && ../.venv/bin/python manage.py backup_database
```

Copy `backups/` to an external drive regularly. A backup on the same disk does
not survive a disk failure.

## 7. Restore

```bash
# PostgreSQL (takes a safety backup of the current data first):
./scripts/restore-postgres.sh backups/postgres/qiosk-pg-<stamp>.dump --yes-replace-current-data

# MongoDB mirror (or simply rebuild it: docker compose exec backend python sync_to_mongo.py):
docker compose exec mongo-backup mongorestore --uri mongodb://mongo:27017/ --drop \
    --archive=/backups/mongo/qiosk-mongo-<stamp>.archive.gz --gzip

# SQLite (non-Docker): stop the server and worker first, then
cp backups/qiosk-sqlite-<stamp>.sqlite3 backend/db.sqlite3 && chmod 644 backend/db.sqlite3
```

After a restore, the worker re-sends any operations that were pending at backup
time. Azure answers `DUPLICATE` for ones it already has, so nothing is doubled.

## 8. Troubleshooting

| Symptom (Server Monitor) | Meaning / action |
|---|---|
| `AZURE NOT CONFIGURED` | `AZURE_SYNC_API_URL` or `SYNC_DEVICE_SECRET` is empty. Expected until Phase 2. Everything works locally; operations stay PENDING. |
| `AZURE DISCONNECTED` + `INTERNET DISCONNECTED` | No internet. Nothing to do: sync resumes on its own when the connection returns. |
| `AZURE DISCONNECTED`, internet OK | The Azure service is down or the URL is wrong. Check the last-error text on the page. |
| Device credentials "Changed since registration" | `SYNC_DEVICE_SECRET` changed. Run `manage.py register_device`, and update Key Vault to match. |
| Azure status `AUTH FAILED` | The secret doesn't match Azure's copy. Fix `.env` or Key Vault, then `docker compose up -d worker`. |
| `SYNC WORKER NOT RUNNING` | `docker compose logs worker`, then `docker compose up -d worker`. |
| `SYNCHRONIZATION FAILED` | Read the error in the failed-operations table. Fix the cause, then **Retry all**. Later versions of the same entity wait until then. |
| `LOCAL DATABASE DISCONNECTED` | `docker compose ps db` and `docker compose logs db`. The worker reconnects automatically. |
| MongoDB disconnected | Only the mirror is affected; orders keep working. `docker compose restart mongo`. |
| `permission denied ... docker.sock` | Run `sudo usermod -aG docker $USER`, then log out and back in. |
| `docker: unknown command: docker compose` | Run `sudo apt install docker-compose-v2`. |
| Login fails over LAN IP | Add the IP to `DJANGO_ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and set `A1_HTTP_BIND=0.0.0.0`. |
