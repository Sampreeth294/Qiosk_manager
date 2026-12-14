# 10-minute demo: Qiosk Private Cloud

**Cast:** A1 (private cloud host, the laptop with the projector), A2 (kiosk client), optionally a phone.
**Network:** Tailscale on A1 and A2 (and the phone), same account. A1 = `100.78.164.58`.

## Before the professor arrives (T-15 min)
```bash
cd ~/Desktop/Qiosk_manager
./scripts/demo-start.sh                 # Coder + Portainer on; prints all URLs
docker ps --format 'table {{.Names}}\t{{.Status}}' | head -20
```
- **Checklist:**
  - On A2: `cd a2 && docker compose ps`, everything healthy; the kiosk agent is running.
  - On A2's browser: the Cloud Console, Theia and the Qiosk UI open (accept the certificate once, or import the CA).
  - In the Console, every service is green and the kiosk is **online**.
- **Tabs to open on A1:**
  1. http://100.78.164.58:8000/console
  2. http://100.78.164.58:3000 (Coder, logged in)
  3. https://100.78.164.58:9443 (Portainer)
  4. A terminal in `~/Desktop/Qiosk_manager`
- **If RAM is tight:** consider stopping the unrelated projects. `demo-start.sh` prints the exact commands.

---

## 1. Architecture (1 min)
- **Show:** the diagram in `docs/PRIVATE_CLOUD.md` §1.
- **Say:** "A1 is our private cloud. It replaces Azure. The Sync API, the database, file storage, secrets and the IDEs all run here, on hardware we own. A2 is the kiosk client. Tailscale is only the encrypted road between them, like a VPN or Azure's VNet."

## 2. The cloud is running (1 min)
```bash
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
```
- **Then:** switch to the **Cloud Console** tab.
- **Say:** "This is our own portal: host CPU, RAM and disk, every service with its port, connected kiosks, the data stored in the cloud and the last backup. It refreshes every 5 seconds."
- **Expected:** green dots, the kiosk online, a cloud sequence of about 184 or more, and two recent backups.

## 3. Data arrives in the A1 cloud (2 min)
1. **Run before the change:** `./scripts/cloud_proof.sh`. Point at `operations`, the **latest sequence number**, and "A2 last request: after=N".
2. **On A2:** open `http://127.0.0.1:8190/order` and place an order. Optionally, on A1, change a menu price.
3. **Wait** about 10 s, then run `./scripts/cloud_proof.sh` again.
- **Expected:** `operations` +1, and a new top row such as `ORDER_CREATED … from A2`. The Console's cloud sequence also goes up.
- **Say:** "The order was written on A2, sent over HTTPS through Tailscale, stored in **our** MongoDB on A1 (this used to be Cosmos DB), and A1's kitchen picked it up." Show A1's Orders or Kitchen screen with `A2-xx`.

## 4. Kiosk hub: command from A1 to A2 (1 min)
```bash
curl -s http://localhost:8000/kiosks | python3 -m json.tool          # note the kiosk id
curl -s -X POST http://localhost:8000/kiosks/<KIOSK_ID>/command \
     -H 'Content-Type: application/json' \
     -d '{"action":"show_message","data":{"text":"Hello from the A1 private cloud"}}'
```
- **Expected:** `{"sent": true, ...}` and the message appears on A2's agent. Check beforehand which key `agent.py` reads, for example `text` or `message`.
- **Say:** "This is a plain TCP connection on port 9000, the hub protocol, inside the private network."

## 5. Theia from A2's browser (1 min)
- **On A2:** open `http://100.78.164.58:3100`. Open `server/main.py`, add a comment, and save.
- **On A1:** run `tail -3 ~/kiosk-project/server/main.py`. The change is there.
- **Say:** "SaaS: an IDE delivered by our cloud. The files live on A1."

## 6. Coder: on-demand self-service (1.5 min)
- **In Coder:** Templates → **kiosk-dev** → *Create workspace* → name it `demo1` → *Create*.
- **Wait** about 30–60 s for it to show *Running*, then open **Terminal** and run `ls kiosk-project`.
- **On A1:** run `docker ps | grep coder-`. The new container is visible.
- **Say:** "On-demand self-service and IaaS: a developer gets a machine with one click, without asking an administrator."
- **Afterwards:** stop the workspace (*Stop*) to free RAM.

## 7. Measured service and elasticity (1.5 min)
```bash
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'
./scripts/scale_demo.sh up      # 1 -> 2 sync workers
./scripts/scale_demo.sh down    # back to 1
```
- **Also show:** Portainer → local → Containers → a container → *Stats*. Then the Console's RAM bar changing.
- **Say:** "Measured service: usage of every tenant is metered. Rapid elasticity: capacity scaled out and back in within seconds."

## 8. SSH, Git, FTP proofs (1 min)
On **A2**:
```bash
ssh sampreeths@100.78.164.58 'hostname; uptime'                                   # SSH
git clone ssh://sampreeths@100.78.164.58/home/sampreeths/git/kiosk-project.git     # Git over SSH
ftp 100.78.164.58      # login kioskftp → put a file → ls ; on A1: ls ~/kiosk-ftp  # FTP
```
**Optional DevPod (A2):**
```bash
devpod up ./kiosk-project --provider ssh --ide openvscode
```
It builds the dev container **on A1**.

## 9. Likely viva questions

| Question | Short answer |
|---|---|
| Why is this a private cloud and not just a server? | It offers self-service (Coder), broad network access (any tailnet device), pooled resources (many containers on one host), elasticity (scale_demo) and metering (Portainer/Console). Those are the NIST characteristics, used only by our own devices. |
| What replaced each Azure service? | `PRIVATE_CLOUD.md` §3: Container Apps → sync-api + edge, Cosmos → MongoDB `qiosk_cloud`, Blob → `cloud-media/`, Key Vault → `.env.sync-api`. |
| Is Tailscale the cloud? | No. It's the private network (WireGuard VPN). The cloud is A1. Data flows peer-to-peer and encrypted; Tailscale only coordinates the keys. |
| How is it secured? | HTTPS with our own CA, HMAC-signed requests per device, secrets mode 600 and never in git, ufw allowing services only on the Tailscale interface, FTP user jailed. |
| Did you lose data moving off Azure? | No. Cosmos and Blob were copied and verified (181 operations, 32 images, hashes checked); devices resumed at cursor 181. |
| What if A1 goes down? | A2 keeps working offline. Orders are queued locally and sync when A1 is back. Backups run every 6 h. |
| IaaS / PaaS / SaaS examples? | IaaS: Coder/DevPod workspaces. PaaS: Docker plus MongoDB and the Sync API as platform services. SaaS: Theia, Portainer, Qiosk UI. |
| Limitations? | A single host (no redundancy), 5 GB RAM (Coder and Portainer run on demand), and a self-signed CA that needs importing in browsers. |
| Coder vs DevPod? | Coder is a server-side platform with templates, a web UI and multiple users. DevPod is client-driven: A2 runs it and uses SSH to create the dev container on A1. |

## Backup plan (if the network fails)
- **Take these screenshots beforehand** and keep them in a folder on A1:
  1. The Cloud Console, all green with the kiosk online.
  2. `docker ps`.
  3. `cloud_proof.sh` before and after an A2 order.
  4. A1's Orders screen showing `A2-xx`.
  5. Theia editing `main.py` from A2.
  6. A Coder workspace *Running* plus its terminal.
  7. Portainer container stats.
  8. `scale_demo.sh up` output.
  9. SSH, git clone and FTP sessions from A2.
  10. `tailscale status` showing A1 and A2.
- **If A2 can't connect,** run everything on A1 against its own Tailscale IP: the Console, Theia and Coder all work locally. Say: "A2 keeps working offline. Its orders queue and will sync when the network is back."
- **If the RAM runs out,** run `./scripts/demo-stop.sh` to stop Coder and Portainer, then show their screenshots.
