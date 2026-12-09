# k8s/ conventions — one directory per app

Every Argo CD app ("unit") lives in exactly one directory, at a fixed depth:

```
k8s/<tier>/<category>/<unit>/        tier = apps | infra
├── application.yaml                 Argo CD Application, metadata.name == <unit>
├── application-<x>.yaml             optional family member, metadata.name == <unit>-<x>
├── values.yaml / values-<x>.yaml    Helm values (referenced via $values/…)
├── manifests/                       raw manifests for application.yaml (incl. SealedSecrets, HTTPRoutes)
├── manifests-<x>/                   raw manifests for application-<x>.yaml
├── README.md                        optional runbook
└── Chart.yaml, templates/, …        only for a local Helm chart (frigate) — then no manifests/
```

Examples: `infra/network/external-dns/` holds `external-dns` + `external-dns-{crd,pihole,config}`;
`apps/home/zigbee2mqtt/` holds `application.yaml` + `manifests/`.

`k8s/clusters/prod/root.yaml` (applied by hand, not self-managed) syncs
`clusters/prod/project.yaml` and every `apps/*/*/application*.yaml` / `infra/*/*/application*.yaml`.
The k3d tooling (`hack/k3d/src/k3d_ci/repository.py`) lists the same set for CI; `hack/lint/conventions.py` (the `conventions`
job in `pr-validate`) enforces everything below.

Shared, non-synced templates live in `k8s/_shared/` (e.g. the `ghcr-pull` seal command).

## Add an app

1. `mkdir -p k8s/<tier>/<category>/<unit>/manifests`
2. `application.yaml` — copy a sibling's. Required:
   - `metadata.name: <unit>`, `namespace: argocd`, `spec.project: homelab`
   - `finalizers: [resources-finalizer.argocd.argoproj.io]`
   - annotations `argocd.argoproj.io/sync-wave: "<n>"` and
     `argocd.argoproj.io/sync-options: Prune=false,Delete=false` (root may never prune or
     cascade-delete an app — see *Remove an app*)
   - HomeLab sources use `targetRevision: main` and only paths inside the unit
     (`k8s/…/<unit>/manifests`, `$values/k8s/…/<unit>/values.yaml`)
   - external charts: `targetRevision` is a **release version**, never a branch
3. Images — always `tag@sha256:<digest>` (Renovate keeps both in step):
   - raw manifests: `image: registry/repo:1.2.3@sha256:…` (fully qualified)
   - Helm values: a `# renovate:` comment directly above the pinned field, in one of the
     formats in `.github/renovate.json5` (F1 `tag: "1.2.3@sha256:…"` is the default)
4. Can't run in the k3d PR replica? Annotate `k3d-validate.homelab/expect: degraded|skip`.
5. Open a PR — `pr-validate` (incl. `conventions`), `security` and `k3d ArgoCD sync` must pass;
   once merged, the GitHub webhook makes Argo sync immediately.

## Registry pull secret of the own apps

`bulsatcom` and `lpr-management` (private GHCR images) get their `ghcr-pull` Secret from the **chart**:
`values.yaml` → `sealedImagePullSecrets.ghcr-pull: "<strict-scope ciphertext>"` (charts ≥ bulsatcom-k8s
v1.0.4 / FrigateLPRManagement.v2 v0.2.1 render the SealedSecret in their own namespace), listed under
`imagePullSecrets`. Strict ciphertext is bound to `<namespace>/ghcr-pull`, so each unit has its own value.
Re-seal / rotate the PAT with `scripts/seal-ghcr-pull.sh` (stdin only, never on disk or argv). Other
namespaces keep the cluster-wide template in `k8s/_shared/`.

## Updates (Renovate)

One PR per unit: a chart bump and every image bump of that unit land together on
`renovate/<unit>`. You approve it; auto-merge + the merge queue do the rest.

## Remove an app

Child Applications carry `Prune=false,Delete=false`, so deleting the files only orphans the
Application. Delete the unit directory, merge, then deliberately:
`argocd app delete <unit> --cascade` (or `kubectl -n argocd delete application <unit>`).
