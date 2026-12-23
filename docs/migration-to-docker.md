# Migrating from K3s to Docker Compose

This document proposes replacing K3s and Argo CD on the home lab machine with Docker Compose, managed from git by
[Komodo](https://komo.do). It is an alternative to running [monitoring.md](monitoring.md) on the current cluster.
Nothing here has been deployed. Facts about the cluster were checked on 2026-12-23.

## Recommendation

**Migrate, using Komodo, if the `homelab-minter` service can be dropped or replaced.** That service depends on
Kubernetes itself (see [Open Questions](#open-questions)). Everything else has a direct Compose equivalent.

- **Why:** there are far fewer moving parts to understand, upgrade and monitor. One machine that is switched off most
  nights gets little from an orchestrator.
- **GitOps stays:** a merge to `main` still deploys automatically. Drift correction is weaker than in Argo CD.
- **Monitoring gets simpler:** two small tools replace the Prometheus stack.
- **Not a reason:** saving memory. K3s and its supporting services use about 2.6 GB, but the machine has 54 GB free.

## What Changes

| Today | After | Notes |
|---|---|---|
| K3s | Docker Engine with Compose | No more stepping through Kubernetes minor versions |
| Argo CD | Komodo | See [GitOps with Komodo](#gitops-with-komodo) |
| Helm charts and values | One `compose.yaml` per app | |
| Tailscale operator | A Tailscale container per app | Keeps one tailnet name per app |
| CloudNativePG | A plain Postgres container | Backups become our job, though none are automated today |
| `local-path` volumes | Directories under `/srv` | Easy to find and back up |
| Headlamp | Komodo UI | Removed |
| `admin-minter` | Nothing | Removed, since it only issues Kubernetes tokens |
| `homelab-minter` | **Undecided** | Blocks removing K3s |
| `update_helm_versions.py` | [Renovate](https://github.com/renovatebot/renovate) | Opens pull requests for new image versions |

Immich, Jellyfin and Pi-hole move across. [Hermes](hermes/overview.md) already runs outside the cluster, so it keeps
working, but its Kubernetes and chart-upgrade instructions need rewriting.

### What We Gain

- **Clean restarts.** Every shutdown currently leaves dead pods behind, and 1,794 of the 1,822 pods are leftovers.
  Docker restarts the same containers at boot.
- **Fewer components.** Argo CD, the CloudNativePG and Tailscale operators, CoreDNS and Headlamp all go.
- **Simpler debugging.** An app is one file, its data is one directory, and `docker compose logs` shows what happened.

### What We Lose

- **Full drift correction.** Argo CD reverts any manual change to the cluster. Komodo compares its configuration and
  the Compose files with what it last deployed, so it can miss a container that was changed by hand.
- **A self-managed deployer.** Argo CD upgrades itself from git. Komodo is started and upgraded by hand.
- **Kubernetes features and practice.** This includes workload identity, and the experience of running a cluster.

## Komodo or Portainer

| | Komodo | Portainer |
|---|---|---|
| License | Open source, no server limit | Community Edition is open source; Business Edition is closed, free for 3 nodes |
| App definitions in git | Compose files **and** the list of apps | Compose files; the list of apps lives in Portainer |
| Direction | Focused on Docker | 3.0 is built around Kubernetes; Community Edition [stays on 2.x](https://itsfoss.com/news/portainer-community-edition-freeze/) |
| Alerts to ntfy | Built in | Not checked |

Komodo fits better because its
[Resource Sync](https://github.com/moghtech/komodo/blob/main/docsite/docs/automate/sync-resources.md) works like the
Argo CD app-of-apps in `applications/`: adding an app means adding a file to git. Portainer's investment is also moving
away from plain Docker.

If Komodo disappoints, the Compose files work without it. The fallback is a systemd timer that runs `git pull` and
`docker compose up -d`.

## GitOps with Komodo

Komodo has two parts: **Core** (the UI and its database, run with Compose) and **Periphery** (an agent on the host, for
which Komodo recommends a systemd service). The files live in this repository:

```text
stacks/
  komodo/       # Core and its database, started by hand
  sync/         # Komodo resources: server, stacks, schedules, alerts
  immich/compose.yaml
  jellyfin/compose.yaml
  pihole/compose.yaml
  beszel/compose.yaml
```

### Deploying on Merge

GitHub webhooks can't reach Komodo, because it is only available on the tailnet. Komodo polls instead, much like Argo CD
does today. A scheduled procedure runs the sync every five minutes:

```toml
[[stack]]
name = "pihole"
deploy = true
[stack.config]
server = "homelab"
repo = "smukherj1/k8s-home"
run_directory = "stacks/pihole"
file_paths = ["compose.yaml"]
environment = """
PIHOLE_PASSWORD = [[PIHOLE_PASSWORD]]
TS_AUTHKEY = [[TS_AUTHKEY]]
"""

[[procedure]]
name = "deploy-from-git"
[procedure.config]
schedule = "Every 5 minutes"
schedule_alert = false # Otherwise it notifies on every run.

[[procedure.config.stage]]
name = "Sync"
executions = [
  { execution.type = "RunSync", execution.params.sync = "homelab" },
]
```

Turn on the sync's `delete` option to match Argo CD's pruning, but only after testing what it does to the containers of
a removed app.

### Secrets

Today's secrets are created by hand with `kubectl` and are not in git. The equivalent is Komodo's secret variables,
which are encrypted in its database and referenced as `[[NAME]]`. Only a handful are needed: the Immich database
password, the Pi-hole password, the Tailscale key and the notification URLs.

Back up Komodo's `/config/keys` directory too. Its database backups can't be restored without the encryption key.

## Networking

Each app gets a [Tailscale container](https://tailscale.com/kb/1282/docker) and shares its network. This matches today's
setup, where every app is its own tailnet device, and needs no ports open on the host. For example, Pi-hole:

```yaml
services:
  tailscale:
    image: tailscale/tailscale:v1.106.7
    hostname: pihole
    environment:
      TS_AUTHKEY: ${TS_AUTHKEY}
      TS_EXTRA_ARGS: --advertise-tags=tag:container
      TS_STATE_DIR: /var/lib/tailscale
      TS_USERSPACE: "false"
      TS_SERVE_CONFIG: /config/serve.json # HTTPS on 443 to the web UI on port 80.
    volumes:
      - /srv/pihole/tailscale:/var/lib/tailscale
      - ./tailscale:/config:ro
    devices:
      - /dev/net/tun:/dev/net/tun
    cap_add:
      - NET_ADMIN
    restart: unless-stopped

  pihole:
    image: pihole/pihole:2026.11.0
    network_mode: service:tailscale
    depends_on:
      - tailscale
    environment:
      FTLCONF_webserver_api_password: ${PIHOLE_PASSWORD}
      FTLCONF_dns_upstreams: 8.8.8.8;8.8.4.4
      FTLCONF_dns_listeningMode: all
    volumes:
      - /srv/pihole/etc:/etc/pihole
    restart: unless-stopped
```

- Add `tag:container` to `tagOwners` in [`tailscale/policy.hujson`](../tailscale/policy.hujson).
- To keep a name such as `immich`, remove the old device from the tailnet before starting the new one. Otherwise
  Tailscale adds a suffix.
- Pi-hole goes from two DNS addresses (TCP and UDP) to one new address. Update it wherever clients or the tailnet DNS
  settings point at the old ones.
- [Tailscale Services](https://tailscale.com/docs/features/tailscale-services) would avoid the extra containers, but its
  standard endpoints are TCP-only and Pi-hole needs UDP.

## Monitoring

**Yes, this makes monitoring simpler.** Most of kube-prometheus-stack exists to watch Kubernetes. Without a cluster, two
small tools cover the same needs:

| Need | On K3s | On Docker |
|---|---|---|
| App down or unhealthy | kube-state-metrics, Prometheus, Alertmanager | Komodo |
| CPU, memory, disk | node-exporter, Prometheus, Alertmanager | Komodo or Beszel |
| Temperatures, disk health | Custom rules, smartctl-exporter | [Beszel](https://beszel.dev) |
| Graphs | Grafana | Beszel |
| Phone notifications | Alertmanager to ntfy | Komodo and Beszel to ntfy |
| Logs | None (Loki was removed) | `docker compose logs` or the Komodo UI |

Send resource alerts from Beszel only, to avoid duplicates. The trade-off is flexibility: there is no PromQL, and fewer
ready-made rules.

Simpler monitoring alone doesn't justify the migration. Beszel could also watch this machine while it runs K3s, but it
would not see the individual containers, because K3s doesn't use Docker.

### Detecting an Unexpected Outage

Both tools run on the machine they watch, so a [healthchecks.io](https://healthchecks.io) check is still needed. The
nightly shutdown is intentional and must not raise an alert:

1. Beszel's [heartbeat](https://beszel.dev/guide/heartbeat) pings the check while the machine is up.
2. On a clean shutdown, a systemd unit pauses the check through the healthchecks.io API.
3. The first ping after boot resumes it.

A power cut or crash skips step 2, so it still alerts. The unit must run after Docker stops, because a late ping would
resume the check, and before the network goes down. Ordering it `After=network-online.target` and
`Before=docker.service` does this, since systemd reverses the order at shutdown.

This can't detect a machine that fails to come back after a clean shutdown. The same approach works on K3s.

### Nightly Shutdown

- The machine is usually off between about 03:00 and 12:00 UTC. Komodo's default jobs run at 01:00 (database backup) and
  03:00 (image updates), so move them to a time when it is on, such as 20:00 UTC.
- Docker gives containers 10 seconds to stop by default. Set `stop_grace_period: 60s` for Postgres and
  `"shutdown-timeout": 60` in `/etc/docker/daemon.json`.

## Migration Plan

Docker and K3s can run side by side, so apps move one at a time. Keep K3s installed until the end so that each step can
be undone.

> **Data loss warning:** all three persistent volumes use the `Delete` reclaim policy. Removing an app from
> `applications/` makes Argo CD prune it, which **deletes its data, including the Immich photo library**.
> `k3s-uninstall.sh` also deletes everything under `/var/lib/rancher`. Finish step 1 before anything else.

### 1. Protect the Data

1. Set every volume to `Retain`, then check the result:

   ```shell
   kubectl get pv -o name | xargs -I{} kubectl patch {} \
     -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
   kubectl get pv
   ```

1. Copy the Immich library, an Immich database dump and the Jellyfin config to **another machine or disk**. This machine
   has only one disk.

### 2. Try Komodo

1. Install Docker Engine, then Komodo Core and Periphery. Confirm that the K3s apps still work afterwards, since both
   manage firewall rules.
1. Deploy Beszel through git as a test app.
1. Check the behavior this proposal relies on: a merge deploys within about five minutes, a bad Compose file raises an
   alert, a removed app is handled as expected, and everything returns after a night switched off.

**Stop here if Komodo doesn't feel better than Argo CD.** Nothing has been migrated yet.

### 3. Move Pi-hole and Jellyfin

- **Pi-hole** has no stored data in K3s today, so it starts fresh. Copy the blocklist URLs from
  `applications/pihole/helm/values.yml`.
- **Jellyfin** needs its config volume copied to `/srv/jellyfin/config` while it is stopped. Media stays in
  `/home/suvanjan/jellyfin/media`. Pass through `/dev/dri` for video transcoding.

### 4. Move Immich

Don't combine this with an upgrade. Immich runs v2.2.1 and the latest is v4.0.1, so move first and upgrade later. Start
from the [v2.2.1 Compose file](https://github.com/immich-app/immich/blob/v2.2.1/docker/docker-compose.yml), with these
changes:

- Use the image `ghcr.io/immich-app/postgres:17-vectorchord0.4.3-pgvector0.8.0`. The file's default is Postgres 14, but
  the current database is Postgres 17 with exactly these extension versions.
- Set the database name to `app` and the user to `postgres`, as today.

1. Turn off automatic sync in Argo CD, on the parent `applications` app first and then `immich`. Otherwise Argo CD
   restarts whatever is stopped.
1. Stop Immich, leaving its database running:

   ```shell
   kubectl -n immich scale deploy/immich-server deploy/immich-machine-learning --replicas=0
   ```

1. Dump the database (about 220 MB):

   ```shell
   kubectl -n immich exec immich-db-cluster-1 -c postgres -- \
     pg_dump --username=postgres --no-owner app | gzip > immich.sql.gz
   ```

1. Copy the library (28 GB) to `/srv/immich/library`. There is room to copy rather than move, which keeps the original
   for rollback.
1. Start only the new database and restore the dump, following
   [Immich's restore instructions](https://docs.immich.app/administration/backup-and-restore) for the `search_path`
   adjustment. Then start the rest.
1. Compare photo and user counts, open some old photos, and test a phone upload and a search.

To roll back, stop the Compose stack and turn sync back on. Photos uploaded since the move would need to be uploaded
again.

### 5. Remove K3s

Wait at least two weeks, with a tested Immich restore from backup, and settle `homelab-minter` first.

1. Copy anything still needed out of the cluster, including secrets in the unused `keycloak`, `expenses` and
   `cert-manager` namespaces.
1. Run `/usr/local/bin/k3s-uninstall.sh`.
1. Remove `applications/`, `monitoring/`, `redpanda/` and the Helm update script. Rewrite `bootstrap.md` and
   `upgrade.md`, and update the Hermes instructions.

## Backups

There is no automated backup of Immich's database in this repository today, and that gap matters more than the choice of
platform. As part of the move, schedule a daily `pg_dump` and copy it, the photo library and Komodo's keys off the
machine with a tool such as [restic](https://restic.net).

## Open Questions

1. **Is `homelab-minter` still used?** It hands out tokens signed by the cluster, which Google Cloud trusts through
   workload identity. Docker has nothing equivalent. The options are:
   - drop it, if nothing uses it;
   - run a small OIDC issuer and register that with Google Cloud instead;
   - use a Google service account key, which is simple but is a long-lived secret;
   - keep K3s only for this, which defeats the purpose.
1. **Is running Kubernetes a goal in itself?** If the lab is partly for practice, that may outweigh the simplicity.
1. **Where should off-machine backups go?**
