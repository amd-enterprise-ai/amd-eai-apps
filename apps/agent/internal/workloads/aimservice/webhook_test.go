// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package aimservice

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"

	agent "github.com/silogen/agent/internal/common"
	"github.com/silogen/agent/internal/testutils"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
	"sigs.k8s.io/controller-runtime/pkg/webhook/admission"

	aimv1alpha1 "github.com/amd-enterprise-ai/aim-engine/api/v1alpha1"
	aimv1alpha2 "github.com/amd-enterprise-ai/aim-engine/api/v1alpha2"

	"github.com/silogen/agent/internal/workloads/common"
)

const (
	testNamespace = "test-ns"
	testProjectID = "project-123"
	testUsername  = "test-user@example.com"
)

type testScenario struct {
	name                string
	namespaceLabels     map[string]string
	resourceLabels      map[string]string
	resourceAnnotations map[string]string
	oldResourceLabels   map[string]string
	expectedPatches     []testutils.ExpectedPatch
	allowed             bool
	resultMessage       string
}

func createNamespace(labels map[string]string) *corev1.Namespace {
	return &corev1.Namespace{
		ObjectMeta: metav1.ObjectMeta{
			Name:   testNamespace,
			Labels: labels,
		},
	}
}

func setupWebhook(ns *corev1.Namespace) *Webhook {
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	_ = aimv1alpha2.AddToScheme(scheme)

	client := fake.NewClientBuilder().
		WithScheme(scheme).
		WithObjects(ns).
		Build()

	return &Webhook{
		Client:  client,
		Decoder: admission.NewDecoder(scheme),
		Logger:  zap.New(zap.UseDevMode(true)),
	}
}

func createAIMService(labels map[string]string) *aimv1alpha2.AIMService {
	return &aimv1alpha2.AIMService{
		TypeMeta: metav1.TypeMeta{
			APIVersion: "aim.eai.amd.com/v1alpha2",
			Kind:       "AIMService",
		},
		ObjectMeta: metav1.ObjectMeta{
			Name:      "test-aimservice",
			Namespace: testNamespace,
			Labels:    labels,
		},
		Spec: aimv1alpha1.AIMServiceSpec{
			Model: &aimv1alpha1.AIMServiceModel{
				Name: testutils.Ptr("test-model"),
			},
			Profile: &aimv1alpha1.AIMServiceProfileConfig{
				Name: "test-profile",
			},
		},
	}
}

func createAdmissionRequest(aimService *aimv1alpha2.AIMService, oldAIMService *aimv1alpha2.AIMService) admission.Request {
	raw, _ := json.Marshal(aimService)
	var oldRaw []byte
	if oldAIMService != nil {
		oldRaw, _ = json.Marshal(oldAIMService)
	}
	return testutils.AdmissionTestCreateRequest(
		metav1.GroupVersionKind{Group: "aim.eai.amd.com", Version: "v1alpha2", Kind: "AIMService"},
		testNamespace,
		aimService.Name,
		raw,
		oldRaw,
		testUsername,
	)
}

func TestAIMServiceWebhook(t *testing.T) {
	scenarios := []testScenario{
		{
			name:            "NonManagedNamespace",
			namespaceLabels: nil,
			expectedPatches: nil,
			allowed:         true,
			resultMessage:   "not managed by AIRM",
		},
		{
			name:            "AIRMNamespace_NewResource",
			namespaceLabels: map[string]string{agent.ProjectIDLabel: testProjectID},
			expectedPatches: []testutils.ExpectedPatch{
				testutils.AddMetadataLabels(map[string]interface{}{
					agent.ProjectIDLabel:    testProjectID,
					common.WorkloadIDLabel:  testutils.UUIDMatcher,
					common.ComponentIDLabel: testutils.UUIDMatcher,
				}),
				testutils.AddMetadataAnnotations(map[string]interface{}{
					agent.AutoDiscoveredAnnotation: "true",
					agent.SubmitterAnnotation:      testUsername,
				}),
			},
			allowed: true,
		},
		{
			name:            "AIRMNamespace_PreservesExistingIDs",
			namespaceLabels: map[string]string{agent.ProjectIDLabel: testProjectID},
			resourceLabels: map[string]string{
				common.WorkloadIDLabel:  "custom-workload-id",
				common.ComponentIDLabel: "custom-component-id",
			},
			expectedPatches: []testutils.ExpectedPatch{
				testutils.AddMetadataLabel(testutils.LabelSegmentProjectID, testProjectID),
				testutils.AddMetadataAnnotations(map[string]interface{}{agent.AutoDiscoveredAnnotation: "false"}),
			},
			allowed: true,
		},
		{
			name:            "AIRMNamespace_UpdateRecovery",
			namespaceLabels: map[string]string{agent.ProjectIDLabel: testProjectID},
			oldResourceLabels: map[string]string{
				common.WorkloadIDLabel:  "original-workload-id",
				common.ComponentIDLabel: "original-component-id",
			},
			expectedPatches: []testutils.ExpectedPatch{
				testutils.AddMetadataLabels(map[string]interface{}{
					agent.ProjectIDLabel:    testProjectID,
					common.WorkloadIDLabel:  "original-workload-id",
					common.ComponentIDLabel: "original-component-id",
				}),
			},
			allowed: true,
		},
		{
			name:                "SubmitterAnnotation_SetWhenEmpty",
			namespaceLabels:     map[string]string{agent.ProjectIDLabel: testProjectID},
			resourceLabels:      nil,
			resourceAnnotations: nil,
			expectedPatches: []testutils.ExpectedPatch{
				testutils.AddMetadataLabels(map[string]interface{}{
					agent.ProjectIDLabel:    testProjectID,
					common.WorkloadIDLabel:  testutils.UUIDMatcher,
					common.ComponentIDLabel: testutils.UUIDMatcher,
				}),
				testutils.AddMetadataAnnotations(map[string]interface{}{
					agent.AutoDiscoveredAnnotation: "true",
					agent.SubmitterAnnotation:      testUsername,
				}),
			},
			allowed: true,
		},
		{
			name:                "SubmitterAnnotation_PreserveWhenSet",
			namespaceLabels:     map[string]string{agent.ProjectIDLabel: testProjectID},
			resourceLabels:      nil,
			resourceAnnotations: map[string]string{agent.SubmitterAnnotation: "aiwb-user@example.com"},
			expectedPatches: []testutils.ExpectedPatch{
				testutils.AddMetadataLabels(map[string]interface{}{
					agent.ProjectIDLabel:    testProjectID,
					common.WorkloadIDLabel:  testutils.UUIDMatcher,
					common.ComponentIDLabel: testutils.UUIDMatcher,
				}),
				testutils.AddMetadataAnnotation(testutils.AnnotationSegmentAutoDiscovered, "true"),
			},
			allowed: true,
		},
	}

	for _, scenario := range scenarios {
		t.Run(scenario.name, func(t *testing.T) {
			ns := createNamespace(scenario.namespaceLabels)
			webhook := setupWebhook(ns)

			aimService := createAIMService(scenario.resourceLabels)
			if scenario.resourceAnnotations != nil {
				aimService.Annotations = scenario.resourceAnnotations
			}

			var oldAIMService *aimv1alpha2.AIMService
			if scenario.oldResourceLabels != nil {
				oldAIMService = createAIMService(scenario.oldResourceLabels)
			}

			req := createAdmissionRequest(aimService, oldAIMService)
			resp := webhook.Handle(context.Background(), req)

			if scenario.resultMessage != "" {
				require.Contains(t, resp.Result.Message, scenario.resultMessage)
			}
			if !scenario.allowed {
				require.False(t, resp.Allowed)
				return
			}
			testutils.AssertWebhookResponse(t, resp.Allowed, resp.Patches, scenario.expectedPatches)
		})
	}
}

func TestAIMServiceWebhook_PreservesUnknownSpecFields(t *testing.T) {
	ns := createNamespace(map[string]string{agent.ProjectIDLabel: testProjectID})
	wh := setupWebhook(ns)
	svc := createAIMService(nil)

	raw := testutils.AddUnknownKeyToJSON(t, svc)

	req := testutils.AdmissionTestCreateRequest(
		metav1.GroupVersionKind{Group: "aim.eai.amd.com", Version: "v1alpha2", Kind: "AIMService"},
		testNamespace, svc.Name, raw, nil, testUsername,
	)
	resp := wh.Handle(context.Background(), req)
	expectedPatches := []testutils.ExpectedPatch{
		testutils.AddMetadataLabels(map[string]interface{}{
			agent.ProjectIDLabel:    testProjectID,
			common.WorkloadIDLabel:  testutils.UUIDMatcher,
			common.ComponentIDLabel: testutils.UUIDMatcher,
		}),
		testutils.AddMetadataAnnotations(map[string]interface{}{
			agent.AutoDiscoveredAnnotation: "true",
			agent.SubmitterAnnotation:      testUsername,
		}),
	}
	testutils.AssertWebhookResponse(t, resp.Allowed, resp.Patches, expectedPatches)
}

func TestAIMServiceWebhook_NamespaceNotFound(t *testing.T) {
	scheme := runtime.NewScheme()
	_ = corev1.AddToScheme(scheme)
	_ = aimv1alpha2.AddToScheme(scheme)

	client := fake.NewClientBuilder().
		WithScheme(scheme).
		Build()

	webhook := &Webhook{
		Client:  client,
		Decoder: admission.NewDecoder(scheme),
		Logger:  zap.New(zap.UseDevMode(true)),
	}

	aimService := createAIMService(nil)
	req := createAdmissionRequest(aimService, nil)

	resp := webhook.Handle(context.Background(), req)

	assert.False(t, resp.Allowed)
	assert.Equal(t, int32(500), resp.Result.Code)
}

// Retired v1alpha1 admission requests must be rejected explicitly once only v1alpha2 is served.
func TestAIMServiceWebhook_V1Alpha1Rejected(t *testing.T) {
	ns := createNamespace(map[string]string{agent.ProjectIDLabel: testProjectID})
	wh := setupWebhook(ns)

	svc := createAIMService(nil)
	svc.APIVersion = "aim.eai.amd.com/v1alpha1"
	raw, err := json.Marshal(svc)
	require.NoError(t, err)

	req := testutils.AdmissionTestCreateRequest(
		metav1.GroupVersionKind{Group: "aim.eai.amd.com", Version: "v1alpha1", Kind: "AIMService"},
		testNamespace, svc.Name, raw, nil, testUsername,
	)
	resp := wh.Handle(context.Background(), req)

	require.False(t, resp.Allowed)
	require.NotNil(t, resp.Result)
	assert.Equal(t, int32(http.StatusBadRequest), resp.Result.Code)
	assert.Contains(t, resp.Result.Message, "unsupported AIMService apiVersion")
	assert.Contains(t, resp.Result.Message, "aim.eai.amd.com/v1alpha1")
}

// Unknown apiVersion must be rejected explicitly rather than silently defaulting to
// a known version, otherwise a future v1alpha3 client would get its payload decoded
// against the wrong schema.
func TestAIMServiceWebhook_UnknownAPIVersionRejected(t *testing.T) {
	ns := createNamespace(map[string]string{agent.ProjectIDLabel: testProjectID})
	wh := setupWebhook(ns)

	svc := createAIMService(nil)
	raw, err := json.Marshal(svc)
	require.NoError(t, err)

	req := testutils.AdmissionTestCreateRequest(
		metav1.GroupVersionKind{Group: "aim.eai.amd.com", Version: "v1alpha999", Kind: "AIMService"},
		testNamespace, svc.Name, raw, nil, testUsername,
	)
	resp := wh.Handle(context.Background(), req)

	assert.False(t, resp.Allowed)
	assert.Equal(t, int32(http.StatusBadRequest), resp.Result.Code)
	assert.Contains(t, resp.Result.Message, "unsupported AIMService apiVersion")
	assert.Contains(t, resp.Result.Message, "aim.eai.amd.com/v1alpha999")
}
