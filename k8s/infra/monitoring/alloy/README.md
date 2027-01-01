# Alloy — log shipper

One Alloy pod per node tails the pod logs (Kubernetes API) and pushes them to Loki (`../loki`). Read them in Grafana:
dashboard **Logs > Logs** (or Explore > Loki).

## MikroTik syslog

The router sends syslog to `10.10.4.65` (Service `alloy-syslog`, Cilium LB-IPAM, UDP 514 -> Alloy 5514, TCP 514 -> Alloy 5515). Logs arrive with the
labels `source="mikrotik"`, `host` (router identity) and `severity`. Read them in Grafana: dashboard **Logs > MikroTik logs**.

RouterOS (`bsd-syslog=yes` makes the message RFC 3164, which is what Alloy parses):

```
/system logging action add name=loki target=remote remote=10.10.4.65 remote-port=514 remote-protocol=udp bsd-syslog=yes syslog-time-format=iso8601 syslog-facility=local0
/system logging add action=loki topics=info
/system logging add action=loki topics=warning
/system logging add action=loki topics=error
/system logging add action=loki topics=critical
# firewall / DHCP / wireless, only if you log them (noisy): /system logging add action=loki topics=firewall
```

Check: `/log print follow where topics~"system"`, then in Grafana `{source="mikrotik"}`. `remote-protocol=tcp` works on RouterOS 7
if you prefer it (then no message is lost when Alloy restarts).
