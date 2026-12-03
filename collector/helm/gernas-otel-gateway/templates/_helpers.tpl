{{/*
Common helpers for the GERNAS OTel gateway chart.
*/}}

{{- define "gernas-otel-gateway.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gernas-otel-gateway.fullname" -}}
{{- .Values.nameOverride | default "otel-gateway" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gernas-otel-gateway.namespace" -}}
{{- .Values.namespaceOverride | default .Release.Namespace -}}
{{- end -}}

{{- define "gernas-otel-gateway.labels" -}}
app: {{ include "gernas-otel-gateway.fullname" . }}
app.kubernetes.io/name: {{ include "gernas-otel-gateway.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: gernas
app.kubernetes.io/managed-by: {{ .Release.Service }}
gernas.bankfab.com/managed-by: telemetry
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "gernas-otel-gateway.selectorLabels" -}}
app.kubernetes.io/name: {{ include "gernas-otel-gateway.fullname" . }}
app.kubernetes.io/component: gateway
{{- end -}}
{{/* Secret holding OPIK_API_KEY: IT's existing secret, or the one this chart creates. */}}
{{- define "gernas-otel-gateway.opikSecretName" -}}
{{- .Values.opik.existingSecret | default (printf "%s-secrets" (include "gernas-otel-gateway.fullname" .)) -}}
{{- end -}}
