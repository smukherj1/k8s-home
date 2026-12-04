# Machine Health Monitoring and Alerting

Status: **proposal only** — no Kubernetes manifests are added by this change. Implementation follows once the
decisions in [Open Questions](#open-questions) are settled.

Revision history:

- v1 proposed `kube-prometheus-stack` with `PrometheusRule` CRs, Alertmanager routing to Discord, Grafana as a
  viewer, plus an external dead-man's switch.
- v2 responds to an architecture review that asked whether the job can be done with fewer moving parts. Its
  conclusion — that the dead-man's switch, once present, can carry the whole job — is adopted here. v1's factual
  errors are corrected inline, and the heavyweight option is kept as a documented, optional phase rather than the plan.

## Goal

Alert a human when host CPU, memory or disk on this machine reaches a level that degrades the workloads running on it
(`immich`, `jellyfin`, `pihole`, ArgoCD itself), and deliver that alert to Discord.

Priorities, in the order they were stated:

1. Simplify the configuration — the smallest number of moving parts that meets the goal.
2. Reduce maintenance burden — nothing that needs periodic hand-holding or its own upgrade treadmill.
3. Reuse what already exists where that genuinely simplifies things.

Explicitly *not* goals: dashboards, long-term trend analysis, per-pod SLOs, log aggregation, tracing.

## Current State

- Single-node k3s `v1.35.4+k3s1` on Ubuntu 24.04, node `suvanjan-home`, 16 vCPU, 59 GiB RAM, one 913 GB LVM volume
  mounted at `/` with ~744 GB free.
- Desired state is ArgoCD app-of-apps: `applications/applications.yml` points at the `applications` directory; each
  `<name>.yml` is a multi-source `Application` (pinned Helm chart + `$values` values file + a git `path` for plain
  manifests), with `prune`, `selfHeal` and `CreateNamespace=true`.
- **No monitoring exists.** No Prometheus, node-exporter, Alertmanager or Grafana pods; no `monitoring.coreos.com`
  CRDs; nothing listening on 9100/9090/3000. Observability today is `journalctl` and `kubectl logs`.
- `monitoring/` at the repository root is dead weight from an earlier manual attempt: `grafana_values.yml`,
  `loki_values.yml`, `alloy_values.yml`, `deploy.sh` (a `helm install` into namespace `grafana`) and their
  `*_deployment.log` files. Those logs show Grafana, Loki and Alloy **were** deployed by hand on 2025-03-30 and later
  removed: the namespace no longer exists and there are no Helm releases today. Nothing references the directory, it
  is not GitOps-managed, and it contradicts the ArgoCD setup.
- One StorageClass: `local-path` (`rancher.io/local-path`), `WaitForFirstConsumer`, **no volume expansion**. Measured
  on this cluster, every PVC reports `kubelet_volume_stats_capacity_bytes` = 9.80e11 — the whole LV, not the
  requested size. `local-path` enforces no per-PVC quota, so a "10 GiB PVC" bounds nothing and cannot be grown.

## Requirements

| ID  | Requirement                                                                                    |
| --- | ---------------------------------------------------------------------------------------------- |
| R1  | Alert on sustained host CPU, memory and disk/inode pressure, not on raw spikes                  |
| R2  | Deliver notifications to Discord, distinguishing firing from resolved                           |
| R3  | Detect "the machine is down", which no on-box evaluator can do (see below)                      |
| R4  | No credentials in this public repository, including in history                                  |
| R5  | Declarative and reviewable in a pull request                                                    |
| R6  | Footprint small relative to 59 GiB / 16 vCPU, and nothing needing its own upgrade babysitting   |

Metric history is deliberately *not* a requirement. v1 promoted it to one, and that single decision justified most
of the cost.

## The Key Constraint

Every self-hosted component in this design runs on the machine it watches. If the host loses power, the disk fills
until kubelet cannot write, or the OOM killer takes the monitoring pod, the alerting path dies with its subject: a
rule like `up{job="node-exporter"} == 0` cannot fire when the evaluator is itself the casualty.

"Machine down" therefore cannot be solved on this box. It needs either an evaluator off the box, or an inversion: the
monitor pings an external service and *that* service alerts when the pings stop. Once such an external service
exists, it is also a fine place to keep alert state — which is what collapses this design.

## Options Considered

### A. `kube-prometheus-stack` + Alertmanager → Discord (v1's recommendation)

Operator, Prometheus, Alertmanager, Grafana, node-exporter, kube-state-metrics, ~40 dashboards, CRDs.

- Rules as CRs in Git, mature grouping/inhibition in Alertmanager, 15 days of history in PromQL.
- What it costs beyond the stated goal: a second control plane (the operator) whose only job is to run one
  Prometheus; six always-on workloads (~2 GiB RAM, an unverified estimate); a Grafana login, Ingress and dashboard
  set to keep in sync; three Secrets (Discord webhook, dead-man's switch URL, Grafana admin); and a chart on a fast
  major-version cadence — `scripts/update_helm_versions.py` has **no major-version gate** (grep for `major` finds
  nothing), so it will open PRs crossing breaking majors unprompted.
- It also does not sync as written: upstream's README states the CRDs exceed the client-side apply annotation limit
  and require `syncOptions: [ServerSideApply=true]`, which the existing multi-source pattern does not set.
- And it still needs the external dead-man's switch for R3.

### B. Grafana Unified Alerting on top of the same stack

Drops the separate Alertmanager (`alertmanager.enabled: false`); Grafana's embedded one handles routing.

- Native **Discord** contact point, one pane of glass, rules provisionable from files.
- Provisioned rules and contact points are read-only in the UI, so changing a threshold means editing a file and
  restarting the pod. The "edit in the UI, forget the file" drift becomes "edit the file, wait for a rollout".
- Inherits A's operator, CRDs, footprint and version cadence. Grafana Cloud does not support file provisioning at
  all, so this does not compose with C.

### C. Grafana Cloud free tier (off-box evaluation)

Remote-write a curated metric subset to Grafana Cloud, alert there, notify Discord.

- Genuinely solves R3: evaluation is off the box, so `absent(up{...})` fires when the host stops writing.
- Free tier is 10k active series / 14 days. Measured here, kubelet's cAdvisor alone exposes **5,088** `container_*`
  series before apiserver, kube-state-metrics or node-exporter, so only a hand-curated subset fits.
- Introduces a third-party dependency and ships metrics off the machine.

### D. In-cluster CronJob + healthchecks.io (recommended)

One small pod every 5 minutes reads the host's `/proc` and `df`, then pings healthchecks.io: a plain ping when
healthy, `/fail` with a body naming what is over threshold when not. healthchecks.io holds the state, applies the
grace period, and posts to Discord.

- Satisfies R1, R2 and R3 with one check: pings stopping *is* the machine-down signal, evaluated off the box.
- Sustained-threshold semantics without stored state come from the kernel. PSI (`/proc/pressure/{cpu,memory,io}`,
  verified present on this kernel) exposes `avg300`, the last five minutes of stall time, and `/proc/meminfo`
  `MemAvailable` is already pressure-aware. Disk and inode percentages need no smoothing.
- Footprint: one short-lived pod per 5 minutes. No PVC, no CRDs, no UI, no Ingress.
- What it maintains: one plain-manifest Application, one shell script, one out-of-band Secret, one pinned image tag
  (the Helm updater tracks charts, not images, so about one bump a year), and one free external check.
- What it gives up: graphs, arbitrary PromQL, per-pod metrics, and history beyond the ping-body log (Hobbyist: 100
  log entries per check, roughly 8 hours at a 5-minute period).
- Weak spots, stated plainly: a value hovering at a threshold can flip every 5 minutes (PSI's `avg300` damps CPU and
  memory; disk ratios do not); when k3s itself is broken the alert says "down" without the reason; and the
  intelligence lives in a shell script rather than a query language.

### Comparison

|                     | A: kps + Alertmanager                                    | D: CronJob + healthchecks.io        |
| ------------------- | -------------------------------------------------------- | ----------------------------------- |
| Repo contents       | chart values, rules CRs, 3 Secrets, Ingress, dashboards   | one Application, one script, one Secret |
| Effort to build     | days                                                     | hours                               |
| Always-on footprint | 6 workloads + PVC                                        | one pod per 5 min                   |
| History             | 15 days, queryable                                       | ~8 h of ping bodies, no graphs      |
| Machine down (R3)   | only with an external Watchdog                           | built in                            |
| Things that rot     | chart majors, CRDs, Grafana, dashboards, 3 Secrets        | one image tag                       |
| Alerts are          | PromQL in Git                                            | shell thresholds in Git             |

## Recommendation

**Ship D.** It is the only option whose component count matches the stated goal, and the only one that solves R3 as a
side effect rather than as an additional subsystem.

After implementation the repository holds:

```
applications/host-health.yml          # Application: single git source, no Helm chart
applications/host-health/
  cronjob.yml                         # ConfigMap (script) + CronJob
  readme.md                           # thresholds, one-time setup, tuning notes
```

The CronJob runs `*/5`, `concurrencyPolicy: Forbid`, `activeDeadlineSeconds: 60`, history limits of 1, mounts `/` and
`/proc` read-only from the host, and injects the check URL from a Secret (`host-health-hc`) via `secretKeyRef`.

Sketch of the script — illustrative: the image's `df -P` support must be confirmed on the chosen base, and the
thresholds are starting points, not settled values.

```sh
P=/host/proc; msg=""
mt=$(awk '/^MemTotal:/{print $2}' "$P/meminfo"); ma=$(awk '/^MemAvailable:/{print $2}' "$P/meminfo")
avail=$((ma * 100 / mt));                     [ "$avail" -lt 10 ] && msg="${msg}memory: ${avail}% available\n"
cpu=$(awk '/^some/{split($4,a,"=");print int(a[2])}' "$P/pressure/cpu")
[ "$cpu" -ge 40 ] && msg="${msg}cpu: stalled ${cpu}% of last 5m\n"
mfull=$(awk '/^full/{split($4,a,"=");print int(a[2])}' "$P/pressure/memory")
[ "$mfull" -ge 5 ] && msg="${msg}memory: full stall ${mfull}% of last 5m\n"
for m in /host /host/boot; do
  used=$(df -P "$m" | awk 'NR==2{sub("%","",$5);print $5}')
  ino=$(df -Pi "$m" | awk 'NR==2{sub("%","",$5);print $5}')
  [ "$used" -ge 85 ] && msg="${msg}disk ${m#/host}: ${used}% used\n"
  [ "$ino" -ge 90 ] && msg="${msg}inodes ${m#/host}: ${ino}% used\n"
done
summary="mem_avail=${avail}% cpu_psi=${cpu} mem_psi=${mfull}"
if [ -n "$msg" ]; then url="$HC_URL/fail"; else url="$HC_URL"; fi
curl -fsS -m 10 --retry 2 --data-raw "${msg}${summary}" "$url" >/dev/null
```

Every ping carries the summary line, so the healthchecks.io log doubles as a coarse 8-hour trend, and the Discord
message includes the last ping body — the alert names the resource that tripped instead of just saying "down".

healthchecks.io specifics worth recording: it ships a Discord integration (posts through a Discord webhook) and an
email integration; the ping URL accepts `/fail` and `/<exitcode>` suffixes; and a check's *period + grace time* is
what turns missing pings into DOWN. Hobbyist is free but capped at 20 checks and 100 log entries per check. Check
UUIDs are secrets and belong in a Secret, not in Git — the same rule as the webhook URL.

### Phase 2, only if history turns out to matter

If a real "was it always like this?" question shows up, add the **plain `prometheus` chart** (31.0.2, appVersion
v3.16.0) instead of the operator stack:

- no CRDs, no operator; disable kube-state-metrics and pushgateway, both on by default;
- rules inline under `serverFiles` (`alerting_rules.yml`) so they are still reviewed in PRs;
- Alertmanager routing to Discord via `discord_configs.webhook_url_file`, mounted with `extraSecretMounts`;
- Prometheus UI over the existing `tailscale` IngressClass, and `retentionSize` set explicitly, because `local-path`
  will not bound the PVC for you;
- the same healthchecks.io check as the dead-man's switch.

That is one chart the existing updater can track, still no Grafana and no operator.

## Alert Rules

The v1 rule table is superseded. Thresholds below are calibrated to this machine (16 cores, 59 GiB, 913 GB volume)
and the semantics are chosen so each rule can actually fire.

| Signal in the ping body | Source                                 | Condition    | Sustained by                          |
| ----------------------- | -------------------------------------- | ------------ | ------------------------------------- |
| `memory available`      | `MemAvailable / MemTotal`              | < 10%        | pressure-aware value, sampled every 5 min |
| `memory full stall`     | `/proc/pressure/memory` `full avg300`  | ≥ 5%         | `avg300` = 5-minute average           |
| `cpu stall`             | `/proc/pressure/cpu` `some avg300`     | ≥ 40%        | `avg300` = 5-minute average           |
| `disk`                  | `df -P`                                | ≥ 85% used   | none needed                           |
| `inodes`                | `df -Pi`                               | ≥ 90% used   | none needed                           |
| machine down (implicit) | missing pings                          | 5 min period + 10 min grace | handled by healthchecks.io |

Corrections to v1's rules, kept because they were the substance of the review:

- `node_load1 > 2 * count(...)` can never match: it compares a labelled vector with an unlabelled one; it needs
  `scalar(count(...))`. Moot under D, which does not use PromQL.
- An `OomKill` rule with `for: 0m` pages "critical" when a container is killed at its own cgroup limit, which is
  normal, not host pressure. `/proc/vmstat`'s `oom_kill` counts both.
- Per-PVC capacity rules are meaningless here: `local-path` reports the whole LV, so a PVC rule and a root-disk rule
  are the same alert, and one full disk would have produced four notifications.
- `predict_linear` with no `for` duration flaps during an Immich import or an image pull; any such rule needs
  `for: 30m` and a free-space floor.
- CPU percentage from `node_cpu_seconds_total` needed a 15-minute `for` to avoid noise; PSI `avg300` gives the same
  damping with fewer moving parts.

## Handling Secrets

Two secrets exist in design D, and neither goes in Git:

- The healthchecks.io ping URL (which embeds the check UUID), created out of band:
  `kubectl -n host-health create secret generic host-health-hc --from-literal=url=https://hc-ping.com/<uuid>`.
  It is referenced with `secretKeyRef`, so ArgoCD never owns or prunes it.
- The Discord webhook lives inside healthchecks.io, so it never enters this cluster or this repository at all.

For comparison, under option A the same rule applies to the webhook (Alertmanager `webhook_url_file`) and the
dead-man's switch URL, and Grafana adds a third Secret (admin password).

## Reuse Assessment

- **Tailscale Ingress — reuse only in phase 2.** D has no UI to expose. Prometheus has no authentication of its own,
  so access control would be the tailnet ACLs, following the existing `pihole-web` / `headlamp` pattern.
- **Helm updater — untroubled.** It skips Applications without a chart, so D adds nothing to bump. In phase 2 it
  picks up the `prometheus` chart automatically. If option A were ever chosen, it needs a major-version gate first.
- **Hermes (the agent gateway on this host) — not as the monitor.** Its cron jobs run an agent turn per invocation:
  a 5-minute check means ~288 model calls a day, so monitoring would depend on a model provider, an API key and
  per-run latency. Jobs are configured through a CLI rather than GitOps, updates are unpinned, the Discord bot is
  offline during a gateway update, and it dies with the host — so it cannot satisfy R3 either.
- **Hermes as the responder — yes.** Point the healthchecks.io Discord message at a channel Hermes can read, so an
  alert can be followed by "investigate this". Do not give Hermes the ping URL; the monitor should stay dumb.

## Rollout

1. Create the healthchecks.io check (5-minute period, 10-minute grace), attach the Discord integration, create the
   Secret, and confirm a manual `curl` ping registers.
2. Add `applications/host-health.yml` + `applications/host-health/`, let ArgoCD sync, verify a clean ping, then verify
   a `/fail` ping by temporarily lowering one threshold.
3. Prove the machine-down path by suspending the CronJob for longer than period + grace and confirming DOWN arrives.
4. Delete `monitoring/` (values, `deploy.sh`, `*_deployment.log`) — a manual install path that contradicts GitOps, and
   that has already been applied by hand once and forgotten. Git history retains it.
5. Add the readme with thresholds, the one-time setup commands and how to tune.

Acceptance criteria:

- A healthy host pings every 5 minutes with no Discord traffic and a growing healthchecks.io log.
- Filling a scratch file past 85% on `/` produces a `/fail` ping and a Discord message naming the filesystem;
  deleting the file produces a resolve message with the outage duration.
- Suspending the CronJob produces a DOWN notification within period + grace.
- `git log -p` on the merged change contains no webhook URL, ping URL or password.

## Risks

- **The monitor cannot explain its own outage.** k3s broken means "down" without a cause. Accepted: the alternative
  is a second machine, which is out of scope.
- **Threshold flapping** on disk ratios near the boundary. Mitigation: tune from the ping log after two weeks and
  keep the grace period generous.
- **DNS dependency during an outage.** Pi-hole is the LAN resolver and runs in this cluster, so a notification to a
  phone on home Wi-Fi may be delayed by the very failure being reported. Mitigation: enable the free email
  integration on the same check as a second channel.
- **healthchecks.io becomes a dependency.** Hobbyist is free and capped at 20 checks; self-hosting it needs another
  machine, which is out of scope.
- **Visibility gap:** no graphs and ~8 hours of history. If that proves insufficient, phase 2 is a contained
  addition rather than a rewrite.

## Grafana Notification Integrations (for reference)

Answered while evaluating B and C, recorded because it shaped the decision: Grafana Alerting (OSS and Cloud alike)
ships a built-in **Discord** contact point — no plugin, no sidecar — plus Slack, Mattermost, Microsoft Teams, Google
Chat, Webex, Telegram, email/SMTP, PagerDuty, Opsgenie, AWS SNS, Jira, MQTT, Kafka REST proxy, generic webhook and
Alertmanager. IRM (on-call) is a separate product and does *not* list Discord as an escalation channel.

The integrations are not the problem; the problem is that obtaining them requires the whole Prometheus + Grafana
stack. Two constraints worth recording anyway: a contact point belongs to exactly one Alertmanager and does not
migrate between them, and destination URLs are "protected fields" that only Alerting admins can change.

## Open Questions

1. **Is any history required beyond "it fired"?** Recommended: no — start on D, revisit if a real question goes
   unanswered.
2. **Where does the check run: in-cluster CronJob or a host systemd timer?** Recommended: CronJob, because GitOps was
   an explicit requirement. A host timer would report *why* when k3s is broken, at the cost of living outside the repo.
3. **One check for all resources, or one per resource?** Recommended: one — separate checks multiply DOWN messages
   when the host dies, and the ping body already names the resource.
4. **Discord routing:** which channel, and does `critical` eventually need its own channel (a second check would be
   the mechanism)?
5. **Thresholds:** confirm the starting set (memory available < 10%, memory full-stall ≥ 5%, CPU stall ≥ 40%,
   disk ≥ 85%, inodes ≥ 90%) or adjust before the first deploy.
6. **Delete `monitoring/` in the implementation PR, or is Loki/Alloy intended to be revived?** Recommended: delete.

## References

- GNU/Linux PSI interface: <https://docs.kernel.org/accounting/psi.html>
- healthchecks.io ping API and grace semantics: <https://healthchecks.io/docs/>
- healthchecks.io pricing (Hobbyist: 20 checks, 100 log entries each): <https://healthchecks.io/pricing/>
- healthchecks.io Discord integration source:
  <https://github.com/healthchecks/healthchecks/tree/master/hc/integrations/discord>
- Grafana contact points, including the native Discord integration:
  <https://grafana.com/docs/grafana/latest/alerting/configure-notifications/manage-contact-points/>
- Grafana provisioning file format, and its absence in Grafana Cloud:
  <https://grafana.com/docs/grafana/latest/alerting/set-up/provision-alerting-resources/file-provisioning/>
- Prometheus community charts (`kube-prometheus-stack` 94.x, `prometheus` 31.0.2):
  <https://github.com/prometheus-community/helm-charts>
