# gather-bootstrap-credentials (TEMPORARY)

One-shot helper that reads every credential the cold-start tool (`hack/bootstrap`, not merged yet: branch `feat/homelab-bootstrap`)
needs from the **live cluster** and writes them straight into its GPG-encrypted input file.
Delete this directory once the encrypted file is stored offline.

## Run it (on your machine, with `kubectl` access to the cluster)

```sh
# 1. Dry run: prints WHICH fields were found and where — names only, never values
python3 -I hack/gather-bootstrap-credentials/gather.py --check

# 2. Write the encrypted file (choose a local, non-synced path)
python3 -I hack/gather-bootstrap-credentials/gather.py -o ~/dr/secrets.yaml.gpg \
  --runner-vmid 120 --runner-ip 10.10.6.30/24 --runner-gateway 10.10.6.1 \
  --runner-dns 10.10.6.1 --runner-template local:vztmpl/<debian-template>.tar.zst
```

Needs `kubectl`, `gpg` and `ssh-keygen` on PATH. `KUBECONFIG` is honoured (default
`~/.kube/homelab-prod.yaml` if it exists, like `scripts/dr-bundle.sh`). It shows the kube context and
asks before reading. Omitted `--runner-*` flags are asked for interactively.

## Where each value comes from

| Input field | Source |
|---|---|
| `proxmox.host`, `proxmox.ssh_private_key`, `proxmox.api_token` | Vault KV `house-operator/proxmox/hp` (`host`, `ssh_private_key`, `provider_api_token`) |
| `tofu.state_passphrase` | `house-operator/tofu` |
| `r2.*` | `house-operator/r2` |
| `restic.password` | `house-operator/restic` |
| `github.app.*` | `house-operator/github-app`; falls back to the live `argocd/repo-homelab` Secret |
| `proxmox.ssh_host_fingerprint` | your `~/.ssh/known_hosts` (or `--ssh-host-fingerprint`) — never the network, so the pin is a real pin |
| `runner.*` | flags / prompts (not stored in the cluster) |

Vault is read by `kubectl exec` into `vault-0` with the root token from the `vault-init` Secret.

## What it will not do

- print a secret value, write a plaintext file, or put a secret on any command line (the Vault token
  goes over stdin, the GPG passphrase over a pipe; every message is scrubbed; no tracebacks);
- overwrite an existing file, or write under OneDrive/iCloud/Dropbox;
- change anything in the cluster (it only reads).

The result is round-trip checked (decrypt + compare) and, if `homelab_bootstrap` is importable
(`uv sync --all-packages` from the bootstrap PR), validated against the tool's real schema.
