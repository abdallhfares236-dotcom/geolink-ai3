# Oracle Cloud Always Free deployment

This deployment runs the Streamlit interface and the durable background worker
as separate Docker Compose services on one Linux VM. Both containers restart
automatically after a process or host restart. SQLite data is stored in named
Docker volumes on the VM's persistent boot disk.

## Cost and availability warning

Oracle's Always Free allowance is limited and subject to account verification,
home-region availability, capacity, and Oracle's current terms. The current
published Ampere A1 allowance is 1,500 OCPU-hours and 9,000 GB-hours per month
(2 OCPUs and 12 GB RAM equivalent), plus a limited block-volume allowance.
Do not create paid resources or upgrade the tenancy for this deployment.
If the console shows any resource as billable or outside Always Free, stop and
review before provisioning. Oracle may reclaim idle Always Free compute under
its published policy; this is not a contractual uptime guarantee.

## 1. Create the VM yourself

1. Create or sign in to an Oracle Cloud Free Tier account.
2. Select your home region and create an Ampere A1 VM within the Always Free
   allowance (up to 2 OCPUs and 12 GB RAM total).
3. Use Ubuntu 22.04/24.04 ARM64 and a persistent boot volume marked Always Free.
4. Add your own SSH public key. Never send a private SSH key or account password
   in chat.
5. In the VCN security list, allow inbound TCP 22 from your own IP only, and
   TCP 8501 only from trusted addresses for the initial test. Do not expose
   Streamlit publicly without HTTPS and authentication.

## 2. Install Docker on the VM

Connect over SSH and run:

```bash
sudo apt-get update
sudo apt-get install -y git ca-certificates curl
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
newgrp docker
docker compose version
```

## 3. Deploy the development branch

```bash
git clone --branch recovery/phase-0-1-baseline --single-branch https://github.com/abdallhfares236-dotcom/geolink-ai3.git
cd geolink-ai3
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 geolink-worker
```

The default worker provider is `mock`. This proves the queue worker can stay alive
without consuming model API credits. No paid provider calls are enabled.

## 4. Verify and operate

```bash
docker compose ps
docker compose logs -f geolink-worker
docker compose restart geolink-worker
docker compose down
```

Do not use `docker compose down -v`: that deletes the persistent volumes and
their local application data.

## Important functional limitation

The worker service currently consumes only registered `ai.task` jobs from
`data/geolink_jobs.sqlite3`. The existing Streamlit chat and legacy long-task
panel still execute synchronously and are not yet wired to enqueue jobs into
this queue. Therefore deploying this stack starts a persistent worker, but does
not yet make every chat request a background job. Complete the app-to-queue
integration before describing the whole product as fully asynchronous.

## Security before public launch

- Configure HTTPS and an authentication gateway before exposing the app publicly.
- Keep `GEMINI_API_KEY` out of Git and inject it only through a host-side secret
  mechanism if/when the owner explicitly authorizes its use.
- Do not enable paid providers. The worker sets `GEOLINK_ALLOW_PAID_CALLS=false`.
- Restrict SSH and application ingress; keep database volumes private.
- Back up Docker volumes before upgrades.
