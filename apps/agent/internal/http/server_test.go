// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package http

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/stretchr/testify/assert"
)

func TestHealthzAnswersWhileTheProcessIsUp(t *testing.T) {
	mux := newMux(func(http.ResponseWriter, *http.Request) {
		t.Fatal("the liveness check must not depend on the heartbeat handler")
	})
	response := httptest.NewRecorder()

	mux.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/healthz", nil))

	assert.Equal(t, http.StatusOK, response.Code)
}
