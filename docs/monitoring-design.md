# Machine Health Monitoring and Alerting

Status: **proposal only** — no Kubernetes manifests are added by this change. Implementation follows once the
decisions in [Open Questions](#open-questions) are settled.

## Goal

Continuously observe the host that runs this single-node k3s cluster and page a human when CPU, memory or disk
crosses a level that will degrade the workloads (`immich`, `jellyfin`, `pihole`, ArgoCD itself).

In scope:

- Host CPU saturation, memory pressure (including reclaimable-cache awareness), disk space and inode exhaustion.
- Notification to a Discord channel.
- Enough history (days, not hours) to answer "was it always like this?".

Out of scope for this proposal: application-level SLOs, log aggregation (the abandoned `monitoring/loki` and
`monitoring/alloy` values), tracing, uptime probing of individual services.

## Current State

- Single-node k3s `v1.35.4+k3s1` on Ubuntu 24.04, node `suvanjan-home`, 16 vCPU, 59 GiB RAM, 8 GiB swap, one
  913 GB LVM volume at 15% used.
- Desired state is ArgoCD app-of-apps: `applications/applications.yml` points at the `applications` directory, and
  each app is `<name>.yml` (multi-source: chart + `$values` values file + a `path` for extra manifests).
- **No monitoring exists.** No Prometheus/node-exporter/Alertmanager/Grafana pods, no `monitoring.coreos.com` CRDs,
  nothing listening on 9100/9090/3000.
- `monitoring/` at the repository root holds `grafana_values.yml`, `loki_values.yml`, `alloy_values.yml` and a
  `deploy.sh` that `helm install`s them into namespace `grafana` by hand. That namespace does not exist, there are
  no Helm releases, so this is an abandoned manual attempt that never reached the cluster. It is not referenced by
  ArgoCD and should be retired by the implementation PR rather than left as a second, contradictory source of truth.

## Requirements

| ID  | Requirement                                                                                     |
| --- | ----------------------------------------------------------------------------------------------- |
| R1  | Alert on sustained host CPU, memory and disk/inode pressure with tuned thresholds, not raw spikes |
| R2  | Deliver notifications to Discord, with a clear fire/resolve distinction                          |
| R3  | Retain at least 14 days of metrics to support capacity questions                                 |
| R4  | Detect the case where the machine (or the monitor) is down — the hardest case, see below         |
| R5  | No credentials in this public repository, including in Git history                               |
| R6  | Everything declarative and ArgoCD-managed, reviewable in a pull request                          |
| R7  | Footprint small relative to the 59 GiB / 16 vCPU budget                                          |

## The Key Constraint: Where Alert Evaluation Lives

Every component of a self-hosted stack runs *on the machine being monitored*. If the host loses power, the disk
fills to the point that kubelet cannot write, or the OOM killer eats the Prometheus pod, the alerting path dies with
whatever it is supposed to report. A rule like `up{job="node-exporter"} == 0` cannot fire when the evaluation engine
is itself a victim.

Any design that claims to cover "machine down" must therefore include **one** of:

1. An evaluation point off the box (Grafana Cloud, another machine, a cloud alerting service).
2. A dead-man's switch: the monitor pings an external service on a schedule, and *that* service alerts when the
   pings stop (healthchecks.io, Uptime Kuma on a VPS or a second host).

Everything else in this document is a preference; this one is an architectural requirement.

## Options

### A. kube-prometheus-stack (Prometheus + Alertmanager + Grafana)

The upstream-blessed bundle: Prometheus, Alertmanager, node-exporter, kube-state-metrics, Grafana, ~40 bundled
dashboards, CRDs (`PrometheusRule`, `ServiceMonitor`).

- Alert rules are CRs in the repository → reviewed in PRs, no drift, no UI-only state.
- Alertmanager has the mature grouping, inhibition, silencing and retry semantics.
- Discord is a first-class receiver with `webhook_url_file`, so the URL can come from a mounted Secret.
- Footprint on this hardware: ~2 GiB RAM, ~200 m CPU idle, 10 GiB PVC at 15-day retention for host + cluster metrics.
- Cost: two config surfaces (Grafana for viewing, Alertmanager for routing), and Alertmanager's own UI is spartan.

### B. Same stack, but Grafana Unified Alerting instead of Alertmanager

Run Prometheus as the data source only (`alertmanager.enabled: false`) and define alert rules in Grafana. Grafana
runs an embedded Alertmanager for routing, so a separate Alertmanager deployment is not needed.

- One pane of glass: rules, contact points, silences and dashboards in the same UI.
- Native **Discord** contact point (see [Grafana Integrations](#grafana-notification-integrations)).
- Rules can be provisioned from files, so they can still live in Git.
- Tradeoffs: provisioned rules/contact points are read-only in the UI (needs a restart or Admin API reload to pick
  up changes — in Kubernetes that means a pod rollout per edit), alert state lives in the Grafana database rather
  than in Git, and Grafana Cloud does not support file provisioning at all, so this option does not compose with C.

### C. Grafana Cloud free tier (off-box evaluation)

`kube-prometheus-stack` (or Alloy) remote-writes a metric subset to Grafana Cloud, where alerting runs and calls the
Discord contact point.

- **Only option that solves R4 for free**: evaluation happens off the box, so `absent(up{...})` fires when the host
  stops writing.
- No PVC, no retention management, Grafana Cloud free tier gives 10k active series and 14 days retention.
- 10k series is tight: node-exporter alone is roughly 1–1.5k, but full kube-state-metrics + cAdvisor easily exceeds
  it. Would need a curated subset (node-exporter plus a handful of recording rules).
- Data leaves the machine (metrics only, no secrets), and the free tier is a third-party dependency.

### D. Minimal: Hermes cronjob posting to Discord

A scheduled script reads `/proc/loadavg`, `free`, `df` and posts when thresholds are breached, with dedupe state.

- ~20 lines, no cluster resources, zero new moving parts.
- No history, no dashboards, no PromQL, and it dies with the host — same R4 blind spot as A and B.
- Useful as a stop-gap or as the dead-man trigger, not as the target state.

### Comparison

| Option | History      | Drift risk | R4 (machine down) | Effort | Footprint       |
| ------ | ------------ | ---------- | ----------------- | ------ | --------------- |
| A      | 15d local    | Low        | No                | Medium | ~2 GiB, 10 GiB  |
| B      | 15d local    | Medium     | No                | Medium | ~2 GiB, 10 GiB  |
| C      | 14d hosted   | Low        | **Yes**           | Medium | ~1.5 GiB, no PV |
| D      | None         | n/a        | No                | Low    | Negligible      |

## Grafana Notification Integrations

Grafana Alerting (OSS and Cloud alike) ships a built-in **Discord** contact point — no plugin, no sidecar. Setup is
a webhook URL plus optional title/message templates, and the same contact point can also be tested from the UI.

Other ready-made integrations with no extra infrastructure: Slack, Mattermost, Microsoft Teams, Google Chat, Cisco
Webex, Telegram, email/SMTP, PagerDuty, Opsgenie, AWS SNS, Jira, MQTT, Kafka REST proxy, generic webhook, and
Alertmanager. Grafana IRM (on-call) is a separate product and does *not* list Discord as an escalation channel, so
it is not a route to Discord schedules/rotations.

Two constraints worth recording:

- A contact point belongs to one Alertmanager; contact points do not migrate between them.
- Destination URLs are "protected fields": only a user with Alerting admin permissions can change an existing
  integration's webhook URL. Worth knowing before handing dashboard-editor access to anyone else.

## Alert Rule Specification

Thresholds in the rules below are based on the machine's actual shape (16 cores, 59 GiB, 913 GB volume) rather than
generic defaults, which are noisy on a homelab. Every rule carries `severity` so routing can be differentiated.

| Alert                      | Expression                                                                                                       | For  | Severity |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------- | ---- | -------- |
| `HostCpuSaturation`        | `1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) > 0.85`                                                   | 15m  | warning  |
| `HostIowaitHigh`           | `avg(rate(node_cpu_seconds_total{mode="iowait"}[5m])) > 0.30`                                                     | 15m  | warning  |
| `HostMemoryPressure`       | `1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes > 0.90`                                          | 10m  | warning  |
| `HostMemoryPressureCritical` | `1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes > 0.97`                                        | 5m   | critical |
| `HostOomKill`              | `increase(node_vmstat_oom_kill[15m]) > 0`                                                                         | 0m   | critical |
| `DiskSpaceLow`             | `node_filesystem_avail_bytes{fstype!~"tmpfs\|overlay\|squashfs"} / node_filesystem_size_bytes{...} < 0.15`        | 15m  | warning  |
| `DiskSpaceCritical`        | `node_filesystem_avail_bytes{...} / node_filesystem_size_bytes{...} < 0.10`                                       | 5m   | critical |
| `DiskWillFillIn6h`         | `predict_linear(node_filesystem_avail_bytes{mountpoint="/"}[6h], 6*3600) < 0`                                     | 0m   | warning  |
| `InodesLow`                | `node_filesystem_files_free{...} / node_filesystem_files{...} < 0.10`                                             | 15m  | warning  |
| `FilesystemReadOnly`       | `node_filesystem_readonly{...} == 1`                                                                              | 5m   | critical |
| `NodeExporterDown`         | `up{job="node-exporter"} == 0`                                                                                    | 2m   | critical |
| `NodeExporterAbsent`       | `absent(up{job="node-exporter"})`                                                                                 | 5m   | critical |
| `HostLoadHigh`             | `node_load1 > 2 * count(node_cpu_seconds_total{mode="idle"})`                                                     | 15m  | warning  |
| `PvcFillingUp`             | `kubelet_volume_stats_available_bytes / kubelet_volume_stats_capacity_bytes < 0.15`                               | 15m  | warning  |

Notes:

- `MemAvailable` rather than `MemFree`: this box usually holds ~4 GiB in page cache, and `MemFree` would page on
  every large file copy.
- Disk rules must include `/var/lib/rancher` in practice: `local-path` PVCs (immich 110 GiB, jellyfin 5 GiB) and
  containerd images both live on the same LVM volume as `/`, so a full disk breaks every workload at once.
- `DiskWillFillIn6h` is the rule that actually gives lead time; percentage thresholds alone fire when it is late.
- `NodeExporterDown` and `NodeExporterAbsent` are deliberately separate: the first means scraping fails, the second
  means the whole target vanished from discovery.

Expected cardinality for this host: ~1.5k node-exporter series, which is a few hundred MB of TSDB at 15 days.

## Handling Secrets

R5 forbids committing the Discord webhook URL. Two clean mechanisms, depending on the chosen option:

- **Alertmanager (A):** receiver uses `webhook_url_file` pointing at
  `/etc/alertmanager/secrets/discord_webhook_url`; the file comes from a Kubernetes Secret created out of band and
  mounted via `alertmanagerSpec.volumes`/`volumeMounts` (or a `configSecret` if the whole routing config should stay
  out of Git). ArgoCD does not manage the Secret, so it is never pruned and never enters Git.
- **Grafana alerting (B):** provisioning files support environment interpolation — `settings.webhookUrl:
  $DISCORD_WEBHOOK_URL` is replaced with the environment variable's value at startup. The Grafana deployment gets
  that variable from a Secret via `envFrom`/`valueFrom`.

Either way the repository holds only the reference, and the Secret is created with a single `kubectl create secret`
documented in the readme.

## Recommendation

Ship **A** as the baseline, with two additions:

1. `kube-prometheus-stack` as a new ArgoCD application `applications/monitoring.yml` plus
   `applications/monitoring/` (Helm values, `PrometheusRule`s, tailnet Ingress for Grafana), following the existing
   multi-source pattern used by `pihole` and `immich`.
2. `alertmanager` routes to Discord through `webhook_url_file` (Secret out of band), and keeps a `Watchdog` route
   pointing at an external dead-man's switch to satisfy R4. A route that always fires, forwarded to a healthchecks.io
   ping URL, turns "no alerts" into a positive signal: 15 minutes of silence and the external service pages.

Rationale over B: rules stay in Git as CRs, so a threshold change is a reviewable diff instead of a click, and there
is no read-only-provisioned/UI-drift split. Grafana is then purely a viewer, which is also what makes it safe to
expose read-only over the tailnet.

Adopt **C** as a phase-2 complement if hosted history or truly independent evaluation is wanted, scoped to the
node-exporter subset so it stays under 10k series. It is the only way to have an alert that survives the host,
without maintaining a second machine.

## Rollout

1. **Baseline** — ArgoCD app with Prometheus, node-exporter (`hostNetwork: true`, `hostPID: true` so it observes the
   real host rather than a container namespace), kube-state-metrics, Grafana with the Node Exporter Full dashboard.
   No alerting yet; confirm targets are up and the graphs match `top`/`df`.
2. **Alerting** — apply the `PrometheusRule` set above, create the Discord Secret, verify fire and resolve with an
   injected test alert through the Alertmanager API.
3. **Dead-man** — add the external heartbeat and validate by stopping the Prometheus pod for 15 minutes.
4. **Cleanup** — delete the superseded `monitoring/` directory (root-level values + `deploy.sh`) in the same PR or a
   follow-up, and document the runbook next to it.

Acceptance criteria:

- Grafana reachable over the tailnet shows CPU, memory, filesystem space and inodes for `suvanjan-home`.
- A synthetic `amtool alert add` notification reaches the Discord channel within 30 seconds.
- Filling a scratch file to 89% on `/` fires `DiskSpaceLow`, and `DiskWillFillIn6h` fires earlier than the
  percentage rule on a fast fill.
- Stopping the monitor causes the external dead-man's switch to alert within the configured grace period.
- `git log -p` on the merged change contains no webhook URL, token or password.

## Risks

- Monitoring shares the disk it watches; a full disk degrades the monitor first. The dead-man's switch plus the
  `predict_linear` rule are the mitigations.
- Single replica throughout: no HA, a Grafana or Prometheus restart is a short visibility gap.
- Alert fatigue is the realistic failure mode; the 15-minute `for` durations and the `severity` split exist to keep
  the channel trustworthy.
- Grafana admin credentials and the tailnet Ingress need the same care as other exposed services (`headlamp`,
  `argocd` already follow this pattern).

## Open Questions

1. Discord: which channel/webhook should own these alerts, and should `critical` go to a different channel than
   `warning`?
2. Do we accept the Alertmanager + Grafana split (recommended), or prefer the single-pane Grafana Unified Alerting
   experience and its read-only-provisioning tradeoff?
3. Dead-man's switch: healthchecks.io, or Uptime Kuma on separate hardware, or proceed straight to Grafana Cloud?
4. Retention: 15 days local (≈10 GiB) or 30 days (≈20 GiB)? Disk is 85% free, so this is a preference, not a limit.
5. Should the abandoned `monitoring/` directory be deleted in the implementation PR, or is the Loki/Alloy log stack
   intended to be revived later and kept as a starting point?

## References

- <https://grafana.com/docs/grafana/latest/alerting/configure-notifications/manage-contact-points/integrations/configure-discord/>
- <https://grafana.com/docs/grafana/latest/alerting/set-up/provision-alerting-resources/file-provisioning/>
- <https://grafana.com/pricing/> (free tier: 10k active series, 14-day retention)
- <https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack>
- <https://prometheus-operator.dev/docs/api-reference/api/>
