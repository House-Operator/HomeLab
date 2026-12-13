# kubelet-serving-cert-approver

Kubernetes never approves `kubernetes.io/kubelet-serving` certificate requests by itself. Since the Talos nodes ask for their
kubelet serving certificate (`KubeletConfig.serverTLSBootstrap`, `tofu/modules/talos-cluster/machine-config/common.yaml.tftpl`),
this controller approves them - but only requests of the node itself whose names and addresses match that Node
(`github.com/alex1989hu/kubelet-serving-cert-approver`, manifests unchanged from its `standalone-install.yaml`, image pinned).
It lets metrics-server (`k8s/infra/monitoring/metrics-server`) verify the kubelets' TLS certificates.

Check: `kubectl get csr` (every request `Approved,Issued`), `kubectl -n kubelet-serving-cert-approver logs deploy/kubelet-serving-cert-approver`.
Alert `KubeletServingCertificateRequestPending` fires when a request stays unapproved for 30 minutes.
Kubelets re-request when their certificate nears expiry; if the approver is down meanwhile, the old certificate keeps working until it expires.
