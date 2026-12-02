# Qiosk A1: Operations Runbook (Ubuntu, MongoDB)

**Addresses:**

| What | Address | Notes |
|---|---|---|
| Web UI | http://localhost:8090 | |
| Backend (debug) | http://127.0.0.1:8091 | |
| MongoDB | `127.0.0.1:27018` | Database `qiosk`, replica set `rs0` |

Ports 27017, 8080 and 8001 are already used by other services on this laptop,
which is why these defaults differ.

## 1. One-time setup

```bash
sudo apt update && sudo apt install -y docker-compose-v2 docker-buildx
sudo usermod -aG docker $USER      # then log out and back in (or: sudo su - $USER)

cd ~/Desktop/Qiosk_manager
cp .env.example .env && chmod 600 .env
# Generate a value for each CHANGE_ME (DJANGO_SECRET_KEY, SYNC_DEVICE_SECRET):
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
nano .env
```

## 2. First start

```bash
docker compose build
docker compose up -d mongo redis
docker compose ps                            # wait for mongo "(healthy)"; this initialises rs0
docker compose exec mongo mongosh --quiet --eval "rs.status().ok"    # prints 1

# Import the old SQLite data once. It refuses to run if MongoDB already has data:
docker compose run --rm -v "$PWD/backend/db.sqlite3:/import/db.sqlite3:ro" \
    backend python manage.py import_sqlite --sqlite /import/db.sqlite3

docker compose up -d
docker compose ps                            # backend, worker, frontend "(healthy)"
```

Open http://localhost:8090/admin, then go to **SYSTEM → Server Monitor**.

## 3. Daily commands

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Stop | `docker compose down` (**never** `down -v`: it deletes the MongoDB volume) |
| Logs | `docker compose logs -f` (one service: `docker compose logs -f worker`) |
| Status | `docker compose ps` |
| Queue status | `docker compose exec backend python manage.py sync_status` |
| Retry failed ops | `docker compose exec backend python manage.py sync_retry` |
| Mongo shell | `docker compose exec mongo mongosh qiosk` |
| Update code | `git pull && docker compose up -d --build` |

## 4. Development without the full stack

MongoDB must still run as the Docker replica set: `docker compose up -d mongo redis`.

```bash
cd ~/Desktop/Qiosk_manager/backend
../.venv/bin/pip install -r ../requirements.txt
../.venv/bin/python manage.py migrate
../.venv/bin/python manage.py register_device
../.venv/bin/python manage.py runserver 8001        # terminal 1 (Vite proxies to 8001)
../.venv/bin/python manage.py run_sync_worker       # terminal 2
cd ../frontend && npm run dev                        # terminal 3: http://localhost:5173
```

The default `MONGO_URI` is `mongodb://127.0.0.1:27018/?directConnection=true`.

**Tests:** `cd backend && ../.venv/bin/python manage.py test core sync --parallel 1`.
They create and drop a `test_qiosk` database and need the replica set.

### Trying sync against the local mock (no Azure needed)

```bash
# In backend/.env: AZURE_SYNC_API_URL=http://127.0.0.1:8765  (allowed only while DJANGO_DEBUG=true)
../.venv/bin/python manage.py mock_azure --port 8765
```

## 5. Connecting to the Azure Sync API

Full steps are in `docs/AZURE_DEPLOY.md`. In short:

```bash
./azure/deploy/deploy.sh                 # creates/updates the Azure resources, prints the URL
nano .env                                # AZURE_SYNC_API_URL=https://<printed URL>
docker compose up -d backend worker
docker compose exec backend python manage.py sync_snapshot     # once: full baseline
```

## 6. Backups

**Automatic:** the `mongo-backup` service runs every `BACKUP_INTERVAL_SECONDS`
(6 h by default). It writes `mongodump` archives of the whole `qiosk` database
to `backups/mongo/`: business data, users and the sync queue, **pending
operations included**.

Every backup is **restore-tested**: it is restored into a scratch database
`qiosk_restore_check`, its collections are compared with the live database,
and the scratch database is dropped. Each archive gets a SHA-256 checksum and
a `.counts` file, and is made read-only (0440). Archives older than
`BACKUP_RETENTION_DAYS` are pruned, but the newest `BACKUP_KEEP_MIN` are always
kept.

**Manual backup:**

```bash
docker compose exec mongo-backup /scripts/mongo-backup.sh
```

Copy `backups/` to an external drive regularly.

## 7. Restore

```bash
./scripts/restore-mongo.sh backups/mongo/qiosk-mongo-<stamp>.archive.gz --yes-replace-current-data
```

The script:
1. Checks the checksum.
2. Takes a safety backup of the current data.
3. Stops the frontend, worker and backend.
4. Runs `mongorestore --drop`.
5. Restarts everything.

Pending operations in the backup are re-sent. Azure de-duplicates them by
`operationId`.

## 8. Troubleshooting

| Symptom (Server Monitor) | Meaning / action |
|---|---|
| `DATABASE NOT A REPLICA SET` / Transactions unavailable | MongoDB wasn't started by this Compose file, or `rs0` isn't initialised. Run `docker compose up -d mongo`, wait for healthy, then check `rs.status().ok`. |
| `LOCAL DATABASE DISCONNECTED` | `docker compose ps mongo` and `docker compose logs --tail 50 mongo`. |
| MongoDB keeps restarting | Probably low memory. The cache is capped at 0.5 GB (`--wiredTigerCacheSizeGB`). Check `free -m` and close other heavy containers. |
| `Bind for 0.0.0.0:27017 failed: port is already allocated` | Another MongoDB uses 27017. This project uses 27018 (`MONGO_HOST_PORT`). |
| `AZURE NOT CONFIGURED` | Expected until Phase 2. Operations stay PENDING locally. |
| `AZURE DISCONNECTED` + `INTERNET DISCONNECTED` | No internet. Sync resumes on its own. |
| `AZURE DISCONNECTED`, internet OK | The Azure service is down or the URL is wrong. Check the last-error text. |
| Azure status `AUTH FAILED` / credentials "Changed since registration" | `SYNC_DEVICE_SECRET` doesn't match Key Vault, or changed. Fix it, then `manage.py register_device`. |
| `SYNC WORKER NOT RUNNING` | `docker compose logs worker`, then `docker compose up -d worker`. |
| `SYNCHRONIZATION FAILED` | Fix the cause shown in the table, then **Retry all**. |
| `permission denied ... docker.sock` | Run `sudo usermod -aG docker $USER`, then log out and back in. |
