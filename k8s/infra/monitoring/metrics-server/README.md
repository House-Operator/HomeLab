# metrics-server (Metrics API)

Serves `metrics.k8s.io`: `kubectl top nodes|pods` and HorizontalPodAutoscalers. Prometheus and Grafana do not need it
(kube-prometheus-stack reads the kubelets' cAdvisor itself); the Grafana dashboard **metrics-server** (folder Kubernetes) and
the alerts `MetricsServerDown`, `MetricsServerKubeletScrapeFailing`, `KubeletServingCertificateRequestPending` live in
`k8s/infra/monitoring/monitoring-config/manifests/`.

## Why there is no `--kubelet-insecure-tls`

Three parts work together; none of them is optional:

| Part | Where |
|---|---|
| The kubelets request a serving certificate signed by the cluster CA | Talos `KubeletConfig` `serverTLSBootstrap: true`, `tofu/modules/talos-cluster/machine-config/common.yaml.tftpl` |
| Something approves those requests (`kubernetes.io/kubelet-serving` CSRs) | `k8s/infra/controllers/kubelet-serving-cert-approver` |
| metrics-server verifies the kubelets against the cluster CA | this unit |

## Rollout order (first time)

1. Merge: Argo CD deploys the approver and metrics-server. Until the nodes rotate their certificates metrics-server logs
   `x509: certificate signed by unknown authority` per node, `kubectl top` shows `error: Metrics API not available` or
   lacks nodes, and the alert `MetricsServerKubeletScrapeFailing` fires after 30 minutes. Nothing else is affected.
2. Apply the Talos machine config (the `tofu-apply` workflow, owner-approved): each kubelet restarts, creates a CSR, the approver
   signs it within seconds. `kubectl get csr` shows `Approved,Issued` for every node.
3. Check: `kubectl top nodes`, Grafana "metrics-server" (all nodes read, requests ok 100%).

A kubelet keeps serving with its old self-signed certificate until its CSR is issued, so no step breaks a running node.
New or rebuilt nodes get their certificate the same way; there is no per-node step.

## Updates

Renovate bumps the chart (`application.yaml`) and the image digest (`values.yaml`) together on `renovate/metrics-server`.
