// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package aigateway

import (
	"encoding/json"
	"slices"
	"testing"

	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
)

// TestEPPConfig_ParserOrder guards the picker's parser chain. The picker resolves a request path to
// the first parser whose claimed suffix matches and ignores every parser listed after the one that
// claims no paths, so passthrough must stay last or it swallows the Anthropic /v1/messages traffic
// anthropic-parser exists to read. Every referenced parser must also be declared as a plugin.
func TestEPPConfig_ParserOrder(t *testing.T) {
	var cfg struct {
		Plugins []struct {
			Name string `json:"name"`
		} `json:"plugins"`
		RequestHandler struct {
			Parsers []struct {
				PluginRef string `json:"pluginRef"`
			} `json:"parsers"`
		} `json:"requestHandler"`
	}
	if err := json.Unmarshal([]byte(eppConfigText), &cfg); err != nil {
		t.Fatalf("eppConfigText is not valid JSON: %v", err)
	}

	var declared, parsers []string
	for _, p := range cfg.Plugins {
		declared = append(declared, p.Name)
	}
	for _, p := range cfg.RequestHandler.Parsers {
		parsers = append(parsers, p.PluginRef)
	}

	want := []string{"openai-parser", "anthropic-parser", "passthrough-parser"}
	if !slices.Equal(parsers, want) {
		t.Fatalf("parsers = %v, want %v", parsers, want)
	}
	for _, p := range parsers {
		if !slices.Contains(declared, p) {
			t.Errorf("parser %q is referenced but not declared in plugins %v", p, declared)
		}
	}
}

// TestBuildEPPDeployment_GRPCMaxRecvMsgSize guards the picker's receive limit. The picker gets the
// whole request body over gRPC; without the flag it falls back to 4 MiB and audio uploads above that
// fail with a 500 at the gateway.
func TestBuildEPPDeployment_GRPCMaxRecvMsgSize(t *testing.T) {
	obj := BuildEPPDeployment(BackendEntry{ResourceName: "whisper", ISNamespace: "demo"}, "whisper-epp", "epp:test", 9002)

	containers, _, _ := unstructured.NestedSlice(obj.Object, "spec", "template", "spec", "containers")
	args, _, _ := unstructured.NestedStringSlice(containers[0].(map[string]interface{}), "args")
	if !slices.Contains(args, "--grpc-max-recv-msg-size=64MiB") {
		t.Fatalf("args %v do not set --grpc-max-recv-msg-size=64MiB", args)
	}
}
