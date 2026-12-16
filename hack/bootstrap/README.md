# house-operator (`homelab-bootstrap` package)

Operator-run cold start of the HomeLab: **empty Proxmox → gh-runner → cluster → Argo CD → Vault**.
It replaces the former `bootstrap` workflow and `scripts/dr-cold-start.sh`.

It runs on **your machine** (needs network access to Proxmox, and to VLAN 4 for the cluster
phases) and is **idempotent**: every step observes the real system first and only acts on a
difference, so a second run on a finished lab changes nothing (`--plan` shows exactly that).

## Setup

```sh
mise install                          # tofu, kubectl, helm, restic, … (pinned in .mise.toml)
brew install gnupg openssh openssl      # macOS (apt on Linux) — or let the tool offer to run it for you (asks y/N first)
uv sync --locked --all-packages
# mise-pinned tools only reach PATH if mise is activated in your shell (`eval "$(mise activate zsh)"` in ~/.zshrc);
# otherwise prefix commands with `mise exec --`, e.g. `mise exec -- uv run --package homelab-bootstrap house-operator run …`
```

## Install the command (`house-operator`) and tab completion

```sh
cd ~/HomeLab                                   # your MAIN checkout (the tool deploys what this checkout is)
uv tool install --editable hack/bootstrap      # puts `house-operator` in ~/.local/bin, works from any directory
uv tool update-shell                           # once, only if ~/.local/bin is not on your PATH
house-operator -h
```

Editable means a `git pull` is enough, the code is read from the checkout. After a pull that changes
the dependencies (`hack/bootstrap/pyproject.toml`), run the install line again with `--reinstall`.
`uv run --package homelab-bootstrap house-operator …` from the repo keeps working without installing.
The old name `homelab-bootstrap` is a deprecated alias of the same command.

Tab completion (subcommands, `--phase` names, files; zsh, bash and fish), enabled once:

```sh
# zsh: fast start-up, a completion file (compinit must run after fpath is set)
mkdir -p ~/.zfunc && house-operator completion zsh > ~/.zfunc/_house-operator
#   in ~/.zshrc, BEFORE `compinit`:  fpath=(~/.zfunc $fpath)  and  autoload -Uz compinit && compinit
# or, simpler but starts Python at every new shell (~0.2 s), in ~/.zshrc after compinit:
eval "$(house-operator completion zsh)"
# bash:  eval "$(house-operator completion bash)"      (in ~/.bashrc)
# fish:  house-operator completion fish | source        (in ~/.config/fish/config.fish)
```

## The input file

One GPG-encrypted YAML (symmetric, AES256) holding only what **cannot** come from the R2 backups:
R2 + restic credentials, the tofu state passphrase, Proxmox SSH access (key + **pinned host-key
fingerprint**), the GitHub App, and the gh-runner's container settings (`runner.*`: VMID, one entry per NIC — `dhcp` or static, optional VLAN tag/firewall — template, sizes). Everything else is pulled
from R2: the sealed-secrets key, the Vault raft snapshot (which carries the whole KV), the tofu
state and the zigbee2mqtt/mosquitto data.

```sh
uv run --package homelab-bootstrap house-operator secrets init secrets.yaml.gpg   # ask + encrypt
uv run --package homelab-bootstrap house-operator secrets validate secrets.yaml.gpg
```

No plaintext copy is ever written. Keep an offline backup of the `.gpg` file; the passphrase is the
only thing you must remember. The schema is `src/homelab_bootstrap/inputs.py` (unknown fields are
rejected). Optional: `proxmox.api_token` (an existing `tofu@pve!provider=…`; on an empty host the
tool creates it), `proxmox.gpu` (defaults from `docs/host-prep.md`), `vault.kv_fallback` (only used
if R2 has no raft snapshot).

## Running

```sh
uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg --plan   # observe only
uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg          # everything
uv run --package homelab-bootstrap house-operator run secrets.yaml.gpg --phase platform --phase vault
```

`run` only ever deploys `origin/main`: it fetches first, asks before leaving another branch (`main` is
then fast-forwarded), refuses a `main` with unpushed commits or edited tracked files, and stops once
after updating so the new version of the tool is used. It then takes the shared R2 lock (waiting up to
5 minutes for a backup, an apply or a cluster-upgrade) for the whole run; `--plan` takes none.

| Phase | What it does |
|---|---|
| `preflight` | tools, Proxmox reachable, both restic repos open with the given password, GitHub App can mint a token |
| `proxmox` | `TofuProvisioner` role/user/ACL/token, PCI mapping (GPU) + USB mapping (Coral; the port is detected from sysfs; `proxmox.usb`) + the udev rule/service that keeps it on the Coral's current id (`hack/host/coral-usb-mapping`), LXC template. **Guided** (exact commands, waits, re-checks): VLAN-aware bridge, IOMMU/vfio + reboot, ZFS ARC |
| `runner` | gh-runner LXC (create / converge by VMID), packages incl. Docker, runner binary (digest-verified), root-owned job-started hook, org registration, systemd service |
| `infrastructure` | take the R2 state lock (`state_store.py`, shared with CI) → tofu state from R2 → `plan -detailed-exitcode` → `apply` only if needed → push the state back to R2 (refused, and saved aside, if R2 changed meanwhile) and mirror it to the runner → release the lock |
| `platform` | Gateway CRDs, Cilium, Argo CD (versions read from their Applications), repo credentials, **sealed-secrets key from restic before the root app**, project + root |
| `vault` | fresh Vault → init → restore latest `vault-raft` snapshot (asks first) → unseal with the snapshot's keys; no snapshot → guided fresh start from `vault.kv_fallback` |
| `appdata` | zigbee2mqtt / mosquitto data from `restic-apps`, only into empty volumes, before z2m starts |
| `verify` | nodes Ready, Vault unsealed, runner online at GitHub |

## Getting a kubeconfig for kubectl

```sh
house-operator kubeconfig secrets.yaml.gpg
export KUBECONFIG=~/.kube/homelab-prod.yaml      # the command prints this for you
kubectl get nodes
```

It reads the admin kubeconfig from the tofu state in R2 (the state is encrypted; the passphrase is in
the input file), **under the HomeLab lock** so it never reads while an apply is replacing it, checks
that it is a real kubeconfig, and saves it with mode 0600 (atomic write, the directory 0700;
`--output` changes the path). It refuses a symlink, a directory and cloud-synced folders as the
target, needs no Proxmox access and no Proxmox credentials, and shreds its state copy afterwards.
A child process cannot set your shell's `KUBECONFIG`, so the tool prints the `export` line to run.
Run it again after every `tofu apply` that replaces the kubeconfig (the cluster-upgrade workflow's
apply does): the old client certificate is replaced by a new one.

Destructive actions are never part of a plain run: recreating the Proxmox API token needs
`--allow-destructive proxmox-token` **and** an interactive yes. A token that exists without its
secret in the input file stops the run instead of being silently rotated.

## How credentials are kept out of everything

- Secrets are `SecretStr`; they reach child processes only via **stdin, inherited pipes or the
  per-call environment — never argv** (`proc.py`; tests assert it for the cluster, Vault, runner-registration and Proxmox-token paths). Children get an
  allow-listed environment, so `AWS_*`, `VAULT_*`, `KUBECONFIG`, `SSH_AUTH_SOCK` are not inherited.
- The GPG passphrase and the SSH key travel over a pipe (`--passphrase-fd`, `ssh-add -`); the key
  lives only in a private, throw-away `ssh-agent`.
- The Proxmox host key is **pinned** to `ssh_host_fingerprint` (no trust-on-first-use).
- Every log line, error message and exception passes through the redactor (`redact.py`), which
  also masks IPv4/MAC addresses; no tracebacks are printed. Operator instructions keep addresses
  (they must be copy-pasteable) but still mask secrets.
- The work dir (`~/.homelab-bootstrap`, 0700, refused inside OneDrive/iCloud/Dropbox) holds only
  the tofu copy and the 0600 kubeconfig, shredded at exit; core dumps are disabled.

## Known limits

- The GitHub App needs the organisation permission *Self-hosted runners: Read and write* for
  automatic registration; otherwise the tool asks for a one-time registration token (hidden).
- If a run dies between `vault operator init` and the snapshot restore, the new keys exist only in
  memory and are lost; the tool then explains how to reset Vault's PVCs.
- The Talos etcd snapshot is deliberately not restored (Argo CD rebuilds the workloads).
- CI no longer needs a `TF_STATE_DIR` repository variable: it pulls the state from R2 into a per-job directory.
