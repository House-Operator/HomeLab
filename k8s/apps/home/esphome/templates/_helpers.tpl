{{/*
File names of the ESPHome device configs in esphome/ (JSON list, sorted). secrets.yaml is not a device: it ships
as the SealedSecret `esphome-secrets`. The device YAMLs stay untouched; only their transport is a ConfigMap each.
*/}}
{{- define "esphome.devices" -}}
{{- $devices := list -}}
{{- range $path, $_ := .Files.Glob "esphome/*.yaml" -}}
{{- if ne (base $path) "secrets.yaml" -}}
{{- $devices = append $devices (base $path) -}}
{{- end -}}
{{- end -}}
{{- toJson $devices -}}
{{- end -}}
