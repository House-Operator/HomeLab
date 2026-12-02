# Local state, encrypted at rest with OpenTofu native state encryption.
# The passphrase comes from TF_VAR_tf_state_passphrase (CI secret / local env),
# so the plaintext Talos PKI + kubeconfig never land on disk or in Git unencrypted.
# NOTE: terraform.tfstate* is also gitignored as defense-in-depth.
terraform {
  # Local backend. Path is left empty so it can be overridden at init time:
  #   - locally:  ./terraform.tfstate (default, gitignored)
  #   - in CI:    tofu init -backend-config="path=$TF_STATE_DIR/prod.tfstate"
  #               pointing at a persistent volume on the self-hosted runner.
  backend "local" {}

  encryption {
    key_provider "pbkdf2" "state" {
      passphrase = var.tf_state_passphrase
    }

    method "aes_gcm" "state" {
      keys = key_provider.pbkdf2.state
    }

    state {
      method = method.aes_gcm.state
    }

    plan {
      method = method.aes_gcm.state
    }
  }
}
