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
