<!--
Copyright © Advanced Micro Devices, Inc., or its affiliates.

SPDX-License-Identifier: MIT
-->

# HELM CHARTS

Simple instructions to deploy the AIRM Agent using helm chart.
The Agent is a lightweight Go-based service that runs on compute clusters to manage Kubernetes resources and communicate cluster status to the AIRM API via RabbitMQ messaging.

### 1. Requirements

The following external components must be available in the Kubernetes cluster before the helm chart can be installed.

- Accessible RabbitMQ cluster (must be the same cluster used by AIRM API)
- Kaiwo installed on the cluster (along with all its dependencies)
- cert-manager installed on the cluster (for webhook certificate management)
- Kubernetes 1.30 or later, for the `ValidatingAdmissionPolicy` that confines the agent to project namespaces

### Permissions model

With the admission policy enabled, the agent has no cluster-wide access to workloads or secrets,
read or write. Its cluster-wide role covers namespaces, nodes and other cluster-scoped reads, the
namespace lifecycle, and creating RoleBindings. Its controllers watch only the project namespaces
it can read in. When a project namespace appears or is deleted, it rebuilds its controllers over
the new set, which pauses status reporting for a few seconds.

When it reconciles a project namespace (one labelled `airm.silogen.ai/project-id`), it binds
`<release>-agent-project` to itself there, and binds each entry in `airm.agent.projectGrants` to its
ServiceAccount. The default entries grant the AI Workbench API its `aiwb-project` role and the AI
Gateway discovery controller its `ai-gateway-discovery-project` role. Change them if either is
installed under a different release name, namespace or ServiceAccount.

Because the agent creates RoleBindings in namespaces it provisions at runtime, RBAC alone cannot
keep it out of other namespaces. The admission policy rejects the agent's creates, updates and
deletes of namespaced objects outside project namespaces. It rejects adding, changing or removing
a namespace's project label, including setting the label to an empty value, and changing a
namespace's owner references, which would let garbage collection delete it. Inside a project
namespace, the agent may only create the RoleBindings it needs: `airm-project-member` for that
project's own OIDC groups, and each `projectGrants` role for its configured ServiceAccount. It does not
cover creating a namespace or writing the cluster-scoped resources the agent's cluster role allows,
and the agent still writes a finalizer onto every namespace it observes, since that does not change
the project label. Keep `airm.agent.admissionPolicy.enabled` on unless an equivalent policy is
enforced another way. With it off, nothing stops the agent binding its project role, which reads
secrets and writes workloads, into any namespace.

The agent keeps every project namespace at the Pod Security Standard set in
`airm.agent.podSecurity.enforce`, `baseline` by default, including namespaces created before the
setting existed. Project members and the granted services can create pods in their namespace, and
baseline rejects the privileged containers, host namespaces and host paths that would let one reach
the node. Pods that already run are not evicted, but a rejected pod is not recreated. Give a
namespace an exception through the cluster's Pod Security exemptions rather than its label: the
admission policy holds the agent to the configured level, and the agent restores it. Set the value
to `""` only when pod security is enforced another way.

Each upgrade first runs a short pre-upgrade Job, `<release>-agent-upgrade-drain`, that strips the
agent's finalizers from objects in project namespaces that are already being deleted. Kubernetes
refuses a new grant binding in a terminating namespace, so the Job uses its own ServiceAccount and
role, created earlier in the same hook. That account is what a first sync has available: the hook
runs before the agent's own ServiceAccount exists. The Job removes that role's binding before it
exits, including when the drain fails, and the account is not the access the running agent keeps.
That removal is best effort: if the Job never starts, because its image cannot be pulled or it
cannot be scheduled, or it is killed before it runs, or its own access to delete the binding fails,
the binding outlives the hook. Remove the ClusterRoleBinding
`<release>-agent-upgrade-drain` by hand in that case. A Helm that cleans up the hook's resources on
failure does it for you. The Job leaves an object alone until it is
itself being deleted, because the running agent would put its finalizer back, and waits a couple of
minutes for that. The upgrade stops if the Job cannot strip them, or cannot read a terminating
namespace. Run `/cleanup` from the agent image by hand when the Job's log shows what is still held,
then upgrade again.

Removing or changing a `projectGrants` entry is applied by the agent: it deletes the binding the
old grant created in each project namespace. Bindings not created by the agent are left as they
are, including one an administrator created under a grant's name with the same role and subject.

When upgrading from a release that granted cluster-wide write access, upgrade AIRM before AIWB, so
that the agent has already granted AIWB access in every project namespace by the time the AIWB
chart removes its cluster-wide grant.

### 2. Install

```
cd helm/airm/charts

# 1. Create output template just to validate
helm template airm-agent ./airm-agent -n airm --create-namespace > agent-helm-generated.yaml

# 2. Run chart install
# Optional: override the logical cluster name.
# Example uses 'test-cluster'. To keep the chart default (demo-cluster), omit --set entirely.
helm install airm-agent ./airm-agent -n airm --create-namespace \
  --set airm.agent.clusterName='test-cluster'

# 3. Delete chart if needed
helm delete airm-agent -n airm

# 4. Upgrade when bumping versions
helm upgrade -n airm airm-agent ./airm-agent
```

---

### 3. Helm Settings

| Field Path                                | Description                                                                                                                                     | Type   | Example / Default                                       |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- | ------ | ------------------------------------------------------- |
| airm.image.repository                     | Shared image repository for agent and webhook                                                                                                   | string | ``                                                      |
| airm.image.tag                            | Shared image tag for agent and webhook                                                                                                          | string | ``                                                      |
| airm.image.pullPolicy                     | Shared image pull policy                                                                                                                        | string | `IfNotPresent`                                          |
| airm.imagePullSecrets                     | Image pull secrets for private registries                                                                                                       | array  | `[]`                                                    |
| airm.agent.clusterName                    | Logical cluster name reported to AIRM (Resource Manager)                                                                                        | string | `demo-cluster`                                          |
| airm.agent.servicePort                    | Agent service port                                                                                                                              | int    | `8000`                                                  |
| airm.agent.rabbitmq.host                  | RabbitMQ host                                                                                                                                   | string | `"airm-infra-rabbitmq-rabbitmq.airm.svc.cluster.local"` |
| airm.agent.rabbitmq.port                  | RabbitMQ port                                                                                                                                   | int    | `5672`                                                  |
| airm.agent.rabbitmq.userSecretName        | Secret containing RabbitMQ connection credentials                                                                                               | string | `"airm-rabbitmq-common-vhost-user"`                     |
| airm.agent.resources                      | Agent resource requests and limits (standard format)                                                                                            | object | See values.yaml                                         |
| airm.agent.projectGrants                  | ServiceAccounts bound to a ClusterRole in every project namespace (`serviceAccount`, `namespace`, `clusterRole`)                                | array  | AIWB and AI Gateway discovery (see values.yaml)         |
| airm.agent.admissionPolicy.enabled        | Install the policy that keeps secret and workload access inside project namespaces. Off, the agent can bind its project role into any namespace | bool   | `true`                                                  |
| airm.agent.podSecurity.enforce            | Pod Security Standard kept on every project namespace (`privileged`, `baseline`, `restricted`, or `""` for none)                                | string | `"baseline"`                                            |
| airm.webhook.servicePort                  | Webhook service port                                                                                                                            | int    | `9443`                                                  |
| airm.webhook.resources                    | Webhook resource requests and limits (standard format)                                                                                          | object | See values.yaml                                         |
| airm.utilities.netcat.image.repository    | Netcat image repository                                                                                                                         | string | `busybox`                                               |
| airm.utilities.netcat.image.tag           | Netcat image tag                                                                                                                                | string | `1.37.0`                                                |
| airm.utilities.netcat.image.pullPolicy    | Netcat image pull policy                                                                                                                        | string | `IfNotPresent`                                          |
| airm.utilities.curl.image.repository      | Curl image repository                                                                                                                           | string | `curlimages/curl`                                       |
| airm.utilities.curl.image.tag             | Curl image tag                                                                                                                                  | string | `8.16.0`                                                |
| airm.utilities.curl.image.pullPolicy      | Curl image pull policy                                                                                                                          | string | `IfNotPresent`                                          |
| airm.additionalClusterRoles.platformAdmin | Additional cluster roles for the Platform Administrator role                                                                                    | array  | `[]`                                                    |
| airm.additionalClusterRoles.projectMember | Additional cluster roles for the Project Member role                                                                                            | array  | `[]`                                                    |
