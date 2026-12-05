module "talos" {
  source = "../../modules/talos-cluster"

  talos_nodes       = var.talos_nodes
  cluster           = var.cluster
  proxmox           = var.proxmox
  proxmox_api_token = var.proxmox_api_token

  # Dex (OIDC issuer) is public via Cloudflare with a publicly-valid cert, so
  # the apiserver trusts it via system roots — no CA pem needed.
  oidc_ca_pem = ""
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
