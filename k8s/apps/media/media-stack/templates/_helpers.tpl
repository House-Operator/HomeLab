{{/* Pod-level settings shared by every pod. Called with the root context (pinned to the node that holds the media volume) or with
     (dict "ctx" . "app" "seerr"): an app listed in `placement.offGpu` has no node selector and no GPU toleration, so it runs on a worker
     (the control plane and the GPU node are tainted). A test pins that no pod in that list mounts the media volume. */}}
{{- define "media-stack.podSpec" -}}
{{- $root := . }}
{{- $free := false }}
{{- if hasKey . "ctx" }}{{ $root = .ctx }}{{ $free = has .app $root.Values.placement.offGpu }}{{ end }}
{{- if not $free }}
nodeSelector:
  {{- toYaml $root.Values.placement.nodeSelector | nindent 2 }}
tolerations:
  {{- toYaml $root.Values.placement.tolerations | nindent 2 }}
{{- end }}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ $root.Values.identity.uid }}
  runAsGroup: {{ $root.Values.identity.gid }}
  fsGroup: {{ $root.Values.identity.gid }}
  # Never chown the whole multi-TB volume at every mount.
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile:
    type: RuntimeDefault
{{- end }}

{{/* Container-level hardening. */}}
{{- define "media-stack.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end }}

{{/* The media volume: whole claim, no subPath, same path everywhere. */}}
{{- define "media-stack.volume" -}}
- name: data
  persistentVolumeClaim:
    claimName: {{ .Values.media.claimName }}
{{- end }}
{{- define "media-stack.volumeMount" -}}
- name: data
  mountPath: {{ .Values.media.mountPath }}
{{- end }}
{{/* Same mount for consumers that only read the library (Jellyfin). */}}
{{- define "media-stack.volumeMountReadOnly" -}}
- name: data
  mountPath: {{ .Values.media.mountPath }}
  readOnly: true
{{- end }}

{{/*
s6-overlay (linuxserver images) refuses to run as uid 1000 when /run belongs to root. A root initContainer with ONLY
CAP_CHOWN (allowed by PodSecurity baseline) hands the (empty, in-memory) /run to the app identity; the app container
itself stays non-root, read-only, capability-free.
*/}}
{{- define "media-stack.chownRunInit" -}}
- name: chown-run
  image: {{ .Values.image.repository }}:{{ .Values.image.tag }}
  command: ["chown", "{{ .Values.identity.uid }}:{{ .Values.identity.gid }}", "/run"]
  securityContext:
    runAsUser: 0
    runAsGroup: 0
    runAsNonRoot: false
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: ["ALL"]
      add: ["CHOWN"]
  resources:
    requests:
      cpu: 5m
      memory: 8Mi
    limits:
      memory: 32Mi
  volumeMounts:
    - name: run
      mountPath: /run
{{- end }}

{{/*
Prometheus exporter sidecar of an *arr app (exportarr): reads the app's API over localhost with the API key of the sealed secret and
serves /metrics on the `metrics` port. Arguments: dict "root" $ "name" <exportarr subcommand> "port" <app port> "keyName" <key in arr-api-keys>.
*/}}
{{- define "media-stack.exporter" -}}
{{- $e := .root.Values.metrics.exportarr }}
- name: exporter
  image: {{ $e.image.repository }}:{{ $e.image.tag }}
  args: [{{ .name }}]
  securityContext:
    {{- include "media-stack.containerSecurity" .root | nindent 4 }}
  env:
    - name: PORT
      value: {{ $e.port | quote }}
    - name: URL
      value: http://127.0.0.1:{{ .port }}
    - name: APIKEY
      valueFrom:
        secretKeyRef:
          name: arr-api-keys
          key: {{ .keyName }}
    # queue, missing / cut-off items, indexer statistics (a few more API calls per scrape)
    - name: ENABLE_ADDITIONAL_METRICS
      value: "true"
  ports:
    - name: metrics
      containerPort: {{ $e.port }}
  readinessProbe:
    tcpSocket: {port: metrics}
    periodSeconds: 10
  resources:
    {{- toYaml $e.resources | nindent 4 }}
{{- end }}

{{/* Every app whose metrics Prometheus scrapes: pod label `app` -> port. One ServiceMonitor and one NetworkPolicy per entry. */}}
{{- define "media-stack.metricsTargets" -}}
{{- $m := .Values.metrics }}
{{- $targets := dict "bazarr" $m.exportarr.port "jellyfin" .Values.jellyfin.port "qbittorrent-exporter" $m.qbittorrent.port }}
{{- range $name, $_ := .Values.arr }}{{- $_ := set $targets $name $m.exportarr.port }}{{- end }}
{{- toJson $targets }}
{{- end }}
