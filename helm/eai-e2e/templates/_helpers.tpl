# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

{{/*
Construct the keycloak public URL.
Use .Values.keycloak.publicUrl if specified, otherwise construct from known values.
*/}}
{{- define "eai-e2e.keycloakPublicUrl" -}}
{{- if .Values.keycloak.publicUrl -}}
{{ .Values.keycloak.publicUrl }}
{{- else -}}
https://{{ .Values.kgateway.keycloak.prefixValue }}.{{ .Values.appDomain }}
{{- end -}}
{{- end -}}

{{/*
Identity the e2e runner authenticates to the API server as.
*/}}
{{- define "eai-e2e.username" -}}
{{- .Values.e2eUsername | default (printf "devuser@%s" .Values.appDomain) | trim -}}
{{- end -}}

{{/*
Non-administrator identity the RBAC suites authenticate as.

Produces the account the RBAC suites look for: the local part of the e2e identity
replaced with "teammember", as in testing/libraries/TeamMemberCredentials.py.

The two agree on every well-formed identity. This is deliberately the stricter of the
two on malformed ones: the library takes the segment after the FIRST "@" and accepts
inputs like "a@b@c" or "@example.com", where this refuses to guess. Being stricter is
safe in the one direction that matters — anything this renders, the library resolves
identically — and such an identity is a typo far more often than an intention, so
naming it here beats provisioning an account whose only symptom is the suites skipping.

The identity is trimmed because callers use this via `include ... | quote`; stray
whitespace would survive into the env var and produce an account no one can log in as.
*/}}
{{- define "eai-e2e.teamMemberUsername" -}}
{{- if hasKey .Values.teamMember "username" -}}
{{- fail "teamMember.username is unsupported: the RBAC suites derive the account from e2eUsername" -}}
{{- end -}}
{{/*
Require exactly local@domain rather than picking a segment out of whatever is given.
TeamMemberCredentials._resolve_username takes the segment after the FIRST "@", so on a
multi-"@" identity any other choice here provisions an account the suites never look
up — they would skip while provisioning reported success. Failing the render keeps the
two derivations from disagreeing silently.
*/}}
{{- $identity := include "eai-e2e.username" . | trim -}}
{{- $identityParts := splitList "@" $identity -}}
{{- if or (ne (len $identityParts) 2) (not (first $identityParts)) (not (last $identityParts)) -}}
{{- fail (printf "cannot derive a team member username from %q: it must look like local@domain" $identity) -}}
{{- end -}}
{{- printf "teammember@%s" (last $identityParts) -}}
{{- end -}}

{{/*
Pod template for the team-member provisioning Job.

Kept as its own template so the Job name can be derived from a digest of exactly what
gets applied. A Job's pod template is immutable and this chart is deployed with
`helm template | kubectl apply`, so anything that changes here must change the Job name
too — hashing the rendered result is what keeps those two in step without a hand-listed
set of inputs that can fall behind.
*/}}
{{- define "eai-e2e.teamMemberPodTemplate" -}}
metadata:
  labels:
    {{- include "eai-e2e.labels" . | nindent 4 }}
spec:
  restartPolicy: Never
  # The provisioner talks only to Keycloak, so it carries no Kubernetes token.
  automountServiceAccountToken: false
  {{- with .Values.teamMember.imagePullSecrets }}
  # The image is public, so this only buys registry rate-limit headroom. The secret is
  # created by whoever provisions the namespace, not by this chart, so it is a value:
  # set it empty on a cluster that has no such secret.
  imagePullSecrets:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  containers:
    - name: provision
      image: {{ printf "%s:%s" .Values.teamMember.image.repository .Values.teamMember.image.tag | quote }}
      imagePullPolicy: {{ .Values.teamMember.image.pullPolicy }}
      command: ["python3", "/scripts/provision-team-member.py"]
      env:
        - name: KEYCLOAK_URL
          value: {{ .Values.keycloak.internalUrl | quote }}
        - name: KEYCLOAK_REALM
          value: {{ .Values.keycloak.realm | quote }}
        - name: KEYCLOAK_ADMIN_CLIENT_ID
          valueFrom:
            secretKeyRef:
              name: {{ .Values.teamMember.adminClientSecret.name }}
              key: {{ .Values.teamMember.adminClientSecret.clientIdKey }}
        - name: KEYCLOAK_ADMIN_CLIENT_SECRET
          valueFrom:
            secretKeyRef:
              name: {{ .Values.teamMember.adminClientSecret.name }}
              key: {{ .Values.teamMember.adminClientSecret.clientSecretKey }}
        - name: TEAM_MEMBER_USERNAME
          value: {{ include "eai-e2e.teamMemberUsername" . | quote }}
        # The suites derive the team member's password from the e2e identity's when no
        # override is set, so both accounts must share this secret.
        - name: TEAM_MEMBER_PASSWORD
          valueFrom:
            secretKeyRef:
              name: {{ .Values.teamMember.userCredentialsSecret.name }}
              key: {{ .Values.teamMember.userCredentialsSecret.passwordKey }}
        - name: TEAM_MEMBER_FIRST_NAME
          value: {{ .Values.teamMember.firstName | quote }}
        - name: TEAM_MEMBER_LAST_NAME
          value: {{ .Values.teamMember.lastName | quote }}
      volumeMounts:
        - name: provisioner
          mountPath: /scripts
          readOnly: true
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        allowPrivilegeEscalation: false
        seccompProfile:
          type: RuntimeDefault
        capabilities:
          drop:
            - ALL
  volumes:
    - name: provisioner
      configMap:
        name: e2e-team-member-provisioner
{{- end -}}

{{/*
Standard labels.
*/}}
{{- define "eai-e2e.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/*
RoleBinding for one of the CI runner's Roles. Each Role carries its own suffix so that two
supported namespace values naming the same namespace yield two Roles rather than one
overwriting the other. Call as (list $ "<suffix>" "<namespace>").
*/}}
{{- define "eai-e2e.ciRunnerRoleBinding" -}}
{{- $root := index . 0 -}}
{{- $suffix := index . 1 -}}
{{- $namespace := index . 2 -}}
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: {{ printf "%s-%s" $root.Values.ciRunner.name $suffix }}
  namespace: {{ $namespace | quote }}
  labels:
    {{- include "eai-e2e.labels" $root | nindent 4 }}
    e2e.silogen.ai/ci-runner: "true"
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: {{ printf "%s-%s" $root.Values.ciRunner.name $suffix }}
subjects:
  - kind: ServiceAccount
    name: {{ $root.Values.ciRunner.name }}
    namespace: e2e-test-runner
{{- end -}}


{{/*
CEL: the workload is exactly the team-member provisioner this chart renders. The provisioner holds the
realm admin client's secret and resets the password of the account it is given, so another image,
command, script, Keycloak address, account name or profile value, a hook or probe that runs other code in its
container, or an open stdin would hand that secret or another user to whoever wrote the workload. Every literal value equals the chart's and none may reference another variable: Kubernetes expands
`$(NAME)`, so a profile field set to `$(KEYCLOAK_ADMIN_CLIENT_SECRET)` would write the secret into the
user's readable profile. Evaluated against `variables.spec`, the workload's pod spec.
*/}}
{{- define "eai-e2e.ciRunnerProvisionerCheck" -}}
{{- /* With provisioning off the chart renders no provisioner, so nothing may use its Secrets, and the
       pod template, whose account derivation needs a local@domain identity, is not rendered. */ -}}
{{- if not .Values.teamMember.enabled -}}
false
{{- else -}}
{{- $pod := include "eai-e2e.teamMemberPodTemplate" . | fromYaml -}}
{{- $container := index $pod.spec.containers 0 -}}
{{- $names := list -}}
{{- range $container.env }}{{ $names = append $names .name }}{{ end -}}
size(variables.spec.containers) == 1 && !has(variables.spec.initContainers) &&
!has(variables.spec.hostAliases) && !has(variables.spec.dnsConfig) &&
variables.volumes.all(v, has(v.configMap) && v.configMap.name == "e2e-team-member-provisioner") &&
variables.spec.containers.all(c, c.image == {{ $container.image | toJson }} &&
c.?command.orValue([]) == {{ $container.command | toJson }} && !has(c.args) && !has(c.envFrom) && !has(c.workingDir) &&
!has(c.lifecycle) && !has(c.livenessProbe) && !has(c.readinessProbe) && !has(c.startupProbe) &&
!c.?stdin.orValue(false) && !c.?tty.orValue(false) &&
c.?volumeMounts.orValue([]).all(m, m.name == "provisioner" && m.mountPath == "/scripts" && !has(m.subPath) && !has(m.subPathExpr)) &&
c.?env.orValue([]).map(e, e.name) == {{ $names | toJson }} &&
c.env.all(e,
{{- range $container.env }}
{{- if .valueFrom }}
 (e.name != {{ .name | toJson }} || (has(e.valueFrom) && has(e.valueFrom.secretKeyRef) && e.valueFrom.secretKeyRef.?name.orValue("") == {{ .valueFrom.secretKeyRef.name | toJson }} && e.valueFrom.secretKeyRef.key == {{ .valueFrom.secretKeyRef.key | toJson }})) &&
{{- else }}
 (e.name != {{ .name | toJson }} || (!has(e.valueFrom) && e.?value.orValue("") == {{ .value | toJson }} && !e.?value.orValue("").contains("$("))) &&
{{- end }}
{{- end }} true))
{{- end -}}
{{- end -}}
