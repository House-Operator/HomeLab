{{/*
The object detector: "coral" (Google Coral USB Accelerator, needs the node that owns it) or
"nvidia" (TensorRT/ONNX on the GPU). Frigate cannot mix detector types for object detection, so
exactly one is active. Validated here so a typo fails `helm template` instead of the pod.
*/}}
{{- define "frigate.detector" -}}
{{- $detector := .Values.detector | default "coral" -}}
{{- if not (has $detector (list "coral" "nvidia")) -}}
{{- fail (printf "values.detector must be \"coral\" or \"nvidia\", got %q" $detector) -}}
{{- end -}}
{{- $detector -}}
{{- end -}}
