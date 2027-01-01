#!/usr/bin/env python3
"""Mirror the Pi-hole local DNS records (*.lan) into Cloudflare Gateway DNS "Override" rules.

Purpose: when both Pi-holes are down the router sends all DNS to the Cloudflare Gateway resolver
(172.64.36.1). These rules let that resolver still answer the local names with the private IPs.

One rule per target IP, named "<PREFIX><ip>", traffic `dns.fqdn in {"a.lan" "b.lan"}`,
action override -> [ip]. Only rules whose name starts with PREFIX are ever changed or deleted.

Secrets (one file each in SECRETS_DIR, default /secrets; the mounted SealedSecret): CF_API_TOKEN, CF_ACCOUNT_ID,
              PIHOLE_PASSWORD, PIHOLE_URL (e.g. http://<pihole-ip>)
Env (plain) : DOMAIN_SUFFIX (.lan), DRY_RUN (true), RULE_PREFIX ("homelab-lan "), PRECEDENCE_BASE (5000),
              MIN_RECORDS (5), CF_API_BASE (https://api.cloudflare.com/client/v4), SECRETS_DIR (/secrets)
DRY_RUN=true only prints what would change. Nothing secret is ever printed.
"""
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

E = os.environ
SUFFIX = E.get("DOMAIN_SUFFIX", ".lan").lower()
DRY = E.get("DRY_RUN", "true").lower() != "false"
PREFIX = E.get("RULE_PREFIX", "homelab-lan ")
BASE_PREC = int(E.get("PRECEDENCE_BASE", "5000"))
MIN_RECORDS = int(E.get("MIN_RECORDS", "5"))
CF = E.get("CF_API_BASE", "https://api.cloudflare.com/client/v4").rstrip("/")


SECRETS = pathlib.Path(E.get("SECRETS_DIR", "/secrets"))


def secret(name):
    """Value of one key of the mounted SealedSecret (a file named after the key)."""
    try:
        v = (SECRETS / name).read_text().strip()
    except OSError as e:
        sys.exit(f"ERROR: cannot read secret {name} from {SECRETS}: {e.strerror}")
    if not v:
        sys.exit(f"ERROR: secret {name} is empty")
    return v


TOKEN, ACCOUNT, PH_PW = secret("CF_API_TOKEN"), secret("CF_ACCOUNT_ID"), secret("PIHOLE_PASSWORD")
PIHOLE = secret("PIHOLE_URL").rstrip("/")


def call(method, url, headers=None, body=None):
    data = None if body is None else json.dumps(body).encode()
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:600]
        sys.exit(f"ERROR: {method} {url.split('?')[0]} -> HTTP {e.code}: {raw}")
    except urllib.error.URLError as e:
        sys.exit(f"ERROR: {method} {url.split('?')[0]} -> {e.reason}")


def cf(method, path, body=None):
    res = call(method, f"{CF}/accounts/{ACCOUNT}{path}", {"Authorization": f"Bearer {TOKEN}"}, body)
    if res.get("success") is False:
        msgs = "; ".join(f"{x.get('code')}: {x.get('message')}" for x in res.get("errors", []))
        sys.exit(f"ERROR: Cloudflare {method} {path}: {msgs}")
    return res


def pihole_records():
    auth = call("POST", f"{PIHOLE}/api/auth", body={"password": PH_PW})
    sid = (auth.get("session") or {}).get("sid")
    if not sid:
        sys.exit("ERROR: Pi-hole login failed")
    h = {"sid": sid}
    try:
        hosts = call("GET", f"{PIHOLE}/api/config/dns/hosts", h)["config"]["dns"]["hosts"]
        cnames = call("GET", f"{PIHOLE}/api/config/dns/cnameRecords", h)["config"]["dns"]["cnameRecords"]
    finally:
        try:
            call("DELETE", f"{PIHOLE}/api/auth", h)
        except SystemExit:
            # call() exits on any HTTP/network error. A failed logout must not fail the run (the records are already
            # read and the Pi-hole session expires on its own), and its message is not printed: it contains the URL.
            print("warning: Pi-hole logout failed (ignored)")
    name_ip = {}
    for line in hosts:  # "10.10.6.6 pi.lan"
        parts = line.split()
        if len(parts) < 2 or ":" in parts[0]:
            continue
        for n in parts[1:]:
            name_ip[n.lower().rstrip(".")] = parts[0]
    for line in cnames:  # "alias,target[,ttl]"
        parts = [p.strip().lower().rstrip(".") for p in line.split(",")]
        if len(parts) >= 2 and parts[1] in name_ip:
            name_ip.setdefault(parts[0], name_ip[parts[1]])
        elif len(parts) >= 2:
            print(f"skip CNAME {parts[0]} -> {parts[1]} (target not a local host record)")
    return {n: ip for n, ip in name_ip.items() if n.endswith(SUFFIX)}


def main():
    recs = pihole_records()
    print(f"Pi-hole: {len(recs)} records ending in {SUFFIX}")
    if len(recs) < MIN_RECORDS:
        sys.exit(f"ERROR: only {len(recs)} records (< MIN_RECORDS={MIN_RECORDS}); refusing to change Cloudflare")
    by_ip = {}
    for n, ip in recs.items():
        by_ip.setdefault(ip, []).append(n)
    want = {}
    for i, ip in enumerate(sorted(by_ip, key=lambda s: tuple(int(x) for x in s.split(".")))):
        names = " ".join(f'"{n}"' for n in sorted(by_ip[ip]))
        want[PREFIX + ip] = {"traffic": f"dns.fqdn in {{{names}}}", "ip": ip, "prec": BASE_PREC + i}

    have = {}
    for r in cf("GET", "/gateway/rules").get("result") or []:
        if r.get("name", "").startswith(PREFIX):
            have[r["name"]] = r

    changes = 0
    for name, w in want.items():
        body = {"name": name, "description": "managed by cf-gateway-dns-sync (k8s); do not edit",
                "enabled": True, "action": "override", "filters": ["dns"], "traffic": w["traffic"],
                "rule_settings": {"override_ips": [w["ip"]]}}
        cur = have.get(name)
        if cur is None:
            changes += 1
            print(f"CREATE {name}: {w['traffic']}")
            if not DRY:
                cf("POST", "/gateway/rules", {**body, "precedence": w["prec"]})
        else:
            same = (cur.get("traffic") == w["traffic"] and cur.get("enabled") is True
                    and cur.get("action") == "override"
                    and (cur.get("rule_settings") or {}).get("override_ips") == [w["ip"]])
            if not same:
                changes += 1
                print(f"UPDATE {name}: {w['traffic']}")
                if not DRY:
                    cf("PUT", f"/gateway/rules/{cur['id']}", {**body, "precedence": cur.get("precedence", w["prec"])})
    for name, cur in have.items():
        if name not in want:
            changes += 1
            print(f"DELETE {name}")
            if not DRY:
                cf("DELETE", f"/gateway/rules/{cur['id']}")
    mode = "DRY RUN (nothing written)" if DRY else "applied"
    print(f"done: {len(want)} wanted rules, {changes} change(s), {mode}")


if __name__ == "__main__":
    main()
