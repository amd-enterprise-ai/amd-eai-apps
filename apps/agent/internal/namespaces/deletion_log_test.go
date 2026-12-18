// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package namespaces

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/silogen/agent/internal/messaging"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// owedNames reads the notices the way PublishDeletionNotices does, without publishing them.
func owedNames(d *DeletionLog) []string {
	names := []string{}
	for _, notice := range d.owedNotices() {
		names = append(names, notice.name)
	}
	return names
}

func TestDeletionLog_ANamespaceThatDisappearsIsOwedANotice(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"kept", "gone"})

	log.Observe([]string{"kept"})

	assert.Equal(t, []string{"gone"}, owedNames(log))
}

func TestDeletionLog_AFailedNoticeSurvivesTheNextObservation(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"gone"})
	log.Fail("gone", log.Generation("gone"))

	log.Observe([]string{"kept"})

	assert.Equal(t, []string{"gone"}, owedNames(log))
}

func TestDeletionLog_ANameThatExistsAgainIsNotOwed(t *testing.T) {
	log := NewDeletionLog()
	log.Fail("back", log.Generation("back"))

	log.Observe([]string{"back"})

	assert.Empty(t, owedNames(log))
}

func TestDeletionLog_SeenDropsAnOwedNoticeForALiveNamespace(t *testing.T) {
	log := NewDeletionLog()
	log.Fail("back", log.Generation("back"))

	log.Seen("back")

	assert.Empty(t, owedNames(log))
	log.Observe(nil)
	assert.Equal(t, []string{"back"}, owedNames(log), "a seen namespace that then disappears is still noticed")
}

type recordingPublisher struct {
	fail string
	got  []string
}

func (p *recordingPublisher) Publish(_ context.Context, message interface{}) error {
	name := message.(*NamespaceDeletedMessage).NamespaceName
	if name == p.fail {
		return errors.New("broker unavailable")
	}
	p.got = append(p.got, name)
	return nil
}

func (p *recordingPublisher) Connect(context.Context) error { return nil }
func (p *recordingPublisher) Close() error                  { return nil }

func TestPublishDeletionNotices_RetriesOnlyTheOneThatFailed(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"first", "second"})
	log.Observe(nil)
	publisher := &recordingPublisher{fail: "second"}

	err := PublishDeletionNotices(context.Background(), publisher, log)

	require.Error(t, err)
	assert.Equal(t, []string{"first"}, publisher.got)
	assert.Equal(t, []string{"second"}, owedNames(log))

	publisher.fail = ""
	require.NoError(t, PublishDeletionNotices(context.Background(), publisher, log))
	assert.Equal(t, []string{"first", "second"}, publisher.got)
	assert.Empty(t, owedNames(log))
}

func TestDeletionLog_FailWithAStaleGenerationLeavesTheRecreatedNamespace(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"ns"})
	log.Observe(nil)
	published := log.Generation("ns")
	log.Observe([]string{"ns"})

	log.Fail("ns", published)

	assert.Empty(t, owedNames(log), "the failed notice was for a namespace that exists again")
}

func TestDeletionLog_AnOlderAcknowledgementDoesNotEraseARecreatedNamespace(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"ns"})
	log.Observe(nil)
	published := log.Generation("ns")
	log.Observe([]string{"ns"})

	log.Ack("ns", published)

	log.Observe(nil)
	assert.Equal(t, []string{"ns"}, owedNames(log), "the recreated namespace was forgotten by the older notice")
}

func TestDeletionLog_AnInFlightNoticeDoesNotEraseARecreatedNamespace(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"ns"})
	log.Observe(nil)
	published := log.Generation("ns")

	log.Seen("ns")
	log.Ack("ns", published)

	log.Observe(nil)
	assert.Equal(t, []string{"ns"}, owedNames(log), "the recreated namespace was forgotten by the older notice")
}

type flakyPublisher struct {
	mu       sync.Mutex
	failures int
	got      []string
}

func (p *flakyPublisher) Publish(_ context.Context, message interface{}) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.failures > 0 {
		p.failures--
		return errors.New("broker unavailable")
	}
	p.got = append(p.got, message.(*NamespaceDeletedMessage).NamespaceName)
	return nil
}

func (p *flakyPublisher) published() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]string(nil), p.got...)
}

func (p *flakyPublisher) Connect(context.Context) error { return nil }
func (p *flakyPublisher) Close() error                  { return nil }

func TestRetryDeletionNotices_KeepsTryingThroughABrokerOutage(t *testing.T) {
	log := NewDeletionLog()
	log.Observe([]string{"gone"})
	log.Observe(nil)
	publisher := &flakyPublisher{failures: 2}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var failures atomic.Int32
	done := make(chan struct{})
	go func() {
		defer close(done)
		RetryDeletionNotices(ctx, publisher, log, time.Millisecond, func(error) { failures.Add(1) })
	}()

	require.Eventually(t, func() bool { return len(publisher.published()) == 1 }, 5*time.Second, time.Millisecond)
	cancel()
	<-done
	assert.Equal(t, []string{"gone"}, publisher.published())
	assert.EqualValues(t, 2, failures.Load())
	assert.Empty(t, owedNames(log))
}

// Keep the publisher interface honest if the stub drifts from it.
var (
	_ messaging.MessagePublisher = (*recordingPublisher)(nil)
	_ messaging.MessagePublisher = (*flakyPublisher)(nil)
)
