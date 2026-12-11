"""Every CLI flag the oauth2-proxy Deployment passes must exist in the pinned image (an unknown flag = crash loop)."""

from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPLOYMENT = HERE.parents[2] / "k8s/apps/auth/oauth2-proxy/templates/deployment.yaml"
VALID = {
    line.strip()
    for line in (HERE / "oauth2_proxy_flags.txt").read_text().splitlines()
    if line.strip() and not line.startswith("#")
}


def test_deployment_only_uses_flags_the_image_knows() -> None:
    used = re.findall(r"^\s+- --([a-z0-9-]+)", DEPLOYMENT.read_text(), re.M)
    assert used, "no flags found - did the template change shape?"
    unknown = sorted(set(used) - VALID)
    assert not unknown, f"unknown oauth2-proxy flag(s): {unknown}"


def test_the_two_flags_that_broke_the_rollout_stay_out() -> None:
    assert "pass-access-token" not in VALID
    assert "pass-user-headers" not in VALID
