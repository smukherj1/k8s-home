# Monitoring and Alerting

This document describes the plan for monitoring and alerting on the home lab machine and the K3s cluster that runs on
it. The goal is the simplest and cheapest setup that still sends an alert when the machine itself goes down.

## Current State

The [`monitoring/`](../monitoring) directory has Grafana, Loki and Alloy. They were installed by hand with Helm through
`monitoring/deploy.sh` and run in the `grafana` namespace.

- They collect **logs only**. Alloy ships pod logs to Loki.
- They collect no metrics and send no alerts.
- ArgoCD does not manage them, unlike the apps in [`applications/`](../applications).

## Recommended Setup

This setup uses kube-prometheus-stack, ntfy.sh and healthchecks.io. All three are free.

### 1. kube-prometheus-stack

Deploy the [kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack)
Helm chart as an ArgoCD Application under `applications/`, like the other apps. This one chart provides:

- **node-exporter** for the machine itself: CPU, memory, disk filling up, filesystem errors, network, and temperatures
  if hwmon exposes them.
- **kube-state-metrics** for the cluster: pods stuck crashing or Pending, failed jobs, PVCs filling up.
- **Prometheus** with about 100 ready-made alert rules, for example `NodeFilesystemAlmostOutOfSpace`,
  `KubePodCrashLooping` and `NodeMemoryHighUtilization`.
- **Alertmanager** to send the alerts out.
- **Grafana** with ready-made node and cluster dashboards. Either turn this one off and add Prometheus as a data source
  to the existing Grafana, or drop the standalone Grafana and keep this one.

Settings for a single node:

- Cap Prometheus storage at around 10 GB with `retention: 15d` and `retentionSize: 10GB`. The whole stack should fit in
  roughly 1–1.5 GB of RAM.
- Turn off the `kubeControllerManager`, `kubeScheduler`, `kubeProxy` and `kubeEtcd` scrapes. K3s bundles these
  components into one process, so with the default settings they show up as permanently "down" and fire false alerts.

### 2. ntfy.sh for Notifications

Point an Alertmanager webhook receiver at [ntfy.sh](https://ntfy.sh). Alerts then arrive as push notifications on a
phone through the ntfy app. It's free and needs no account.

Choose a hard-to-guess topic name, because anyone who knows the name can read it.

Telegram, Discord or email receivers would also work, but ntfy needs the least setup.

### 3. healthchecks.io as a Dead Man's Switch

If the machine loses power or the network goes down, the alerting goes down with it and no alert is sent. An outside
check covers this case.

kube-prometheus-stack has a `Watchdog` alert that is always firing. Route it to a [healthchecks.io](https://healthchecks.io)
ping URL, and set Alertmanager's `repeat_interval` for that route to a few minutes. When the pings stop, healthchecks.io
sends a notification by email, ntfy or Telegram. The free tier allows 20 checks.

### Cost

$0. Everything runs on the existing machine except two free external services.

## Alternative: Grafana Cloud Free Tier

Alloy already runs in the cluster, so it could send metrics and logs to
[Grafana Cloud](https://grafana.com/pricing/) instead.

The free tier includes:

- 10k active metric series
- 50 GB of logs
- 14 days of retention
- Alerting that runs off the machine, which covers the machine-down case without healthchecks.io

Benefits:

- Almost nothing to run locally. Loki and its MinIO could be removed.

Drawbacks:

- The default Kubernetes monitoring chart can go over the 10k-series limit unless it is trimmed.
- The monitoring data is stored with a third party.

## Optional Extras

- **[smartctl-exporter](https://github.com/prometheus-community/smartctl_exporter)** warns before a disk fails. This
  matters most for data such as the Immich photo library.
- **[Uptime Kuma](https://github.com/louislam/uptime-kuma)**, or a simple HTTP check in healthchecks.io, reports whether
  specific apps such as Jellyfin or Immich are reachable.
