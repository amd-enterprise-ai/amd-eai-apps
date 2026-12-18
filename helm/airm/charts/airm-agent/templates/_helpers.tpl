{{/*
Copyright © Advanced Micro Devices, Inc., or its affiliates.

SPDX-License-Identifier: MIT
*/}}

{{- define "airm-agent.serviceAccountName" -}}
{{ .Release.Name }}-agent-sa
{{- end -}}

{{- define "airm-agent.projectRoleName" -}}
{{ .Release.Name }}-agent-project
{{- end -}}

{{/*
The pre-upgrade drain cannot use the agent's ServiceAccount. A first sync runs the hook before
that account exists, so the hook creates this one at a lower weight and deletes it with the hook.
*/}}
{{- define "airm-agent.upgradeDrainName" -}}
{{ .Release.Name }}-agent-upgrade-drain
{{- end -}}

{{/*
JSON list of the ServiceAccounts the agent binds inside every project namespace: the agent
itself, then any configured in airm.agent.projectGrants. A --reuse-values upgrade replays
values that predate projectGrants, so an absent key falls back to the chart's AIWB and AI Gateway
discovery defaults rather than to no grants, which would cut both off from every project namespace.
*/}}
{{- define "airm-agent.projectGrants" -}}
{{- $self := dict "serviceAccount" (include "airm-agent.serviceAccountName" .) "namespace" .Release.Namespace "clusterRole" (include "airm-agent.projectRoleName" .) "own" "true" -}}
{{- $selfBinding := printf "%s-%s-%s" $self.clusterRole $self.namespace $self.serviceAccount -}}
{{- if gt (len $selfBinding) 253 -}}
{{- fail (printf "the agent's own project grant produces RoleBinding name %s, which exceeds the 253-character Kubernetes object-name limit" $selfBinding) -}}
{{- end -}}
{{- $grants := list (dict "serviceAccount" "aiwb" "namespace" "aiwb" "clusterRole" "aiwb-project") (dict "serviceAccount" "ai-gateway-discovery-sa" "namespace" "envoy-ai-gateway-system" "clusterRole" "ai-gateway-discovery-project") -}}
{{- if hasKey .Values.airm.agent "projectGrants" -}}
{{- $configured := .Values.airm.agent.projectGrants -}}
{{- if not (kindIs "slice" $configured) -}}
{{- fail "airm.agent.projectGrants must be a list of grants; remove the setting to keep the default AIWB grant" -}}
{{- end -}}
{{- range $configured -}}
{{- $account := .serviceAccount | toString -}}
{{- $namespace := .namespace | toString -}}
{{- $role := .clusterRole | toString -}}
{{- $binding := printf "%s-%s-%s" $role $namespace $account -}}
{{- /* A ServiceAccount and a ClusterRole are DNS subdomains, so dots are valid. A namespace is one DNS label. */ -}}
{{- $label := "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" -}}
{{- $subdomain := "^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$" -}}
{{- if or (gt (len $account) 253) (not (regexMatch $subdomain $account)) (gt (len $namespace) 63) (not (regexMatch $label $namespace)) (gt (len $role) 253) (not (regexMatch $subdomain $role)) (gt (len $binding) 253) -}}
{{- fail (printf "airm.agent.projectGrants entry %q is invalid: serviceAccount and clusterRole must be DNS subdomains, namespace a DNS label, and %s must be at most 253 characters" $binding $binding) -}}
{{- end -}}
{{- end -}}
{{- $grants = $configured -}}
{{- end -}}
{{- concat (list $self) $grants | toJson -}}
{{- end -}}

{{- define "airm-agent.admissionPolicyEnabled" -}}
{{- dig "admissionPolicy" "enabled" true .Values.airm.agent -}}
{{- end -}}

{{/*
Pod Security level for project namespaces. A --reuse-values upgrade replays values that predate
the setting, so an absent key falls back to baseline rather than to no enforcement.
*/}}
{{- define "airm-agent.podSecurityEnforce" -}}
{{- $level := dig "podSecurity" "enforce" "baseline" .Values.airm.agent | toString -}}
{{- if not (has $level (list "" "privileged" "baseline" "restricted")) -}}
{{- fail (printf "airm.agent.podSecurity.enforce must be privileged, baseline, restricted or \"\", got %q" $level) -}}
{{- end -}}
{{- $level -}}
{{- end -}}
