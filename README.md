# Kasten // Master Scheduler

PLEASE REVIEW AND MODIFY THE DEPLOYMENT FILES BEFORE INSTALLING, AS THEY ARE BUILT AGAINST MY LAB AND WILL NEED MODIFICATION

One place to see, plan and deploy Kasten K10 **PolicyPresets** across clusters.
FastAPI + SQLite backend, vanilla JS frontend in the kasten-flr-ui layout with Veeam branding (Veeam green, dark/light).
<img width="1600" height="1779" alt="preview" src="https://github.com/user-attachments/assets/239ecf6d-bedb-44db-80ff-d8ef205d0a53" />

## What it does

| # | Requirement | Where |
|---|---|---|
| 1 | Runs on a cluster as a web app | single container, `deploy/openshift/` |
| 2 | Persistence | SQLite on a RWO PVC: clusters (tokens Fernet-encrypted), master presets, deployments, run history, audit, settings |
| 3 | Reads current preset timing from all clusters | background collector (default every 120 s), parallel per cluster |
| 4 | Manual cluster + token entry | **Clusters** tab, with *Test connection* (reachability, list checks, RBAC `can-i`) |
| 5 | 24 h Gantt with overlaps | **Schedule** tab: windows, estimated runs for window-less presets, red hatching on overlaps, concurrency heat strip, *now* line |
| 6 | Create presets and deploy to any cluster | **+ New Preset**: per-cluster profile mapping, YAML preview, impact preview, confirm before deploy |
| 7 | Policies per preset | click any bar or row → detail view |
| 8 | Last execution + duration per policy | detail view: last start/end, last + median duration, 20-run sparkline against the window length, run history, backup vs export phase breakdown |
| 9 | Veeam look and feel | FLR CSS variables, fonts, orange accent, dark/light toggle |
| 10 | Runs on OpenShift, RKE2/K3s added manually | OpenShift registers itself via `LOCAL_CLUSTER_NAME` + its own SA; remote clusters use a token |
| 11 | PDF export | **Export PDF**: A4 landscape Gantt, summary table with window use, endpoint-load table, overlap table; follows the cluster filter, timezone and overlap scope on screen |

### Extras built in
- **Reschedule mode:** drag a window bar to move it, drag its orange edge to resize (5-minute snap). Overlaps and concurrency update live, nothing changes on a cluster until *Review & Apply* and its confirm step.
- **Quiet-slot finder:** suggests the three least-loaded start times for a given duration, scoped to the target clusters.
- **Window utilisation:** longest recent run ÷ window length, with warnings at a configurable threshold (default 80 %) and when runs exceed the window.
- **Overlap scope:** same cluster / same cluster + **shared target** (presets on different clusters exporting to the same S3 endpoint or VBR server, e.g. everything hitting `s3.kodu.uk` at 01:00) / all clusters. Weekly and monthly overlaps are flagged as *days* because they only collide on matching days.
- **External schedules:** use **+ External job** to add backups that Kasten doesn't run, such as VBR VMware/OVE jobs, Hyper-V, Veeam Agent desktops and servers, NAS, databases or M365. Each one has a category, a daily/weekly/monthly window, the endpoints it writes to (including copy-job targets), the source job and notes. They appear in their own *External schedules* group, count towards overlaps, endpoint load and quiet-slot suggestions, can be dragged in reschedule mode, and are included in the PDF. They are stored only in this app; nothing is pushed to VBR.
- **VBR repositories:** VBR location profiles are keyed as `VBR:<server>/<repoName>` (read from `spec.locationSpec.vbr.repoName`), and presets and policies are checked for both `profile` and `blockModeProfile` exports. Endpoint load shows one row per repository plus a *VBR server, all repos* total. In external jobs, use `VBR:192.168.1.153/Repo name`; a bare `192.168.1.153` counts against every repo on that server. The preset form has a per-cluster *VBR repo (block mode)* picker next to the export profile.
- **Standalone and CI/CD policies:** policies without a `presetRef` are shown individually, and a policy that uses a preset is shown only through that preset. `@onDemand` policies (typically triggered by CI/CD creating RunActions) have no schedule, so they are drawn dotted at the times they actually ran over the last 7 days (`observed_days` setting). They count towards overlaps and endpoint load.
- **Endpoint load:** one strip per backup target, showing how many schedules (Kasten and external) write to it at once, with peak, busy and contended time. S3 targets are matched by host, so `s3.kodu.uk`, `https://s3.kodu.uk:443/bucket` and Kasten's `S3:https://s3.kodu.uk` all count as one endpoint. VBR targets are matched per repository.
- **Preset library with drift detection:** masters are stored in the app and deployed with per-cluster profile names. Each deployment shows *in-sync / drift / missing*, the drifted fields, and a one-click re-sync. Existing presets can be imported.
- **Standalone policies** (scheduled without a preset) are shown too, because they compete for the same window. Toggle them off with *Non-preset policies*.
- **Run history retention** beyond Kasten's own action GC (default 90 days), so trends survive.
- **Audit log** of every change made through the app.
- **Timezone display:** UTC, browser-local or any fixed offset. Data stays in UTC.
- `DEMO_MODE=true` fakes three clusters, so you can try the UI without touching Kasten.

## Build & deploy

```bash
cd kasten-scheduler
docker build -t harbor.apps.openshift2.lab.home/kasten-scheduler/kasten-scheduler:latest . && \
docker push harbor.apps.openshift2.lab.home/kasten-scheduler/kasten-scheduler:latest
```

```bash
oc apply -f deploy/openshift/kasten-scheduler.yaml

oc -n kasten-scheduler create secret generic kasten-scheduler-secrets \
  --from-literal=ADMIN_PASSWORD='change-me' \
  --from-literal=APP_SECRET="$(openssl rand -base64 32)"

oc -n kasten-scheduler rollout restart deployment/kasten-scheduler
oc -n kasten-scheduler rollout status deployment/kasten-scheduler
```

Open `https://kasten-scheduler.apps.openshift2.lab.home` and log in as `admin`.
primary cluster appears automatically (in-cluster service account).

> Keep `APP_SECRET` stable: it encrypts the stored cluster tokens. If it changes, re-enter the tokens.
> Create the Harbor project `kasten-scheduler` first, or change the image path.

## Add secondary clusters

On each remote cluster:

```bash
kubectl apply -f deploy/remote-cluster/scheduler-rbac.yaml

kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}'; echo
kubectl -n kasten-io get secret kasten-scheduler-token -o jsonpath='{.data.token}' | base64 -d; echo
kubectl -n kasten-io get secret kasten-scheduler-token -o jsonpath='{.data.ca\.crt}' | base64 -d
```

Then go to **Clusters → + Add Cluster**, paste the API URL (`https://192.168.1.99:6443`, `https://192.168.1.105:6443`) and the token, and click *Test connection*. For a read-only cluster, remove the write verbs from the ClusterRole.

## Local preview

```bash
cd kasten-scheduler
python3 -m venv .venv && . .venv/bin/activate && pip install -r backend/requirements.txt
cd backend && DEMO_MODE=true DB_PATH=/tmp/ks.db COOKIE_SECURE=false uvicorn app.main:app --reload --port 8080
```

## How timing is derived

- **Windowed preset:** the bar is `spec.backup.backupWindow` start→end (wraps midnight).
- **No window:** bars start at each `subFrequency` hour/minute (default 00:00) and last for the longest recent run of the attached policies (or the configured estimate). They are drawn dashed because the length is an estimate.
- **Durations** come from RunActions labelled `k10.kasten.io/policyName` (`startTime` → `endTime`), so they include export time. The phase breakdown comes from Backup/ExportActions labelled `k10.kasten.io/runActionName`.
- **Edits** use a JSON merge-patch on the preset (`backupWindow`, `enableStaggering`; `subFrequency` hours/minutes are cleared because Kasten rejects them alongside a window). Deploys create the preset, or replace its spec when *Overwrite* is ticked. Presets referenced by policies can't be deleted from the app.

**Check on first run:** the app treats preset times as UTC. Compare one preset against the K10 dashboard. If yours are stored differently, it's a one-line change in `schedule.py`.

## Layout

```
backend/app/
  main.py         FastAPI routes + session auth
  service.py      all business logic (framework-free)
  collector.py    multi-cluster collection, snapshot, view builder
  schedule.py     pure maths: segments, overlaps, concurrency, fit, slot finder
  kasten.py       async K8s/Kasten client (httpx, per-cluster TLS/CA)
  presets.py      validation, per-cluster spec rendering, drift diff
  pdf_report.py   reportlab report
  db.py           SQLite + Fernet
  demo.py         DEMO_MODE data
frontend/         index.html, login.html, app.js, style.css
deploy/openshift/ namespace, SA, RBAC, PVC, deployment, service, route
deploy/remote-cluster/ SA + token + least-privilege ClusterRole
```
