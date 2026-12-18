// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package messaging

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"

	"github.com/go-logr/logr"
	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/silogen/agent/internal/config"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// recordingAcknowledger records the broker calls a delivery makes.
type recordingAcknowledger struct {
	mu    sync.Mutex
	calls []string
	at    []time.Time
}

func (r *recordingAcknowledger) record(call string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.calls = append(r.calls, call)
	r.at = append(r.at, time.Now())
}

func (r *recordingAcknowledger) Ack(uint64, bool) error { r.record("ack"); return nil }
func (r *recordingAcknowledger) Nack(_ uint64, _ bool, requeue bool) error {
	if requeue {
		r.record("nack-requeue")
	} else {
		r.record("nack-drop")
	}
	return nil
}
func (r *recordingAcknowledger) Reject(uint64, bool) error { r.record("reject"); return nil }

func newTestConsumer(handler MessageHandler, backoff time.Duration) *Consumer {
	return &Consumer{handler: handler, logger: logr.Discard(), requeueBackoff: backoff}
}

func deliveryOf(ack *recordingAcknowledger, body string) amqp.Delivery {
	return amqp.Delivery{Acknowledger: ack, Body: []byte(body)}
}

const validBody = `{"message_type":"workload"}`

func TestConsumerHandle_SuccessIsAcknowledged(t *testing.T) {
	ack := &recordingAcknowledger{}
	c := newTestConsumer(func(context.Context, *RawMessage) error { return nil }, time.Hour)

	c.handle(context.Background(), deliveryOf(ack, validBody))

	assert.Equal(t, []string{"ack"}, ack.calls)
}

func TestConsumerHandle_UnparseableMessageIsDroppedNotRequeued(t *testing.T) {
	ack := &recordingAcknowledger{}
	c := newTestConsumer(func(context.Context, *RawMessage) error {
		t.Error("handled a message that could not be parsed")
		return nil
	}, time.Hour)

	c.handle(context.Background(), deliveryOf(ack, `{"message_type":`))

	assert.Equal(t, []string{"nack-drop"}, ack.calls, "a message that can never parse would loop forever if requeued")
}

func TestConsumerHandle_FailedMessageWaitsThenIsRequeued(t *testing.T) {
	ack := &recordingAcknowledger{}
	c := newTestConsumer(func(context.Context, *RawMessage) error { return errors.New("not yet") }, 50*time.Millisecond)

	start := time.Now()
	c.handle(context.Background(), deliveryOf(ack, validBody))

	require.Equal(t, []string{"nack-requeue"}, ack.calls)
	assert.GreaterOrEqual(t, ack.at[0].Sub(start), 50*time.Millisecond,
		"the message went back on the queue without the pause, so a failing one is retried in a tight loop")
}

func TestConsumerHandle_ShutdownDuringTheBackoffLeavesTheMessageUnacknowledged(t *testing.T) {
	ack := &recordingAcknowledger{}
	c := newTestConsumer(func(context.Context, *RawMessage) error { return errors.New("not yet") }, time.Hour)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})

	go func() {
		c.handle(ctx, deliveryOf(ack, validBody))
		close(done)
	}()
	cancel()

	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("handle kept waiting after shutdown")
	}
	assert.Empty(t, ack.calls, "the broker redelivers an unacknowledged message when the channel closes")
}

func TestNewConsumer_PausesBeforeAFailedMessageIsRequeued(t *testing.T) {
	c := NewConsumer(config.RabbitMQConfig{
		Host: "localhost", Port: 5672, User: "user", Password: "password", VHost: "vh", Queue: "q",
	}, func(context.Context, *RawMessage) error { return nil }, logr.Discard())

	assert.Equal(t, defaultRequeueBackoff, c.requeueBackoff,
		"without the pause a failed message is requeued in a tight loop")
}
