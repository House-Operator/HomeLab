"""Workflow wiring that only fails at run time on the self-hosted runner."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CA = "ci/internal-ca.crt"


def test_a_sparse_checkout_keeps_the_internal_ca_when_the_workflow_hands_it_to_node() -> None:
    """NODE_EXTRA_CA_CERTS pointing at a file a sparse checkout left out is only a runner warning, then Vault TLS fails."""
    checked = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.y*ml")):
        text = path.read_text()
        if CA not in text:
            continue
        workflow = yaml.safe_load(text)
        for name, job in workflow["jobs"].items():
            for step in job.get("steps", []):
                sparse = str(step.get("with", {}).get("sparse-checkout", ""))
                if str(step.get("uses", "")).startswith("actions/checkout") and sparse:
                    checked += 1
                    assert "ci" in sparse.split(), f"{path.name}:{name}: sparse-checkout {sparse!r} drops {CA}"
    assert checked >= 2, "expected the enqueue and renovate workflows to be covered"
