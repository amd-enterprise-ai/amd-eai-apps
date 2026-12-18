{{/*
Copyright © Advanced Micro Devices, Inc., or its affiliates.

SPDX-License-Identifier: MIT
*/}}

{{/*
Expand the name of the chart.
*/}}
{{- define "aiwb.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "aiwb.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "aiwb.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "aiwb.labels" -}}
helm.sh/chart: {{ include "aiwb.chart" . }}
{{ include "aiwb.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "aiwb.selectorLabels" -}}
app.kubernetes.io/name: {{ include "aiwb.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "aiwb.serviceAccountName" -}}
{{- default (include "aiwb.fullname" .) .Values.rbac.serviceAccountName }}
{{- end }}

{{/*
ClusterRole holding AIWB's write and Secret access, bound only inside project namespaces.
*/}}
{{- define "aiwb.projectRoleName" -}}
{{- include "aiwb.fullname" . }}-project
{{- end }}

{{/*
Construct the keycloak public URL.
Use .Values.keycloak.publicUrl if specified, otherwise construct from appDomain.
*/}}
{{- define "aiwb.keycloakPublicUrl" -}}
{{- if .Values.keycloak.publicUrl -}}
{{ .Values.keycloak.publicUrl }}
{{- else -}}
https://{{ .Values.gateway.keycloak.prefixValue }}.{{ .Values.appDomain }}
{{- end -}}
{{- end -}}

{{/*
The OIDC values. An empty oidc value derives from the keycloak block.
*/}}
{{- define "aiwb.oidcIssuer" -}}
{{- if .Values.oidc.issuer -}}
{{ .Values.oidc.issuer | trimSuffix "/" }}
{{- else -}}
{{ include "aiwb.keycloakPublicUrl" . }}/realms/{{ .Values.keycloak.realm }}
{{- end -}}
{{- end -}}

{{- define "aiwb.oidcInternalUrl" -}}
{{- if .Values.oidc.internalUrl -}}
{{ .Values.oidc.internalUrl | trimSuffix "/" }}
{{- else if .Values.oidc.issuer -}}
{{ .Values.oidc.issuer | trimSuffix "/" }}
{{- else -}}
{{ .Values.keycloak.internalUrl }}/realms/{{ .Values.keycloak.realm }}
{{- end -}}
{{- end -}}

{{- define "aiwb.oidcClientId" -}}
{{ .Values.oidc.clientId | default .Values.keycloak.clientId }}
{{- end -}}

{{- define "aiwb.oidcSecretName" -}}
{{ .Values.oidc.secretName | default .Values.keycloak.secretName }}
{{- end -}}

{{- define "aiwb.oidcJwksUrl" -}}
{{- if .Values.oidc.jwksUrl -}}
{{ .Values.oidc.jwksUrl }}
{{- else if or .Values.oidc.issuer .Values.oidc.internalUrl -}}
{{ required "oidc.jwksUrl is required when oidc.issuer or oidc.internalUrl is set" .Values.oidc.jwksUrl }}
{{- else -}}
{{ include "aiwb.oidcInternalUrl" . }}/protocol/openid-connect/certs
{{- end -}}
{{- end -}}

{{/*
oidc.adminGroups rendered as a JSON list. JSON keeps a name that contains a comma, such as an LDAP
distinguished name, as one group; a comma-joined value would split it into broader groups.
*/}}
{{- define "aiwb.oidcAdminGroups" -}}
{{- $groups := .Values.oidc.adminGroups -}}
{{- if $groups -}}
{{- if not (kindIs "slice" $groups) -}}
{{- fail "oidc.adminGroups must be a list of group names" -}}
{{- end -}}
{{- range $groups -}}
{{- if not (kindIs "string" .) -}}
{{- fail (printf "oidc.adminGroups entries must be group names, got %v" .) -}}
{{- else if eq . "" -}}
{{- fail "oidc.adminGroups entries must not be empty" -}}
{{- end -}}
{{- end -}}
{{- $_ := required "oidc.audience is required when oidc.adminGroups is set" .Values.oidc.audience -}}
{{ toJson $groups }}
{{- end -}}
{{- end -}}

{{/*
Construct the AIRM UI URL for cross-app navigation.
Use .Values.airmAppUrl if specified, otherwise construct from appDomain.
*/}}
{{- define "aiwb.airmAppUrl" -}}
{{- if .Values.airmAppUrl -}}
{{ .Values.airmAppUrl }}
{{- else -}}
https://{{ .Values.gateway.airm.prefixValue }}.{{ .Values.appDomain }}
{{- end -}}
{{- end -}}

{{/*
Whether API-key management is on: the install-time switch AND a key store to back it.
openBao.enabled predates apiKeysManagement.enabled and stays honoured, so turning either
off disables management for the UI and the API alike. Renders "true" or "false".
*/}}
{{- define "aiwb.apiKeysManagementEnabled" -}}
{{- and .Values.apiKeysManagement.enabled .Values.openBao.enabled -}}
{{- end -}}

{{/*
A whole, positive number of seconds from .value, or .default when the key is absent (a
--reuse-values upgrade replays values that predate it). Anything else fails the render: sprig's
int turns "90s" into 0 and default treats an explicit 0 as unset, and either would silently
defeat the timeout ordering these values exist for.
*/}}
{{- define "aiwb.wholeSeconds" -}}
{{- if kindIs "invalid" .value -}}
{{- .default -}}
{{- else if regexMatch "^[1-9][0-9]*$" (toString .value) -}}
{{- .value | int -}}
{{- else -}}
{{- fail (printf "%s must be a whole, positive number of seconds such as %d, got %v" .name .default .value) -}}
{{- end -}}
{{- end -}}

{{/*
Seconds the API keeps an idle HTTP connection open, and seconds the gateway keeps an idle
upstream connection to the API.
*/}}
{{- define "aiwb.apiKeepAliveSeconds" -}}
{{- include "aiwb.wholeSeconds" (dict "value" .Values.backend.keepAliveTimeoutSeconds "default" 75 "name" "backend.keepAliveTimeoutSeconds") -}}
{{- end -}}

{{- define "aiwb.apiUpstreamIdleSeconds" -}}
{{- include "aiwb.wholeSeconds" (dict "value" .Values.gateway.api.upstreamIdleTimeoutSeconds "default" 60 "name" "gateway.api.upstreamIdleTimeoutSeconds") -}}
{{- end -}}

{{/*
Whether the experimental blueprints are turned on: "true" or "false". The API env var and the
permissions the API gets for blueprints both read this, so a value such as the string "false"
cannot switch one on and leave the other off. Stored values from a release without the setting
read as off.
*/}}
{{- define "aiwb.blueprintsEnabled" -}}
{{- if eq (toString ((.Values.blueprintsExperimental | default dict).enabled | default false)) "true" -}}true{{- else -}}false{{- end -}}
{{- end -}}
