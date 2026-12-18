// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package config

import (
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func TestLoadAgentConfig(t *testing.T) {
	logger := zap.New(zap.UseDevMode(true))
	tests := []struct {
		name        string
		envVars     map[string]string
		wantErr     bool
		errContains string
		validate    func(*testing.T, *AgentConfig)
	}{
		{
			name: "valid config with defaults",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				assert.Equal(t, "testuser", cfg.ClusterQueue.User)
				assert.Equal(t, "testpass", cfg.ClusterQueue.Password)
				assert.Equal(t, "localhost", cfg.ClusterQueue.Host)
				assert.Equal(t, 5672, cfg.ClusterQueue.Port)
				assert.Equal(t, "vh_testuser", cfg.ClusterQueue.VHost)
				assert.Equal(t, "testuser", cfg.ClusterQueue.Queue)
				assert.Equal(t, "vh_airm_common", cfg.CommonFeedbackQueue.VHost)
				assert.Equal(t, "airm_common", cfg.CommonFeedbackQueue.Queue)
				assert.Equal(t, "test-cluster", cfg.ClusterName)
				assert.Equal(t, 8000, cfg.HTTPPort)
				assert.Equal(t, 8081, cfg.HealthCheckPort)
				assert.Nil(t, cfg.ProjectGrants)
				assert.Equal(t, "baseline", cfg.PodSecurityLevel)
			},
		},
		{
			name: "valid config with custom values",
			envVars: map[string]string{
				"RABBITMQ_USER":              "customuser",
				"RABBITMQ_PASSWORD":          "custompass",
				"RABBITMQ_HOST":              "rabbitmq.example.com",
				"RABBITMQ_PORT":              "5673",
				"RABBITMQ_AIRM_COMMON_VHOST": "vh_custom",
				"RABBITMQ_AIRM_COMMON_QUEUE": "custom_queue",
				"KUBE_CLUSTER_NAME":          "custom-cluster",
				"HEALTH_PORT":                "8001",
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				assert.Equal(t, "customuser", cfg.ClusterQueue.User)
				assert.Equal(t, "custompass", cfg.ClusterQueue.Password)
				assert.Equal(t, "rabbitmq.example.com", cfg.ClusterQueue.Host)
				assert.Equal(t, 5673, cfg.ClusterQueue.Port)
				assert.Equal(t, "rabbitmq.example.com", cfg.CommonFeedbackQueue.Host)
				assert.Equal(t, 5673, cfg.CommonFeedbackQueue.Port)
				assert.Equal(t, "customuser", cfg.CommonFeedbackQueue.User)
				assert.Equal(t, "custompass", cfg.CommonFeedbackQueue.Password)
				assert.Equal(t, "vh_custom", cfg.CommonFeedbackQueue.VHost)
				assert.Equal(t, "custom_queue", cfg.CommonFeedbackQueue.Queue)
				assert.Equal(t, "custom-cluster", cfg.ClusterName)
				assert.Equal(t, 8000, cfg.HTTPPort)
				assert.Equal(t, 8001, cfg.HealthCheckPort)
			},
		},
		{
			name: "missing RABBITMQ_USER",
			envVars: map[string]string{
				"RABBITMQ_PASSWORD": "testpass",
			},
			wantErr:     true,
			errContains: "RABBITMQ_USER required",
		},
		{
			name: "missing RABBITMQ_PASSWORD",
			envVars: map[string]string{
				"RABBITMQ_USER": "testuser",
			},
			wantErr:     true,
			errContains: "RABBITMQ_PASSWORD required",
		},
		{
			name: "missing KUBE_CLUSTER_NAME",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
			},
			wantErr:     true,
			errContains: "KUBE_CLUSTER_NAME required",
		},
		{
			name: "project grants parsed",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"serviceAccount":"agent-sa","namespace":"airm","clusterRole":"agent-project"}]`,
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				require.Len(t, cfg.ProjectGrants, 1)
				assert.Equal(t, ProjectGrant{ServiceAccount: "agent-sa", Namespace: "airm", ClusterRole: "agent-project"}, cfg.ProjectGrants[0])
			},
		},
		{
			name: "pod security level and the agent's own grant",
			envVars: map[string]string{
				"RABBITMQ_USER":        "testuser",
				"RABBITMQ_PASSWORD":    "testpass",
				"KUBE_CLUSTER_NAME":    "test-cluster",
				"POD_SECURITY_ENFORCE": "restricted",
				"PROJECT_GRANTS":       `[{"serviceAccount":"agent-sa","namespace":"airm","clusterRole":"agent-project","own":"true"}]`,
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				assert.Equal(t, "restricted", cfg.PodSecurityLevel)
				require.Len(t, cfg.ProjectGrants, 1)
				assert.Equal(t, "true", cfg.ProjectGrants[0].Own, "the own marker decides which grant is released last")
			},
		},
		{
			name: "an unknown pod security level is rejected",
			envVars: map[string]string{
				"RABBITMQ_USER":        "testuser",
				"RABBITMQ_PASSWORD":    "testpass",
				"KUBE_CLUSTER_NAME":    "test-cluster",
				"POD_SECURITY_ENFORCE": "Baseline",
			},
			wantErr:     true,
			errContains: "POD_SECURITY_ENFORCE",
		},
		{
			name: "project grants not JSON",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    "agent-sa",
			},
			wantErr:     true,
			errContains: "PROJECT_GRANTS must be a JSON list",
		},
		{
			name: "project grant missing cluster role",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"serviceAccount":"agent-sa","namespace":"airm"}]`,
			},
			wantErr:     true,
			errContains: "PROJECT_GRANTS[0] requires",
		},
		{
			name: "project grant missing service account",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"namespace":"airm","clusterRole":"agent-project"}]`,
			},
			wantErr:     true,
			errContains: "PROJECT_GRANTS[0] requires",
		},
		{
			name: "project grant missing namespace",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"serviceAccount":"agent-sa","clusterRole":"agent-project"}]`,
			},
			wantErr:     true,
			errContains: "PROJECT_GRANTS[0] requires",
		},
		{
			name: "project grant not a kubernetes name",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"serviceAccount":"AIWB","namespace":"aiwb","clusterRole":"aiwb-project"}]`,
			},
			wantErr:     true,
			errContains: "DNS subdomain",
		},
		{
			name: "project grant binding longer than a dns label",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[{"serviceAccount":"airm-production-east-agent-sa","namespace":"airm","clusterRole":"airm-production-east-agent-project"}]`,
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				require.Len(t, cfg.ProjectGrants, 1)
				assert.Greater(t, len(cfg.ProjectGrants[0].BindingName()), 63)
			},
		},
		{
			name: "empty project grants",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `[]`,
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				assert.Empty(t, cfg.ProjectGrants)
			},
		},
		{
			name: "null project grants",
			envVars: map[string]string{
				"RABBITMQ_USER":     "testuser",
				"RABBITMQ_PASSWORD": "testpass",
				"KUBE_CLUSTER_NAME": "test-cluster",
				"PROJECT_GRANTS":    `null`,
			},
			validate: func(t *testing.T, cfg *AgentConfig) {
				assert.Nil(t, cfg.ProjectGrants)
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			// Save original env vars
			originalEnv := make(map[string]string)
			for k := range tt.envVars {
				if v := os.Getenv(k); v != "" {
					originalEnv[k] = v
				}
			}

			// Clear relevant env vars
			for k := range tt.envVars {
				os.Unsetenv(k)
			}

			// Set test env vars
			for k, v := range tt.envVars {
				os.Setenv(k, v)
			}

			// Cleanup
			defer func() {
				for k := range tt.envVars {
					os.Unsetenv(k)
				}
				for k, v := range originalEnv {
					os.Setenv(k, v)
				}
			}()

			cfg, err := LoadAgentConfig(logger)

			if tt.wantErr {
				require.Error(t, err)
				if tt.errContains != "" {
					assert.Contains(t, err.Error(), tt.errContains)
				}
				return
			}

			require.NoError(t, err)
			require.NotNil(t, cfg)
			if tt.validate != nil {
				tt.validate(t, cfg)
			}
		})
	}
}

func TestParseProjectGrants_RejectsObjectNameOver253(t *testing.T) {
	role := strings.Repeat("c", 200)
	namespace := strings.Repeat("b", 40)
	account := strings.Repeat("a", 20)
	raw := fmt.Sprintf(
		`[{"serviceAccount":"%s","namespace":"%s","clusterRole":"%s"}]`,
		account, namespace, role,
	)
	_, err := parseProjectGrants(raw)
	require.Error(t, err)
	assert.Contains(t, err.Error(), "longer than 253 characters")
}

func TestParseProjectGrants_BindingNameMayBeExactlyTheObjectNameLimit(t *testing.T) {
	namespace := strings.Repeat("b", 40)
	account := strings.Repeat("a", 20)
	// The binding name joins the three fields with two hyphens.
	atLimit := strings.Repeat("c", maxBindingNameLen-len(namespace)-len(account)-2)

	grants, err := parseProjectGrants(fmt.Sprintf(
		`[{"serviceAccount":"%s","namespace":"%s","clusterRole":"%s"}]`, account, namespace, atLimit))
	require.NoError(t, err)
	require.Len(t, grants, 1)
	assert.Len(t, grants[0].BindingName(), maxBindingNameLen)

	_, err = parseProjectGrants(fmt.Sprintf(
		`[{"serviceAccount":"%s","namespace":"%s","clusterRole":"%sc"}]`, account, namespace, atLimit))
	require.Error(t, err, "one character over the limit")
}

func TestParseProjectGrants_ServiceAccountMayContainDots(t *testing.T) {
	grants, err := parseProjectGrants(`[{"serviceAccount":"workbench.api","namespace":"aiwb","clusterRole":"aiwb.project"}]`)

	require.NoError(t, err)
	require.Len(t, grants, 1)
	assert.Equal(t, "workbench.api", grants[0].ServiceAccount)
	assert.Equal(t, "aiwb.project", grants[0].ClusterRole)
}

func TestParseProjectGrants_NamespaceMustBeOneLabel(t *testing.T) {
	_, err := parseProjectGrants(`[{"serviceAccount":"aiwb","namespace":"aiwb.ns","clusterRole":"aiwb-project"}]`)

	require.Error(t, err)
	assert.Contains(t, err.Error(), "DNS label")
}

func TestParsePodSecurityLevel(t *testing.T) {
	for _, level := range []string{"privileged", "baseline", "restricted", ""} {
		t.Run("set to "+level, func(t *testing.T) {
			t.Setenv("POD_SECURITY_ENFORCE", level)
			got, err := parsePodSecurityLevel()
			require.NoError(t, err)
			assert.Equal(t, level, got)
		})
	}

	t.Run("unset falls back to baseline", func(t *testing.T) {
		t.Setenv("POD_SECURITY_ENFORCE", "")
		require.NoError(t, os.Unsetenv("POD_SECURITY_ENFORCE"))
		got, err := parsePodSecurityLevel()
		require.NoError(t, err)
		assert.Equal(t, "baseline", got)
	})

	t.Run("an unknown level is rejected", func(t *testing.T) {
		t.Setenv("POD_SECURITY_ENFORCE", "Baseline")
		_, err := parsePodSecurityLevel()
		require.Error(t, err)
	})
}

func TestLoadWebhookConfig(t *testing.T) {
	logger := zap.New(zap.UseDevMode(true))

	tests := []struct {
		name     string
		envVars  map[string]string
		validate func(*testing.T, *WebhookConfig)
	}{
		{
			name:    "valid config with defaults",
			envVars: map[string]string{},
			validate: func(t *testing.T, cfg *WebhookConfig) {
				assert.Equal(t, 9443, cfg.WebhookPort)
				assert.Equal(t, "/etc/mutating-webhook/tls/", cfg.WebhookCertPath)
				assert.Equal(t, 8081, cfg.HealthCheckPort)
			},
		},
		{
			name: "valid config with custom values",
			envVars: map[string]string{
				"WEBHOOK_PORT":       "9442",
				"WEBHOOKS_CERT_PATH": "/custom/path",
				"HEALTH_PORT":        "8001",
			},
			validate: func(t *testing.T, cfg *WebhookConfig) {
				assert.Equal(t, 9442, cfg.WebhookPort)
				assert.Equal(t, "/custom/path", cfg.WebhookCertPath)
				assert.Equal(t, 8001, cfg.HealthCheckPort)
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			// Save original env vars
			originalEnv := make(map[string]string)
			for k := range tt.envVars {
				if v := os.Getenv(k); v != "" {
					originalEnv[k] = v
				}
			}

			// Clear relevant env vars
			for k := range tt.envVars {
				os.Unsetenv(k)
			}

			// Set test env vars
			for k, v := range tt.envVars {
				os.Setenv(k, v)
			}

			// Cleanup
			defer func() {
				for k := range tt.envVars {
					os.Unsetenv(k)
				}
				for k, v := range originalEnv {
					os.Setenv(k, v)
				}
			}()

			cfg, err := LoadWebhookConfig(logger)

			require.NoError(t, err)
			require.NotNil(t, cfg)
			if tt.validate != nil {
				tt.validate(t, cfg)
			}
		})
	}
}

func TestGetEnv(t *testing.T) {
	tests := []struct {
		name     string
		key      string
		fallback string
		setValue string
		want     string
	}{
		{
			name:     "env var set",
			key:      "TEST_VAR",
			fallback: "fallback",
			setValue: "actual",
			want:     "actual",
		},
		{
			name:     "env var not set",
			key:      "TEST_VAR_NOT_SET",
			fallback: "fallback",
			setValue: "",
			want:     "fallback",
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if tt.setValue != "" {
				os.Setenv(tt.key, tt.setValue)
				defer os.Unsetenv(tt.key)
			} else {
				os.Unsetenv(tt.key)
			}

			got := getEnv(tt.key, tt.fallback)
			assert.Equal(t, tt.want, got)
		})
	}
}
