// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package messaging

import (
	"context"
	"encoding/binary"
	"io"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/silogen/agent/internal/config"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
)

func TestNewPublisher(t *testing.T) {
	logger := zap.New()
	cfg := config.RabbitMQConfig{
		Host:     "localhost",
		Port:     5672,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}
	publisher := NewPublisher(cfg, logger)

	assert.NotNil(t, publisher)
	assert.Equal(t, "test_queue", publisher.queueName)
	assert.NotEmpty(t, publisher.amqpURL)
}

func TestPublisher_Close_NoConnection(t *testing.T) {
	logger := zap.New()
	cfg := config.RabbitMQConfig{
		Host:     "localhost",
		Port:     5672,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}
	publisher := NewPublisher(cfg, logger)

	err := publisher.Close()
	assert.NoError(t, err)
}

type publishProbe struct {
	MessageType MessageType `json:"message_type"`
}

func TestPublisher_Publish_WithoutBroker(t *testing.T) {
	logger := zap.New()
	cfg := config.RabbitMQConfig{
		Host:     "localhost",
		Port:     5672,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}
	publisher := NewPublisher(cfg, logger)

	err := publisher.Publish(context.Background(), publishProbe{MessageType: MessageTypeHeartbeat})
	assert.Error(t, err)
	errStr := err.Error()
	assert.True(t,
		strings.Contains(errStr, "connect failed") ||
			strings.Contains(errStr, "queue declare failed") ||
			strings.Contains(errStr, "channel failed"),
		"unexpected error: %s", errStr)
}

func TestPublisher_Connect_UnresponsiveBrokerRespectsContextDeadline(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	defer ln.Close()

	// Accept the TCP connection and hold it open without sending AMQP frames.
	accepted := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr == nil {
			accepted <- conn
		}
	}()
	defer func() {
		select {
		case conn := <-accepted:
			_ = conn.Close()
		default:
		}
	}()

	addr := ln.Addr().(*net.TCPAddr)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     addr.Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())

	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()

	start := time.Now()
	connectErr := publisher.Connect(ctx)
	elapsed := time.Since(start)

	require.ErrorIs(t, connectErr, context.DeadlineExceeded)
	assert.Less(t, elapsed, 2*time.Second, "Connect hung past the context deadline on a silent TCP peer")
}

func writeAMQPFrame(w io.Writer, frameType byte, channel uint16, payload []byte) error {
	var hdr [7]byte
	hdr[0] = frameType
	binary.BigEndian.PutUint16(hdr[1:3], channel)
	binary.BigEndian.PutUint32(hdr[3:7], uint32(len(payload)))
	if _, err := w.Write(hdr[:]); err != nil {
		return err
	}
	if len(payload) > 0 {
		if _, err := w.Write(payload); err != nil {
			return err
		}
	}
	_, err := w.Write([]byte{0xCE})
	return err
}

func readAMQPFrame(r io.Reader) error {
	var hdr [7]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return err
	}
	size := binary.BigEndian.Uint32(hdr[3:7])
	buf := make([]byte, size+1)
	_, err := io.ReadFull(r, buf)
	return err
}

// startPostHandshakeStallingBroker completes the AMQP 0-9-1 handshake (Connection.Start,
// Connection.Tune, Connection.Open-Ok) so amqp091-go clears its dial deadline and starts
// heartbeats, then stalls on Channel.Open while continuing to send heartbeat frames.
func completeAMQPHandshake(conn net.Conn, heartbeatSec uint16) error {
	proto := make([]byte, 8)
	if _, err := io.ReadFull(conn, proto); err != nil {
		return err
	}
	// Connection.Start (class 10, method 10)
	startPayload := []byte{
		0, 10, 0, 10,
		0, 9, // AMQP 0-9
		0, 0, 0, 0, // empty server-properties table
		0, 0, 0, 5, 'P', 'L', 'A', 'I', 'N',
		0, 0, 0, 5, 'e', 'n', '_', 'U', 'S',
	}
	if err := writeAMQPFrame(conn, 1, 0, startPayload); err != nil {
		return err
	}
	// Read Connection.Start-Ok
	if err := readAMQPFrame(conn); err != nil {
		return err
	}
	// Connection.Tune (class 10, method 30): channel-max=0, frame-max=131072
	tunePayload := make([]byte, 12)
	binary.BigEndian.PutUint16(tunePayload[0:2], 10)
	binary.BigEndian.PutUint16(tunePayload[2:4], 30)
	binary.BigEndian.PutUint16(tunePayload[4:6], 0)
	binary.BigEndian.PutUint32(tunePayload[6:10], 131072)
	binary.BigEndian.PutUint16(tunePayload[10:12], heartbeatSec)
	if err := writeAMQPFrame(conn, 1, 0, tunePayload); err != nil {
		return err
	}
	// Read Connection.Tune-Ok and Connection.Open
	for range 2 {
		if err := readAMQPFrame(conn); err != nil {
			return err
		}
	}
	// Connection.Open-Ok (class 10, method 41)
	return writeAMQPFrame(conn, 1, 0, []byte{0, 10, 0, 41, 0})
}

func startPostHandshakeStallingBroker(t *testing.T) int {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		defer conn.Close()

		if completeAMQPHandshake(conn, 1) != nil {
			return
		}

		// Stall on Channel.Open while emitting periodic heartbeats.
		ticker := time.NewTicker(50 * time.Millisecond)
		defer ticker.Stop()
		for range ticker.C {
			if writeAMQPFrame(conn, 8, 0, nil) != nil {
				return
			}
		}
	}()

	return ln.Addr().(*net.TCPAddr).Port
}

func TestPublisher_Connect_PostHandshakeStallRespectsConnectTimeout(t *testing.T) {
	port := startPostHandshakeStallingBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.connectTimeout = 150 * time.Millisecond
	defer publisher.Close()

	start := time.Now()
	err := publisher.Connect(context.Background())
	elapsed := time.Since(start)

	require.ErrorIs(t, err, context.DeadlineExceeded)
	assert.Contains(t, err.Error(), "channel failed")
	assert.Less(t, elapsed, 2*time.Second, "post-handshake stall hung past connectTimeout")
}

func TestConsumer_ConnectAndConsume_PostHandshakeStallRespectsConnectTimeout(t *testing.T) {
	port := startPostHandshakeStallingBroker(t)
	consumer := NewConsumer(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, func(context.Context, *RawMessage) error { return nil }, zap.New())
	consumer.connectTimeout = 150 * time.Millisecond
	defer consumer.Close()

	start := time.Now()
	err := consumer.connectAndConsume(context.Background())
	elapsed := time.Since(start)

	require.ErrorIs(t, err, context.DeadlineExceeded)
	assert.Contains(t, err.Error(), "channel failed")
	assert.Less(t, elapsed, 2*time.Second, "consumer post-handshake stall hung past connectTimeout")
}

func TestPublisher_Connect_UnsupportedSASLClosesTCPTransport(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	peerClosed := make(chan struct{}, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		defer conn.Close()

		proto := make([]byte, 8)
		if _, readErr := io.ReadFull(conn, proto); readErr != nil {
			return
		}
		// Offer only EXTERNAL so amqp091-go's PLAIN auth fails after TCP connect.
		startPayload := []byte{
			0, 10, 0, 10,
			0, 9,
			0, 0, 0, 0,
			0, 0, 0, 8, 'E', 'X', 'T', 'E', 'R', 'N', 'A', 'L',
			0, 0, 0, 5, 'e', 'n', '_', 'U', 'S',
		}
		if writeAMQPFrame(conn, 1, 0, startPayload) != nil {
			return
		}
		// Wait for client to close TCP.
		buf := make([]byte, 16)
		for {
			if _, readErr := conn.Read(buf); readErr != nil {
				peerClosed <- struct{}{}
				return
			}
		}
	}()

	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.connectTimeout = 150 * time.Millisecond
	defer publisher.Close()

	err = publisher.Connect(context.Background())
	require.Error(t, err)
	assert.Contains(t, err.Error(), "connect failed")

	select {
	case <-peerClosed:
	case <-time.After(time.Second):
		t.Fatal("TCP connection remained open after unsupported SASL Connect failure")
	}
}

func TestPublisher_Connect_RejectedQueueDeclareWithSilentCloseRespectsSetupBudget(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	peerClosed := make(chan struct{}, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		defer conn.Close()

		if completeAMQPHandshake(conn, 30) != nil {
			return
		}
		// Read Channel.Open on channel 1 and reply Channel.Open-Ok (class 20, method 11).
		if readAMQPFrame(conn) != nil {
			return
		}
		if writeAMQPFrame(conn, 1, 1, []byte{0, 20, 0, 11, 0, 0, 0, 0}) != nil {
			return
		}
		// Read Queue.Declare on channel 1 and reject with Channel.Close (406 PRECONDITION_FAILED).
		if readAMQPFrame(conn) != nil {
			return
		}
		replyText := "PRECONDITION_FAILED"
		closePayload := make([]byte, 0, 11+len(replyText))
		closePayload = append(closePayload, 0, 20, 0, 40) // Channel.Close
		closePayload = append(closePayload, 0x01, 0x96)   // 406
		closePayload = append(closePayload, byte(len(replyText)))
		closePayload = append(closePayload, replyText...)
		closePayload = append(closePayload, 0, 50, 0, 10) // Queue.Declare
		if writeAMQPFrame(conn, 1, 1, closePayload) != nil {
			return
		}
		// Never answer Connection.Close; wait for client to drop the TCP socket.
		buf := make([]byte, 64)
		for {
			if _, readErr := conn.Read(buf); readErr != nil {
				peerClosed <- struct{}{}
				return
			}
		}
	}()

	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.connectTimeout = 150 * time.Millisecond
	defer publisher.Close()

	start := time.Now()
	err = publisher.Connect(context.Background())
	elapsed := time.Since(start)

	require.Error(t, err)
	assert.Contains(t, err.Error(), "queue declare failed")
	assert.Less(t, elapsed, 150*time.Millisecond, "cleanup after rejected Queue.Declare exceeded setup budget")

	select {
	case <-peerClosed:
	case <-time.After(time.Second):
		t.Fatal("TCP connection remained open after rejected Queue.Declare cleanup")
	}
}

func TestConsumer_ConnectAndConsume_PreservesBrokerQoSRejectionError(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		defer conn.Close()

		if completeAMQPHandshake(conn, 30) != nil {
			return
		}
		// Channel.Open -> Channel.Open-Ok
		if readAMQPFrame(conn) != nil {
			return
		}
		if writeAMQPFrame(conn, 1, 1, []byte{0, 20, 0, 11, 0, 0, 0, 0}) != nil {
			return
		}
		// Basic.Qos -> Channel.Close (406 PRECONDITION_FAILED)
		if readAMQPFrame(conn) != nil {
			return
		}
		replyText := "PRECONDITION_FAILED"
		closePayload := make([]byte, 0, 11+len(replyText))
		closePayload = append(closePayload, 0, 20, 0, 40)
		closePayload = append(closePayload, 0x01, 0x96)
		closePayload = append(closePayload, byte(len(replyText)))
		closePayload = append(closePayload, replyText...)
		closePayload = append(closePayload, 0, 60, 0, 10) // Basic.Qos
		_ = writeAMQPFrame(conn, 1, 1, closePayload)
	}()

	consumer := NewConsumer(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, func(context.Context, *RawMessage) error { return nil }, zap.New())
	consumer.connectTimeout = 500 * time.Millisecond
	defer consumer.Close()

	err = consumer.connectAndConsume(context.Background())
	require.Error(t, err)
	assert.NotErrorIs(t, err, context.Canceled, "setup cleanup must not mask the broker QoS rejection")
	assert.Contains(t, err.Error(), "PRECONDITION_FAILED")
}

func TestPublisher_Publish_PreCanceledContextLeavesHealthyConnectionOpen(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	peerEOF := make(chan struct{}, 1)
	serverConnCh := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		serverConnCh <- conn
		defer conn.Close()

		if completeAMQPHandshake(conn, 30) != nil {
			return
		}
		// Channel.Open -> Channel.Open-Ok
		if readAMQPFrame(conn) != nil {
			return
		}
		if writeAMQPFrame(conn, 1, 1, []byte{0, 20, 0, 11, 0, 0, 0, 0}) != nil {
			return
		}
		// Queue.Declare -> Queue.Declare-Ok (class 50, method 11)
		if readAMQPFrame(conn) != nil {
			return
		}
		qName := "test_queue"
		declareOk := make([]byte, 0, 13+len(qName))
		declareOk = append(declareOk, 0, 50, 0, 11)
		declareOk = append(declareOk, byte(len(qName)))
		declareOk = append(declareOk, qName...)
		declareOk = append(declareOk, 0, 0, 0, 0, 0, 0, 0, 0) // message-count=0, consumer-count=0
		if writeAMQPFrame(conn, 1, 1, declareOk) != nil {
			return
		}

		buf := make([]byte, 64)
		for {
			if _, readErr := conn.Read(buf); readErr != nil {
				peerEOF <- struct{}{}
				return
			}
		}
	}()

	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))

	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()

	err = publisher.Publish(canceledCtx, publishProbe{MessageType: MessageTypeHeartbeat})
	require.ErrorIs(t, err, context.Canceled)
	assert.True(t, publisher.isHealthy(), "a pre-canceled publish must not tear down the shared healthy connection")

	select {
	case <-peerEOF:
		t.Fatal("broker saw peer EOF after pre-canceled publish")
	case <-time.After(100 * time.Millisecond):
	}

	// Close the fake broker socket before publisher.Close so AMQP Connection.Close does not wait
	// for a Connection.Close-Ok reply that this minimal broker does not send.
	_ = (<-serverConnCh).Close()
}

func startReadyThenSilentBroker(t *testing.T) (int, chan net.Conn) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	serverConnCh := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		serverConnCh <- conn

		if completeAMQPHandshake(conn, 30) != nil {
			return
		}
		if readAMQPFrame(conn) != nil {
			return
		}
		if writeAMQPFrame(conn, 1, 1, []byte{0, 20, 0, 11, 0, 0, 0, 0}) != nil {
			return
		}
		if readAMQPFrame(conn) != nil {
			return
		}
		qName := "test_queue"
		declareOk := make([]byte, 0, 13+len(qName))
		declareOk = append(declareOk, 0, 50, 0, 11)
		declareOk = append(declareOk, byte(len(qName)))
		declareOk = append(declareOk, qName...)
		declareOk = append(declareOk, 0, 0, 0, 0, 0, 0, 0, 0)
		_ = writeAMQPFrame(conn, 1, 1, declareOk)
		// Intentionally stop reading from conn so writes block once TCP buffers fill and
		// Connection.Close is never acknowledged.
	}()

	return ln.Addr().(*net.TCPAddr).Port, serverConnCh
}

func TestPublisher_Connect_PreCanceledLeavesExistingConnectionOpen(t *testing.T) {
	port, serverConnCh := startReadyThenSilentBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))
	serverConn := <-serverConnCh
	defer serverConn.Close()

	canceledCtx, cancel := context.WithCancel(context.Background())
	cancel()

	start := time.Now()
	err := publisher.Connect(canceledCtx)
	elapsed := time.Since(start)

	require.ErrorIs(t, err, context.Canceled)
	assert.Less(t, elapsed, 200*time.Millisecond, "pre-canceled Connect must not wait on closing the existing session")
	assert.True(t, publisher.isHealthy(), "pre-canceled Connect must leave the existing healthy session untouched")

	// Close the fake broker socket before deferred publisher.Close.
	_ = serverConn.Close()
}

func TestPublisher_Publish_WriteStallAfterSetupRespectsContextDeadline(t *testing.T) {
	port, serverConnCh := startReadyThenSilentBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))
	serverConn := <-serverConnCh
	defer serverConn.Close()

	// Large payload fills loopback TCP buffers so PublishWithContext blocks on write because the
	// broker stopped reading after Queue.Declare-Ok.
	largePayload := struct {
		MessageType MessageType `json:"message_type"`
		Padding     string      `json:"padding"`
	}{
		MessageType: MessageTypeHeartbeat,
		Padding:     strings.Repeat("x", 16*1024*1024),
	}

	ctx, cancel := context.WithTimeout(context.Background(), 250*time.Millisecond)
	defer cancel()

	start := time.Now()
	err := publisher.Publish(ctx, largePayload)
	elapsed := time.Since(start)

	require.ErrorIs(t, err, context.DeadlineExceeded)
	assert.Less(t, elapsed, 2*time.Second, "stalled write after setup hung past context deadline")
}

func TestPublisher_Connect_ReconnectAfterChannelCloseDoesNotWaitForConnectionCloseOk(t *testing.T) {
	port, serverConnCh := startReadyThenSilentBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.connectTimeout = 100 * time.Millisecond
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))
	serverConn := <-serverConnCh
	defer serverConn.Close()

	// Broker closes only channel 1 while keeping TCP open and ignoring Connection.Close.
	replyText := "CHANNEL_CLOSED"
	closePayload := make([]byte, 0, 11+len(replyText))
	closePayload = append(closePayload, 0, 20, 0, 40) // Channel.Close
	closePayload = append(closePayload, 0x01, 0x94)   // 404
	closePayload = append(closePayload, byte(len(replyText)))
	closePayload = append(closePayload, replyText...)
	closePayload = append(closePayload, 0, 0, 0, 0)
	require.NoError(t, writeAMQPFrame(serverConn, 1, 1, closePayload))

	require.Eventually(t, func() bool {
		return !publisher.isHealthy()
	}, time.Second, 5*time.Millisecond)

	// Reconnect with a tight 100ms budget must tear down the old transport immediately rather
	// than waiting for Connection.Close-Ok.
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()

	start := time.Now()
	err := publisher.Connect(ctx)
	elapsed := time.Since(start)

	require.Error(t, err)
	assert.Less(t, elapsed, 300*time.Millisecond, "reconnect waited for Connection.Close-Ok on half-dead session")
}

func TestPublisher_Publish_QueuedDeadlineDoesNotCloseActiveWriterSocket(t *testing.T) {
	port, serverConnCh := startReadyThenSilentBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))
	serverConn := <-serverConnCh
	defer serverConn.Close()

	largePayload := struct {
		MessageType MessageType `json:"message_type"`
		Padding     string      `json:"padding"`
	}{
		MessageType: MessageTypeHeartbeat,
		Padding:     strings.Repeat("x", 16*1024*1024),
	}

	// Writer A starts an uncanceled publish that blocks once loopback TCP buffers fill.
	writerADone := make(chan error, 1)
	go func() {
		writerADone <- publisher.Publish(context.Background(), largePayload)
	}()

	// Wait until Writer A is holding the session lock.
	require.Eventually(t, func() bool {
		return len(publisher.sessionLock) == 1
	}, time.Second, 5*time.Millisecond)

	// Writer B queues behind Writer A with a short deadline and must time out cleanly without
	// closing the socket underneath Writer A.
	ctxB, cancelB := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancelB()
	errB := publisher.Publish(ctxB, publishProbe{MessageType: MessageTypeHeartbeat})
	require.ErrorIs(t, errB, context.DeadlineExceeded)
	assert.True(t, publisher.isHealthy(), "queued publish deadline closed socket under active writer")

	// Now drain reads from the broker so Writer A can finish cleanly on the intact socket.
	drainDone := make(chan struct{})
	go func() {
		defer close(drainDone)
		_, _ = io.Copy(io.Discard, serverConn)
	}()

	select {
	case errA := <-writerADone:
		require.NoError(t, errA, "active uncanceled writer failed after queued caller timed out")
	case <-time.After(5 * time.Second):
		t.Fatal("active writer did not complete after broker resumed reading")
	}

	_ = serverConn.Close()
	<-drainDone
}

func TestPublisher_Publish_RespectsDeadlineWhileConnectHoldsSession(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	accepted := make(chan net.Conn, 1)
	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr == nil {
			accepted <- conn
		}
	}()
	t.Cleanup(func() {
		select {
		case conn := <-accepted:
			_ = conn.Close()
		default:
		}
	})

	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.connectTimeout = 2 * time.Second
	defer publisher.Close()

	connectCtx, cancelConnect := context.WithCancel(context.Background())
	defer cancelConnect()
	connectDone := make(chan error, 1)
	go func() {
		connectDone <- publisher.Connect(connectCtx)
	}()

	require.Eventually(t, func() bool {
		return len(publisher.sessionLock) == 1
	}, time.Second, 5*time.Millisecond)

	publishCtx, cancelPublish := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancelPublish()

	start := time.Now()
	pubErr := publisher.Publish(publishCtx, publishProbe{MessageType: MessageTypeHeartbeat})
	elapsed := time.Since(start)

	require.ErrorIs(t, pubErr, context.DeadlineExceeded)
	assert.Less(t, elapsed, 300*time.Millisecond, "Publish outlived its deadline waiting for Connect to release session")

	cancelConnect()
	<-connectDone
}

func TestPublisher_Publish_UnboundedContextStillTimesOutOnWriteStall(t *testing.T) {
	port, serverConnCh := startReadyThenSilentBroker(t)
	publisher := NewPublisher(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, zap.New())
	publisher.publishTimeout = 150 * time.Millisecond
	defer publisher.Close()

	require.NoError(t, publisher.Connect(context.Background()))
	serverConn := <-serverConnCh
	defer serverConn.Close()

	largePayload := struct {
		MessageType MessageType `json:"message_type"`
		Padding     string      `json:"padding"`
	}{
		MessageType: MessageTypeHeartbeat,
		Padding:     strings.Repeat("x", 16*1024*1024),
	}

	start := time.Now()
	err := publisher.Publish(context.Background(), largePayload)
	elapsed := time.Since(start)

	require.ErrorIs(t, err, context.DeadlineExceeded)
	assert.Less(t, elapsed, 2*time.Second, "unbounded-context Publish held sessionLock past publishTimeout")
}

func TestConsumer_Close_DoesNotWaitForConnectionCloseOk(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	go func() {
		conn, acceptErr := ln.Accept()
		if acceptErr != nil {
			return
		}
		defer conn.Close()

		proto := make([]byte, 8)
		if _, readErr := io.ReadFull(conn, proto); readErr != nil {
			return
		}
		startPayload := []byte{
			0, 10, 0, 10, 0, 9, 0, 0, 0, 0,
			0, 0, 0, 5, 'P', 'L', 'A', 'I', 'N',
			0, 0, 0, 5, 'e', 'n', '_', 'U', 'S',
		}
		if writeAMQPFrame(conn, 1, 0, startPayload) != nil || readAMQPFrame(conn) != nil {
			return
		}
		tunePayload := make([]byte, 12)
		binary.BigEndian.PutUint16(tunePayload[0:2], 10)
		binary.BigEndian.PutUint16(tunePayload[2:4], 30)
		binary.BigEndian.PutUint16(tunePayload[4:6], 0)
		binary.BigEndian.PutUint32(tunePayload[6:10], 131072)
		binary.BigEndian.PutUint16(tunePayload[10:12], 30)
		if writeAMQPFrame(conn, 1, 0, tunePayload) != nil || readAMQPFrame(conn) != nil || readAMQPFrame(conn) != nil {
			return
		}
		if writeAMQPFrame(conn, 1, 0, []byte{0, 10, 0, 41, 0}) != nil {
			return
		}
		// Channel.Open -> Channel.Open-Ok
		if readAMQPFrame(conn) != nil || writeAMQPFrame(conn, 1, 1, []byte{0, 20, 0, 11, 0, 0, 0, 0}) != nil {
			return
		}
		// Basic.Qos -> Basic.Qos-Ok (class 60, method 11)
		if readAMQPFrame(conn) != nil || writeAMQPFrame(conn, 1, 1, []byte{0, 60, 0, 11}) != nil {
			return
		}
		// Basic.Consume -> Basic.Consume-Ok (class 60, method 21, consumer-tag="ctag")
		if readAMQPFrame(conn) != nil || writeAMQPFrame(conn, 1, 1, []byte{0, 60, 0, 21, 4, 'c', 't', 'a', 'g'}) != nil {
			return
		}
		// Now close only channel 1 while ignoring Connection.Close.
		replyText := "CHANNEL_CLOSED"
		closePayload := make([]byte, 0, 11+len(replyText))
		closePayload = append(closePayload, 0, 20, 0, 40, 0x01, 0x94, byte(len(replyText)))
		closePayload = append(closePayload, replyText...)
		closePayload = append(closePayload, 0, 0, 0, 0)
		_ = writeAMQPFrame(conn, 1, 1, closePayload)

		// Hold TCP open until client drops it.
		_, _ = io.Copy(io.Discard, conn)
	}()

	consumer := NewConsumer(config.RabbitMQConfig{
		Host:     "127.0.0.1",
		Port:     ln.Addr().(*net.TCPAddr).Port,
		VHost:    "vh_test",
		Queue:    "test_queue",
		User:     "user",
		Password: "pass",
	}, func(context.Context, *RawMessage) error { return nil }, zap.New())

	err = consumer.connectAndConsume(context.Background())
	require.Error(t, err)

	start := time.Now()
	consumer.close()
	elapsed := time.Since(start)

	assert.Less(t, elapsed, 200*time.Millisecond, "consumer.close() hung waiting for Connection.Close-Ok")
}
