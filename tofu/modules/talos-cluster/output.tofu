output "talos_client_configuration" {
  description = "talosctl client configuration (contains client cert/key)."
  value       = data.talos_client_configuration.this.talos_config
  sensitive   = true
}

output "machine_secrets" {
  description = "Talos machine secrets (cluster PKI)."
  value       = talos_machine_secrets.this.machine_secrets
  sensitive   = true
}

output "kubeconfig" {
  description = "Kubeconfig for the cluster (admin)."
  value       = talos_cluster_kubeconfig.this.kubeconfig_raw
  sensitive   = true
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint (VIP)."
  value       = local.cluster_endpoint
}

output "controlplane_ips" {
  description = "Control-plane node IPs."
  value       = local.controlplane_ips
}

output "node_ips" {
  description = "All node IPs."
  value       = local.node_ips
}
