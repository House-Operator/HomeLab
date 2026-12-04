module "talos" {
  source = "../../modules/talos-cluster"

  talos_nodes       = var.talos_nodes
  cluster           = var.cluster
  proxmox           = var.proxmox
  proxmox_api_token = var.proxmox_api_token

  # CA that signs the Dex (OIDC issuer) TLS cert. Present for this existing
  # cluster so the generated control-plane config matches the live apiserver;
  # absent on a fresh build (OIDC then applied post-bootstrap).
  oidc_ca_pem = fileexists("${path.module}/dex-internal-ca.crt") ? file("${path.module}/dex-internal-ca.crt") : ""
}

# Write the kubeconfig + talosconfig to local files for bootstrap/debugging.
# Both are gitignored. In CI these are consumed from the module outputs directly.
resource "local_sensitive_file" "kubeconfig" {
  content         = module.talos.kubeconfig
  filename        = "${path.module}/kubeconfig"
  file_permission = "0600"
}

resource "local_sensitive_file" "talosconfig" {
  content         = module.talos.talos_client_configuration
  filename        = "${path.module}/talosconfig"
  file_permission = "0600"
}

output "cluster_endpoint" {
  value     = module.talos.cluster_endpoint
  sensitive = true
}

output "controlplane_ips" {
  value     = module.talos.controlplane_ips
  sensitive = true
}

output "node_ips" {
  value     = module.talos.node_ips
  sensitive = true
}

# Consumed by the bootstrap workflow (tofu output -raw) so it can talk to the
# cluster without the files on disk. Both contain credentials -> sensitive.
output "kubeconfig" {
  value     = module.talos.kubeconfig
  sensitive = true
}

output "talosconfig" {
  value     = module.talos.talos_client_configuration
  sensitive = true
}
