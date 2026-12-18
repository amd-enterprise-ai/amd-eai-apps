// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package config

import (
	"encoding/json"
	"fmt"
	"os"
	"strconv"

	"github.com/go-logr/logr"
	"github.com/joho/godotenv"
	"k8s.io/apimachinery/pkg/util/validation"
)

type AgentConfig struct {
	ClusterQueue        RabbitMQConfig
	CommonFeedbackQueue RabbitMQConfig
	ClusterName         string
	HTTPPort            int
	HealthCheckPort     int
	ProjectGrants       []ProjectGrant
	// PodSecurityLevel is the Pod Security Standard the agent keeps on every project namespace.
	// Empty means pod security is enforced some other way and the agent leaves the label alone.
	PodSecurityLevel string
}

// defaultPodSecurityLevel applies when POD_SECURITY_ENFORCE is unset. Baseline rejects privileged
// containers, host namespaces and host paths, which is what lets a pod reach the node.
const defaultPodSecurityLevel = "baseline"

var podSecurityLevels = map[string]bool{"": true, "privileged": true, "baseline": true, "restricted": true}

// ProjectGrant binds a ClusterRole to a ServiceAccount inside every project namespace.
// Access to workloads and secrets is granted this way, rather than cluster-wide, so a compromised
// service cannot read or modify them outside project namespaces. The agent's own grant is one of
// these: it is the only access the agent has to a project's contents.
type ProjectGrant struct {
	ServiceAccount string `json:"serviceAccount"`
	Namespace      string `json:"namespace"`
	ClusterRole    string `json:"clusterRole"`
	// Own is "true" for the grant the agent uses itself. Its binding is released after every
	// other grant, so a failure releasing one of those can be retried while the agent can
	// still read the namespace. It is a string because this JSON is also a CEL literal in the
	// admission policy, and a boolean value there fails to compile.
	Own string `json:"own,omitempty"`
}

// BindingName is the RoleBinding name for this grant. It joins the fields with hyphens, so two
// different grants can share a name when a field contains a hyphen; the reconciler rejects that.
func (g ProjectGrant) BindingName() string {
	return fmt.Sprintf("%s-%s-%s", g.ClusterRole, g.Namespace, g.ServiceAccount)
}

// maxBindingNameLen is the Kubernetes limit on an object name. A RoleBinding name is a
// DNS-1123 subdomain, so it may be 253 characters; the 63-character cap applies to a
// single DNS label, which an object name is not.
const maxBindingNameLen = 253

type WebhookConfig struct {
	WebhookPort     int
	WebhookCertPath string
	HealthCheckPort int
}

type RabbitMQConfig struct {
	Host     string
	Port     int
	User     string
	Password string
	VHost    string
	Queue    string
}

// LoadAgentConfig loads configuration
func LoadAgentConfig(logger logr.Logger) (*AgentConfig, error) {
	// Try to load .env file (ignore error if file doesn't exist)
	if err := godotenv.Load(); err != nil {
		logger.V(1).Info("no .env file found, using environment variables only")
	}

	user := os.Getenv("RABBITMQ_USER")
	if user == "" {
		return nil, fmt.Errorf("RABBITMQ_USER required")
	}

	host := getEnv("RABBITMQ_HOST", "localhost")

	password := os.Getenv("RABBITMQ_PASSWORD")
	if password == "" {
		return nil, fmt.Errorf("RABBITMQ_PASSWORD required")
	}

	port := getEnvAsInt("RABBITMQ_PORT", 5672)

	clusterName := os.Getenv("KUBE_CLUSTER_NAME")
	if clusterName == "" {
		return nil, fmt.Errorf("KUBE_CLUSTER_NAME required")
	}

	httpPort := getEnvAsInt("HTTP_PORT", 8000)
	healthPort := getEnvAsInt("HEALTH_PORT", 8081)

	projectGrants, err := parseProjectGrants(os.Getenv("PROJECT_GRANTS"))
	if err != nil {
		return nil, err
	}

	podSecurityLevel, err := parsePodSecurityLevel()
	if err != nil {
		return nil, err
	}

	return &AgentConfig{
		ClusterQueue: RabbitMQConfig{
			Host:     host,
			Port:     port,
			User:     user,
			Password: password,
			VHost:    fmt.Sprintf("vh_%s", user),
			Queue:    user,
		},
		CommonFeedbackQueue: RabbitMQConfig{
			Host:     host,
			Port:     port,
			User:     user,
			Password: password,
			VHost:    getEnv("RABBITMQ_AIRM_COMMON_VHOST", "vh_airm_common"),
			Queue:    getEnv("RABBITMQ_AIRM_COMMON_QUEUE", "airm_common"),
		},
		ClusterName:      clusterName,
		HTTPPort:         httpPort,
		HealthCheckPort:  healthPort,
		ProjectGrants:    projectGrants,
		PodSecurityLevel: podSecurityLevel,
	}, nil
}

// parsePodSecurityLevel reads POD_SECURITY_ENFORCE. Set but empty turns the label management off;
// unset falls back to the default, so a deployment that predates the setting is still protected.
func parsePodSecurityLevel() (string, error) {
	level, set := os.LookupEnv("POD_SECURITY_ENFORCE")
	if !set {
		return defaultPodSecurityLevel, nil
	}
	if !podSecurityLevels[level] {
		return "", fmt.Errorf("POD_SECURITY_ENFORCE must be privileged, baseline, restricted or empty, got %q", level)
	}
	return level, nil
}

// parseProjectGrants decodes a JSON list of grants. An empty value yields no grants.
func parseProjectGrants(raw string) ([]ProjectGrant, error) {
	if raw == "" {
		return nil, nil
	}
	var grants []ProjectGrant
	if err := json.Unmarshal([]byte(raw), &grants); err != nil {
		return nil, fmt.Errorf("PROJECT_GRANTS must be a JSON list: %w", err)
	}
	for i, g := range grants {
		// A ServiceAccount and a ClusterRole are DNS subdomains, so a name may contain dots.
		// A namespace is one DNS label and may not.
		saErrs := validation.IsDNS1123Subdomain(g.ServiceAccount)
		nsErrs := validation.IsDNS1123Label(g.Namespace)
		roleErrs := validation.IsDNS1123Subdomain(g.ClusterRole)
		if len(saErrs)+len(nsErrs)+len(roleErrs) > 0 {
			return nil, fmt.Errorf(
				"PROJECT_GRANTS[%d] requires a DNS subdomain for serviceAccount and clusterRole and a DNS label for namespace", i,
			)
		}
		if len(g.BindingName()) > maxBindingNameLen {
			return nil, fmt.Errorf("PROJECT_GRANTS[%d] produces a RoleBinding name longer than %d characters", i, maxBindingNameLen)
		}
	}
	return grants, nil
}

// LoadWebhookConfig loads webhook configuration.
func LoadWebhookConfig(logger logr.Logger) (*WebhookConfig, error) {
	// Try to load .env file (ignore error if file doesn't exist)
	if err := godotenv.Load(); err != nil {
		logger.V(1).Info("no .env file found, using environment variables only")
	}

	webhookPort := getEnvAsInt("WEBHOOK_PORT", 9443)
	webhooksCertPath := getEnv("WEBHOOKS_CERT_PATH", "/etc/mutating-webhook/tls/")
	healthPort := getEnvAsInt("HEALTH_PORT", 8081)

	return &WebhookConfig{
		WebhookPort:     webhookPort,
		WebhookCertPath: webhooksCertPath,
		HealthCheckPort: healthPort,
	}, nil
}

func getEnv(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func getEnvAsInt(name string, defaultVal int) int {
	if val, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return val
	}
	return defaultVal
}
