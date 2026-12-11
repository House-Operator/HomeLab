# prod cluster-wide settings.
# Versions verified at build time (2026-12-02):
#   - Talos v1.14.7 = latest stable (2026-11-24); supports the chosen k8s 1.33.
#   - Cilium 1.20.5 = latest stable (2026-11-17).
# (Renovate proposes patch/minor bumps of talos_version together with talosctl in .mise.toml, and of
# kubernetes_version. Merging one starts the cluster-upgrade workflow, which rolls the live nodes
# after approval; see docs/ci.md.)

cluster = {
  name        = "prod"
  vip         = "10.10.4.16"                # shared control-plane VIP (kube-vip/Talos VIP)
  endpoint    = "https://10.10.4.16:6443"   # k8s API endpoint (via VIP)
  vlan_id     = 4                           # VM NIC VLAN tag (IoT VLAN, per design)
  gateway     = "10.10.4.1"                 # MikroTik vlan4 gateway
  dns_servers = ["10.10.6.6", "10.10.6.20"] # internal resolvers (VLAN 6)

  # renovate: datasource=github-releases depName=siderolabs/talos
  talos_version = "v1.14.8" # latest stable (2026-11-24); matches talosctl in .mise.toml + the image
  # renovate: datasource=github-releases depName=kubernetes/kubernetes
  kubernetes_version = "v1.37.4" # ONE minor per upgrade (v1.33 -> 1.34 -> 1.35 ...); Renovate proposes each next minor; Talos 1.14 supports up to 1.37
  # A comment line (not a blank one) ends the alignment group: `tofu fmt` then never realigns the
  # lines around a version that Renovate rewrites, whatever its length (v1.36.8 vs v1.35.12).
  cilium_version = "1.20.5" # latest stable (2026-11-17); installed in the bootstrap phase, not by tofu

  pod_cidr     = "10.244.0.0/16"
  service_cidr = "10.96.0.0/12"

  # Kubernetes OIDC via authentik (public at https://auth.ogizhelev.com, served through Cloudflare with a
  # publicly-valid cert -> trusted via system roots, no CA pem). The issuer is authentik's PER-APPLICATION one and
  # must match the token's `iss` EXACTLY, trailing slash included. Rendered into the control-plane
  # KubeAuthenticationConfig so the generated config matches the live apiserver (change it together with
  # scripts/apply-apiserver-oidc.sh; tofu-apply is manual, so merging this alone changes nothing).
  oidc_issuer    = "https://auth.ogizhelev.com/application/o/kubernetes/"
  oidc_client_id = "kubernetes"
}
