# Qiosk Private Cloud on A1

Until December 2026 the Qiosk sync service ran on Microsoft Azure. It now runs on
**A1, a self-hosted private cloud**. A2, the kiosk client, reaches A1 over
**Tailscale**, a private encrypted network that acts as the road between the two
laptops. Tailscale is not the cloud itself.

## 1. Architecture

```
                 ┌──────────────────────── A1 = PRIVATE CLOUD HOST ────────────────────────┐
                 │                                                                          │
  A2 (kiosk) ════╪═► edge (Nginx, HTTPS, private CA)  :8445 ─► sync-api ─► MongoDB qiosk_cloud│
  Tailscale      │                                     :8443 ─► Qiosk UI (frontend/backend) │
  100.104.32.121 │                                                    └► MongoDB qiosk      │
                 │  kiosk-hub (systemd)  :8000 kiosk.api + /console  :9000 TCP hub ◄═ agent  │
  Phone / A2     │  Theia IDE :3100   Coder :3000 (+ kiosk-dev workspaces)   Portainer :9443 │
  browser    ════╪═► OpenSSH :22 (DevPod, git)   ProFTPD :21   bare git ~/git/*.git         │
                 │  mongo-backup (every 6 h)  ·  ufw firewall  ·  Docker engine             │
                 └──────────────────────────── 100.78.164.58 (Tailscale) ────────────────────┘
```

## 2. Services

| Service | Purpose | Port | URL (from A1 or A2) | Start / stop |
|---|---|---|---|---|
| Cloud Console | Live status of the private cloud | 8000 | http://100.78.164.58:8000/console | part of kiosk-hub |
| kiosk-hub | kiosk.api REST and TCP hub for kiosk agents | 8000, 9000 | http://100.78.164.58:8000/docs | `sudo systemctl start\|stop kiosk-hub` |
| kiosk-hub-mongo | Hub database `kioskdb` | 127.0.0.1:27019 | — | `docker start\|stop kiosk-hub-mongo` |
| sync-api (behind edge) | A1↔A2 data relay (was Azure Container Apps) | 8445 (HTTPS) | https://100.78.164.58:8445/healthz | `docker compose up -d` / `docker compose stop` (in Qiosk_manager) |
| edge | HTTPS entry point with the private CA | 8443, 8445 | https://100.78.164.58:8443/ | part of qiosk-a1 |
| Qiosk A1 app | Restaurant admin, POS, kitchen | 8090/8091 (A1 only) | http://127.0.0.1:8090 | part of qiosk-a1 |
| MongoDB (qiosk-a1) | `qiosk` + `qiosk_cloud` (was Cosmos DB) | 127.0.0.1:27018 | — | part of qiosk-a1 |
| mongo-backup | Backs up both databases every 6 h, kept 14 days | — | `backups/mongo/` | part of qiosk-a1 |
| Theia IDE | Browser IDE on `~/kiosk-project` | 3100 | http://100.78.164.58:3100/ | `docker start\|stop theia` (always on) |
| Coder | Self-service dev workspaces (template `kiosk-dev`) | 3000 | http://100.78.164.58:3000/ | `scripts/demo-start.sh` / `demo-stop.sh` |
| Portainer | Container dashboard and metering | 9443 | https://100.78.164.58:9443/ | `scripts/demo-start.sh` / `demo-stop.sh` |
| OpenSSH | Remote shell, DevPod, git transport | 22 | `ssh sampreeths@100.78.164.58` | `sudo systemctl start\|stop ssh` |
| Git (bare repo) | Source control for the kiosk project | 22 (SSH) | `ssh://sampreeths@100.78.164.58/home/sampreeths/git/kiosk-project.git` | always available |
| ProFTPD | File transfer, user `kioskftp` locked to `/srv/kiosk-ftp` | 21 | `ftp 100.78.164.58` | `sudo systemctl start\|stop proftpd` |

**Firewall:** ufw is enabled. SSH (22) is open to all networks. Ports 21, 3000,
3100, 8000, 9000 and 9443 are open **only on the Tailscale interface**.
Docker-published ports bypass ufw, so those containers bind to the Tailscale
IP instead.

**RAM plan (5 GB laptop):** kiosk-hub, the MongoDBs, qiosk-a1 and Theia are
always on. Coder and Portainer start only for demos (`scripts/demo-start.sh`).

## 3. Azure → private cloud mapping

| Azure (public cloud) | A1 private cloud | Where |
|---|---|---|
| Container Apps (Sync API) | `sync-api` container | `cloud/sync-api` |
| Container Apps ingress and TLS | `edge` Nginx with a private CA | `cloud/edge`, `certs/` |
| Cosmos DB for MongoDB | MongoDB 8 replica set, database `qiosk_cloud` | volume `qiosk-a1_mongodata` |
| Blob Storage | Folder on A1 | `cloud-media/` |
| Key Vault | Secrets file, mode 600, not in git | `.env.sync-api` |
| Container Registry | Local Docker images | `docker images` |
| Virtual Machine | Docker containers and Coder workspaces; DevPod over SSH | Coder :3000 |
| Azure Portal / Monitor / Log Analytics | Cloud Console, Portainer, `docker stats`, `docker logs` | :8000/console, :9443 |
| VNet / public IP | Tailscale private network (WireGuard) | 100.x addresses |
| Cloud Shell / Codespaces | Theia IDE, Coder, DevPod | :3100, :3000 |
| GitHub / Azure Repos | Bare git repository over SSH | `~/git/kiosk-project.git` |
| Azure Files / Storage FTP | ProFTPD | :21 |
| Backup vault | `mongo-backup` container | `backups/mongo/` |

The data was moved with `scripts/migrate_from_azure.sh`. Every
`cloudSequence` was preserved, so A1 and A2 continued at cursor 181 with no
reset.

## 4. Service models (IaaS / PaaS / SaaS) on A1

| Model | What the user gets | Example on A1 |
|---|---|---|
| **IaaS** | Compute they manage themselves | Coder workspace / DevPod container: a Linux machine on demand |
| **PaaS** | A platform to deploy into, without managing servers | Docker engine plus MongoDB and the Sync API as managed services that the apps simply use |
| **SaaS** | A finished application in the browser | Theia IDE, Portainer, Qiosk UI, Cloud Console |

**Deployment model:** a *private cloud*. It is owned and run by us, on our
hardware, and used only by our devices over a private network.

## 5. The five NIST characteristics, demonstrated live

| NIST characteristic | Live demonstration on A1 |
|---|---|
| **On-demand self-service** | In Coder, click *Create workspace* → template **kiosk-dev** → a container starts on A1 with `~/kiosk-project`. No administrator is involved. |
| **Broad network access** | From A2 (or a phone with Tailscale): open the Cloud Console, Theia and the Qiosk UI at `100.78.164.58`. |
| **Resource pooling** | One host serves many tenants and services: Cloud Console (RAM/CPU) plus `docker stats --no-stream` showing about 15 containers sharing 5 GB RAM. |
| **Rapid elasticity** | `scripts/scale_demo.sh up` scales the sync worker from 1 to 2 in seconds; `scale_demo.sh down` scales it back. The Console's RAM figure changes accordingly. |
| **Measured service** | Portainer container statistics, `docker stats --no-stream`, and the Cloud Console (CPU %, RAM, disk, document counts). |

## 6. A2 (kiosk client) setup

1. **Tailscale:** `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up --hostname=qiosk-a2`, signing in with the same Google account as A1.
2. **Qiosk client app:** branch `private-cloud-migration`. In `a2/.env`, set `SYNC_API_URL=https://100.78.164.58:8445` and `SYNC_CA_FILE=/certs/qiosk-ca.pem`, and copy `a2/certs/qiosk-ca.pem` from A1. Then `cd a2 && docker compose up -d`.
3. **Kiosk agent:** `agent.py` with `HUB_HOST=100.78.164.58` and `HUB_PORT=9000` in its `.env`.
4. **DevPod (SSH provider pointing at A1):**
   ```bash
   devpod provider add ssh -o HOST=sampreeths@100.78.164.58
   git clone ssh://sampreeths@100.78.164.58/home/sampreeths/git/kiosk-project.git
   devpod up ./kiosk-project --provider ssh --ide openvscode
   ```
   DevPod builds the `.devcontainer` **on A1**, so A2 only needs a browser.
5. **Browser:** Cloud Console, Theia, Coder and the Qiosk UI at the URLs in section 2.

## 7. Operations

```bash
./scripts/demo-start.sh          # Coder + Portainer on, prints all URLs (sudo for coder)
./scripts/demo-stop.sh           # Coder + Portainer off (frees RAM)
./scripts/cloud_proof.sh         # what is stored in the cloud right now
./scripts/scale_demo.sh up|down  # elasticity demo
./scripts/make_certs.sh          # re-issue the edge certificate (the CA stays the same)
docker compose ps                # qiosk-a1 health
systemctl status kiosk-hub       # hub health
```
