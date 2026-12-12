{{/* Pod-level settings shared by every pod that mounts the media volume. */}}
{{- define "media-stack.podSpec" -}}
nodeSelector:
  {{- toYaml .Values.placement.nodeSelector | nindent 2 }}
tolerations:
  {{- toYaml .Values.placement.tolerations | nindent 2 }}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .Values.identity.uid }}
  runAsGroup: {{ .Values.identity.gid }}
  fsGroup: {{ .Values.identity.gid }}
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
