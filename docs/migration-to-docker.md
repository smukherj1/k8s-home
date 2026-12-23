# Migrating from K3s to Docker Compose

We will replace K3s and Argo CD on the home lab machine with Docker Compose, deployed from this repository by
[Komodo](https://komo.do). Each app keeps its own Tailscale name, and merging to `main` still deploys. Nothing here has
been deployed yet.

## What Moves

| App | Tailnet name | Plan |
|---|---|---|
| Immich, with its database and Valkey | `immich` | Migrate the data; same versions |
| Jellyfin | `jellyfin` | Migrate the config; media stays where it is |
| Pi-hole | `pihole` | Start fresh; it has no stored data today |
| Komodo | `komodo` | New; replaces Argo CD and Headlamp |
| Beszel | `beszel` | New; machine and container monitoring |

These go away with K3s:

- Argo CD, Headlamp, CloudNativePG and the Tailscale operator
- `homelab-minter` and `admin-minter`, which are no longer needed without Headlamp
- `applications/archived/`, `monitoring/` and `redpanda/`

[Hermes](hermes/overview.md) runs on the host and isn't affected, apart from its Kubernetes instructions.

## Folder Structure

```text
stacks/
  common/tailscale.yaml     # The Tailscale container, shared by every app
  sync/                     # Komodo resources: server, stacks, schedule, alerts
  komodo/                   # Started by hand; every other stack is deployed by Komodo
  immich/
    compose.yaml
    tailscale/serve.json    # HTTPS on the tailnet name to the app's web port
  jellyfin/                 # Same two files as Immich
  pihole/
  beszel/
```

Data lives outside git in `/srv/<app>/`, with one directory per volume. Tailscale's state is in `/srv/<app>/tailscale`.

## Common Setup

The Tailscale container is the only shared piece. Apps pull it in with Compose's `extends` instead of copying it, so a
Tailscale upgrade is a one-line change. Everything else belongs to the app.

`stacks/common/tailscale.yaml`:

```yaml
services:
  tailscale:
    image: tailscale/tailscale:v1.106.7
    environment:
      TS_AUTHKEY: ${TS_AUTHKEY}
      TS_AUTH_ONCE: "true"
      TS_STATE_DIR: /var/lib/tailscale
      TS_SERVE_CONFIG: /config/serve.json
    restart: unless-stopped
```

A typical app, `stacks/jellyfin/compose.yaml`:

```yaml
name: jellyfin
services:
  tailscale:
    extends:
      file: ../common/tailscale.yaml
      service: tailscale
    hostname: jellyfin # The tailnet name.
    volumes:
      - /srv/jellyfin/tailscale:/var/lib/tailscale
      - ./tailscale:/config:ro

  jellyfin:
    image: jellyfin/jellyfin:12.4
    devices:
      - /dev/dri:/dev/dri # Video transcoding.
    volumes:
      - /srv/jellyfin/config:/config
      - /srv/jellyfin/cache:/cache
      - /home/suvanjan/jellyfin/media:/media:ro
    restart: unless-stopped
```

Its `tailscale/serve.json`. Other apps change only the `Proxy` address:

```json
{
  "TCP": { "443": { "HTTPS": true } },
  "Web": {
    "${TS_CERT_DOMAIN}:443": {
      "Handlers": { "/": { "Proxy": "http://jellyfin:8096" } }
    }
  }
}
```

Conventions for every app:

- Pin image versions. [Renovate](https://github.com/renovatebot/renovate) opens the upgrade pull requests, replacing
  `update_helm_versions.py`.
- Use `restart: unless-stopped`, so apps return after the nightly shutdown.
- Don't publish ports on the host. Containers in an app reach each other by service name on its private network.

## App-Specific Settings

| App | Proxy target | Differences from the common setup |
|---|---|---|
| Jellyfin | `jellyfin:8096` | `/dev/dri` and the media directory |
| Immich | `immich-server:2283` | Four app containers; `stop_grace_period: 60s` on Postgres |
| Pi-hole | `127.0.0.1:80` | Shares Tailscale's network, because it also serves DNS |
| Beszel | `beszel:8090` | Its agent uses the host network and reaches the hub over a shared Unix socket |
| Komodo | `core:9120` | Also publishes `127.0.0.1:9120` for its host agent; secrets come from a local `.env` |

**Pi-hole** needs TCP and UDP port 53, which the HTTPS proxy can't carry. It joins the Tailscale container's network
directly, which also lets it see real client addresses. These are the additions to the common shape:

```yaml
services:
  tailscale:
    environment:
      TS_USERSPACE: "false"
    devices:
      - /dev/net/tun:/dev/net/tun
    cap_add:
      - NET_ADMIN

  pihole:
    network_mode: service:tailscale
    depends_on:
      - tailscale
```

Its upstream DNS servers and listening mode stay as they are today, and its data goes in `/srv/pihole/etc`.

**Immich** starts from the
[v2.2.1 Compose file](https://github.com/immich-app/immich/blob/v2.2.1/docker/docker-compose.yml), without its published
port and with these changes:

- Postgres image `ghcr.io/immich-app/postgres:17-vectorchord0.4.3-pgvector0.8.0`, to match the current database.
- Database `app` and user `postgres`, as today.
- Data in `/srv/immich/library` and `/srv/immich/postgres`.

## Tailscale

- Add `"tag:container": ["autogroup:admin"]` to `tagOwners` in [`policy.hujson`](../tailscale/policy.hujson).
- Create one reusable auth key with that tag for all apps. It is only used when an app first joins the tailnet, so its
  expiry doesn't affect running apps.
- Remove an app's old device before starting the new one, or Tailscale adds a suffix to the name.
- Pi-hole's web UI moves from `pihole-web` to `pihole`. Its two DNS addresses become one new address, so update the
  tailnet DNS settings and any clients that use the old ones.

## Deploying with Komodo

Komodo Core runs in `stacks/komodo`. Its agent, Periphery, runs on the host under systemd. Each app has an entry in
`stacks/sync/`:

```toml
[[stack]]
name = "jellyfin"
deploy = true
[stack.config]
server = "homelab"
repo = "smukherj1/k8s-home"
run_directory = "stacks/jellyfin"
file_paths = ["compose.yaml"]
# Redeploy when these change too, not only compose.yaml.
config_files = [
  { path = "../common/tailscale.yaml", requires = "Redeploy" },
  { path = "tailscale/serve.json", requires = "Redeploy" },
]
environment = """
TS_AUTHKEY = [[TS_AUTHKEY]]
"""
```

- Komodo polls GitHub, since webhooks can't reach the tailnet. A scheduled procedure runs the sync every 5 minutes, and
  `KOMODO_RESOURCE_POLL_INTERVAL="5-min"` on Core replaces the hourly default. A merge deploys within about 10 minutes.
- Secrets are Komodo variables, written as `[[NAME]]`: the Tailscale key, and the Pi-hole and Immich database passwords.
- Move Komodo's nightly jobs to about 20:00 UTC. The machine is usually off from 03:00 to 12:00 UTC.

## Monitoring and Backups

- **Beszel** alerts on CPU, memory, disk, temperature and disk health. **Komodo** alerts on failed deploys and stopped
  containers. Both send to ntfy.
- **[healthchecks.io](https://healthchecks.io)** alerts if the machine goes down unexpectedly. Beszel's
  [heartbeat](https://beszel.dev/guide/heartbeat) pings it, and a systemd unit pauses the check on a clean shutdown.
- **[restic](https://restic.net)** makes a daily off-machine copy of an Immich database dump, the photo library,
  Jellyfin's config, and Komodo's database backup and `/config/keys`.

## Migration Steps

K3s and Docker can run side by side, so apps move one at a time and K3s stays until the end.

> **Data loss warning:** all three volumes are set to `Delete`. Removing an app from `applications/` **deletes its data,
> including the Immich photo library**. Uninstalling K3s deletes everything under `/var/lib/rancher`. Do step 1 first.

### 1. Protect the Data

1. Set every volume to `Retain`, then check the result:

   ```shell
   kubectl get pv -o name | xargs -I{} kubectl patch {} \
     -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
   kubectl get pv
   ```

1. Copy the Immich library, a database dump and the Jellyfin config to another machine or disk. This machine has only
   one disk.

### 2. Set Up Docker, Komodo and Beszel

1. Install Docker Engine 29 or later. Older versions may not restart Pi-hole after a reboot, because of a
   [startup-order bug](https://github.com/moby/moby/issues/50326). Set `"shutdown-timeout": 60` in
   `/etc/docker/daemon.json`.
1. Start Komodo, then deploy Beszel through git.
1. Check that the K3s apps still work, a merge deploys, a change to `common/tailscale.yaml` redeploys, a broken Compose
   file raises an alert, and everything returns after a night switched off.

### 3. Move Pi-hole and Jellyfin

For each app, turn off automatic sync in Argo CD, on the parent `applications` app first. Stop the old app and delete
its Tailscale ingress or services, then start the new stack.

- **Pi-hole:** add the two blocklists from `applications/pihole/helm/values.yml` in the web UI, then update the DNS
  settings.
- **Jellyfin:** copy its config volume to `/srv/jellyfin/config` while it is stopped.

### 4. Move Immich

Upgrade Immich later, not as part of the move.

1. Turn off automatic sync for `immich` as above, then stop Immich but leave its database running:

   ```shell
   kubectl -n immich scale deploy/immich-server deploy/immich-machine-learning --replicas=0
   ```

1. Dump the database:

   ```shell
   kubectl -n immich exec immich-db-cluster-1 -c postgres -- \
     pg_dump --username=postgres --no-owner app | gzip > immich.sql.gz
   ```

1. Copy the library (28 GB) to `/srv/immich/library`. Keep the original for rollback.
1. Start only the new database and restore the dump, following
   [Immich's instructions](https://docs.immich.app/administration/backup-and-restore). Then delete the old Tailscale
   ingress and start the rest.
1. Compare photo and user counts, open some old photos, and test an upload and a search.

To roll back, stop the new stack and turn Argo CD sync back on. Photos uploaded since the move must be uploaded again.

### 5. Remove K3s

Wait at least two weeks, and test restoring Immich from a backup first.

1. Copy out any secrets still needed from the unused `keycloak`, `expenses` and `cert-manager` namespaces.
1. Run `/usr/local/bin/k3s-uninstall.sh`.
1. Remove the Google Cloud workload identity provider that trusted this cluster, and the old `tag:k8s` entries from the
   Tailscale policy.
1. Delete `applications/`, `monitoring/`, `redpanda/`, and the Helm update script and its tests.
1. Rewrite `bootstrap.md` and `upgrade.md`, update the Hermes instructions, and delete `monitoring.md` and
   `k8s-manifests.md`.
