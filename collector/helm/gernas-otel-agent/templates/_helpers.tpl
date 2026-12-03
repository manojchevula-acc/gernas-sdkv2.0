{{/*
Common helpers for the GERNAS OTel node agent chart.
*/}}

{{- define "gernas-otel-agent.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gernas-otel-agent.fullname" -}}
{{- .Values.nameOverride | default "otel-agent" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gernas-otel-agent.namespace" -}}
{{- .Values.namespaceOverride | default .Release.Namespace -}}
{{- end -}}

{{- define "gernas-otel-agent.labels" -}}
app: {{ include "gernas-otel-agent.fullname" . }}
app.kubernetes.io/name: {{ include "gernas-otel-agent.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: gernas
app.kubernetes.io/managed-by: {{ .Release.Service }}
gernas.bankfab.com/managed-by: telemetry
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "gernas-otel-agent.selectorLabels" -}}
app.kubernetes.io/name: {{ include "gernas-otel-agent.fullname" . }}
app.kubernetes.io/component: agent
{{- end -}}

{{/* Name of the secret holding the APIM subscription key. */}}
{{- define "gernas-otel-agent.secretName" -}}
{{- .Values.apim.existingSecret | default (printf "%s-secrets" (include "gernas-otel-agent.fullname" .)) -}}
{{- end -}}
