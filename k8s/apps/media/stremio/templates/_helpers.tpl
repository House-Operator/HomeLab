{{/* The Torrentio manifest URL: its configuration is the path segment (key=value|key=value) before /manifest.json. */}}
{{- define "stremio.torrentioUrl" -}}
{{- $t := .Values.addons.torrentio -}}
{{- $opts := list (printf "providers=%s" (join "," $t.providers)) -}}
{{- if $t.languages }}{{ $opts = append $opts (printf "language=%s" (join "," $t.languages)) }}{{ end -}}
{{- $opts = append $opts (printf "sort=%s" $t.sort) -}}
{{- if $t.qualityFilter }}{{ $opts = append $opts (printf "qualityfilter=%s" (join "," $t.qualityFilter)) }}{{ end -}}
{{- $opts = append $opts (printf "limit=%v" $t.limit) -}}
{{- printf "%s/%s/manifest.json" ($t.url | trimSuffix "/") (join "|" $opts) -}}
{{- end }}

{{/* Pod template of the bootstrap (hook Job and CronJob share it). Called with (dict "root" . "soft" bool): the PostSync hook is "soft", it
     reports a problem in its log but never fails the Argo CD sync (the CronJob, which does fail, shows it and retries). */}}
{{- define "stremio.bootstrapPod" -}}
{{- $root := .root -}}
restartPolicy: Never
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: 65534
  runAsGroup: 65534
  seccompProfile:
    type: RuntimeDefault
containers:
  - name: bootstrap
    image: {{ $root.Values.bootstrap.image.repository }}:{{ $root.Values.bootstrap.image.tag }}
    command: ["python", "-I", "/scripts/stremio_bootstrap.py"]
    securityContext:
      allowPrivilegeEscalation: false
      readOnlyRootFilesystem: true
      capabilities:
        drop: ["ALL"]
    env:
      - name: BOOTSTRAP_CONFIG
        value: /scripts/bootstrap.json
      - name: PYTHONDONTWRITEBYTECODE
        value: "1"
      {{- if .soft }}
      - name: BOOTSTRAP_SOFT
        value: "1"
      {{- end }}
      # The Stremio account (scripts/seal-stremio-account.py). Absent = the addons are not managed, the server part still runs.
      {{- range $name := list "STREMIO_EMAIL" "STREMIO_PASSWORD" }}
      - name: {{ $name }}
        valueFrom:
          secretKeyRef:
            name: stremio-account
            key: {{ $name }}
            optional: true
      {{- end }}
    resources:
      requests:
        cpu: 10m
        memory: 32Mi
      limits:
        memory: 128Mi
    volumeMounts:
      - name: scripts
        mountPath: /scripts
        readOnly: true
volumes:
  - name: scripts
    configMap:
      name: stremio-bootstrap
{{- end }}
