# prod cluster-wide settings.
# VERIFY version compatibility at build time:
#   - talosctl's supported Kubernetes matrix for the chosen Talos version
#   - latest stable Cilium
# (Renovate will also propose bumps.)

cluster = {
  name               = "prod"
  vip                = "10.10.4.10"                 # shared control-plane VIP (kube-vip/Talos VIP)
  endpoint           = "https://10.10.4.10:6443"    # k8s API endpoint (via VIP)
  vlan_id            = 4                             # VM NIC VLAN tag (IoT VLAN, per design)
  gateway            = "10.10.4.1"                   # MikroTik vlan4 gateway
  dns_servers        = ["10.10.6.6", "10.10.6.20"]   # internal resolvers (VLAN 6)

  talos_version      = "v1.14.7"                     # MUST match talosctl in .mise.toml + the image
  kubernetes_version = "v1.33.0"                     # TODO verify Talos<->k8s compatibility at build
  cilium_version     = "1.20.0"                      # TODO verify latest stable at build

  pod_cidr     = "10.244.0.0/16"
  service_cidr = "10.96.0.0/12"
}
