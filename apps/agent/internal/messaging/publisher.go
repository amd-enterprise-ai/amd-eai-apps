// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package messaging

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/url"
	"time"

	"github.com/go-logr/logr"
	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/silogen/agent/internal/config"
)

// MessagePublisher defines the interface for publishing messages.
type MessagePublisher interface {
	Publish(ctx context.Context, message interface{}) error
	Connect(ctx context.Context) error
	Close() error
}

// Publisher publishes messages to RabbitMQ.
type Publisher struct {
	amqpURL   string
	queueName string
	userID    string // User ID to set in message properties (cluster UUID)
	logger    logr.Logger
	// sessionLock serializes Connect, Publish, and Close through a context-aware channel so
	// callers waiting on an in-flight Connect, Close, or stalled Publish still honor their own
	// context deadline without touching the active transport.
	sessionLock    chan struct{}
	rawConn        net.Conn
	conn           *amqp.Connection
	channel        *amqp.Channel
	connectTimeout time.Duration
	publishTimeout time.Duration
}

// NewPublisher creates a new publisher.
func NewPublisher(rabbitMqConfig config.RabbitMQConfig, logger logr.Logger) *Publisher {
	encodedVHost := url.PathEscape(rabbitMqConfig.VHost)
	amqpURL := fmt.Sprintf("amqp://%s:%s@%s:%d/%s", rabbitMqConfig.User, rabbitMqConfig.Password, rabbitMqConfig.Host, rabbitMqConfig.Port, encodedVHost)

	return &Publisher{
		amqpURL:        amqpURL,
		queueName:      rabbitMqConfig.Queue,
		userID:         rabbitMqConfig.User, // Store user ID to set in message properties
		logger:         logger,
		sessionLock:    make(chan struct{}, 1),
		connectTimeout: BrokerConnectionTimeout,
		publishTimeout: BrokerConnectionTimeout,
	}
}

func (p *Publisher) lockSession(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if p.sessionLock == nil {
		return nil
	}
	select {
	case p.sessionLock <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (p *Publisher) unlockSession() {
	if p.sessionLock != nil {
		<-p.sessionLock
	}
}

// Connect establishes connection to RabbitMQ.
func (p *Publisher) Connect(ctx context.Context) error {
	if err := p.lockSession(ctx); err != nil {
		return err
	}
	defer p.unlockSession()
	return p.connectLocked(ctx)
}

// dialAMQPWithSetupContext dials RabbitMQ and arms a context-driven transport close across the
// entire setup sequence (handshake, channel open, and queue/consumer setup). Closing the socket
// on setupCtx expiry cannot be undone when amqp091-go clears or refreshes read deadlines for
// heartbeats after handshake. Callers must invoke stopCancel once setup completes.
func dialAMQPWithSetupContext(setupCtx context.Context, amqpURL string) (*amqp.Connection, net.Conn, func() bool, error) {
	if err := setupCtx.Err(); err != nil {
		return nil, nil, nil, err
	}
	var rawConn net.Conn
	var stopCancel func() bool
	conn, err := amqp.DialConfig(amqpURL, amqp.Config{
		Heartbeat: 30 * time.Second,
		Locale:    "en_US",
		Dial: func(network, addr string) (net.Conn, error) {
			d := &net.Dialer{}
			c, dialErr := d.DialContext(setupCtx, network, addr)
			if dialErr != nil {
				return nil, dialErr
			}
			rawConn = c
			stopCancel = context.AfterFunc(setupCtx, func() {
				_ = c.Close()
			})
			return c, nil
		},
	})
	if err != nil {
		if rawConn != nil {
			_ = rawConn.Close()
		}
		if stopCancel != nil {
			stopCancel()
		}
		if setupCtx.Err() != nil {
			return nil, nil, nil, setupCtx.Err()
		}
		return nil, nil, nil, err
	}
	return conn, rawConn, stopCancel, nil
}

func (p *Publisher) abortSetupLocked(rawConn net.Conn, stopCancel func() bool) {
	// Close the underlying TCP socket before AMQP Close so an unresponsive broker cannot stall
	// cleanup waiting for Connection.Close-Ok past the setup deadline.
	if rawConn != nil {
		_ = rawConn.Close()
	}
	p.closeTransportLocked()
	if stopCancel != nil {
		stopCancel()
	}
}

func (p *Publisher) connectLocked(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	timeout := p.connectTimeout
	if timeout <= 0 {
		timeout = BrokerConnectionTimeout
	}
	setupCtx, cancelSetup := context.WithTimeout(ctx, timeout)
	defer cancelSetup()

	// Tear down any previous raw TCP transport directly before closing AMQP handles so a
	// half-dead session (e.g. broker closed only the channel and ignores Connection.Close)
	// cannot block reconnect past the setup deadline waiting for Connection.Close-Ok.
	if p.rawConn != nil {
		_ = p.rawConn.Close()
	}
	p.closeTransportLocked()

	conn, rawConn, stopCancel, err := dialAMQPWithSetupContext(setupCtx, p.amqpURL)
	if err != nil {
		return fmt.Errorf("connect failed: %w", err)
	}
	p.rawConn = rawConn
	p.conn = conn

	ch, err := conn.Channel()
	if err != nil {
		p.abortSetupLocked(rawConn, stopCancel)
		if setupCtx.Err() != nil {
			return fmt.Errorf("channel failed: %w", setupCtx.Err())
		}
		return fmt.Errorf("channel failed: %w", err)
	}
	p.channel = ch

	queueCfg := DefaultQueueConfig()
	_, err = ch.QueueDeclare(
		p.queueName,
		queueCfg.Durable,
		queueCfg.AutoDelete,
		queueCfg.Exclusive,
		queueCfg.NoWait,
		queueCfg.Args,
	)
	if err != nil {
		p.abortSetupLocked(rawConn, stopCancel)
		if setupCtx.Err() != nil {
			return fmt.Errorf("queue declare failed: %w", setupCtx.Err())
		}
		return fmt.Errorf("queue declare failed: %w", err)
	}

	if !stopCancel() && setupCtx.Err() != nil {
		p.abortSetupLocked(rawConn, nil)
		return fmt.Errorf("connect failed: %w", setupCtx.Err())
	}

	p.logger.Info("publisher connected", "queue", p.queueName)
	return nil
}

func (p *Publisher) closeTransportLocked() {
	if p.channel != nil {
		_ = p.channel.Close()
		p.channel = nil
	}
	if p.conn != nil {
		_ = p.conn.Close()
		p.conn = nil
	}
	p.rawConn = nil
}

func (p *Publisher) isHealthy() bool {
	return p.conn != nil && p.channel != nil &&
		!p.conn.IsClosed() && !p.channel.IsClosed()
}

// Publish publishes a message to the queue.
func (p *Publisher) Publish(ctx context.Context, message interface{}) error {
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("publish failed: %w", err)
	}

	// Bound every publish with a per-call timeout (preserving any shorter caller deadline) so a
	// caller passing a lifetime context cannot hold sessionLock indefinitely against a wedged broker.
	timeout := p.publishTimeout
	if timeout <= 0 {
		timeout = BrokerConnectionTimeout
	}
	pubCtx, cancelPublish := context.WithTimeout(ctx, timeout)
	defer cancelPublish()

	msgBytes, err := json.Marshal(message)
	if err != nil {
		return fmt.Errorf("marshal failed: %w", err)
	}

	var envelope MessageEnvelope
	var msgType string
	if err = json.Unmarshal(msgBytes, &envelope); err == nil {
		msgType = string(envelope.MessageType)
	}

	if lockErr := p.lockSession(pubCtx); lockErr != nil {
		return fmt.Errorf("publish failed: %w", lockErr)
	}
	defer p.unlockSession()

	if !p.isHealthy() {
		p.logger.Info("rabbitmq session unhealthy; reconnecting", "queue", p.queueName)
		if connectErr := p.connectLocked(pubCtx); connectErr != nil {
			return connectErr
		}
	}

	if ctxErr := pubCtx.Err(); ctxErr != nil {
		return fmt.Errorf("publish failed: %w", ctxErr)
	}

	// Only arm transport interruption after rejecting pre-canceled contexts, so a caller with an
	// already-canceled context never closes the shared connection while an in-flight write blocked
	// on a stalled broker still unblocks when its context expires.
	var stopWriteCancel func() bool
	var cancelDone chan struct{}
	if p.rawConn != nil {
		rawConn := p.rawConn
		cancelDone = make(chan struct{})
		stopWriteCancel = context.AfterFunc(pubCtx, func() {
			defer close(cancelDone)
			if deadlineErr := rawConn.SetWriteDeadline(time.Now()); deadlineErr != nil {
				p.logger.V(1).Info("failed to set write deadline during publish cancellation", "error", deadlineErr)
			}
			_ = rawConn.Close()
		})
	}

	err = p.channel.PublishWithContext(
		pubCtx,
		"",          // exchange
		p.queueName, // routing key
		false,       // mandatory
		false,       // immediate
		amqp.Publishing{
			ContentType:  "application/json",
			Body:         msgBytes,
			DeliveryMode: amqp.Persistent,
			Timestamp:    time.Now(),
			UserId:       p.userID,
		},
	)
	if stopWriteCancel != nil && !stopWriteCancel() {
		// Join the callback and retire the aborted session before releasing sessionLock so
		// neither the callback nor a half-closed transport can affect the next caller.
		<-cancelDone
		p.closeTransportLocked()
	}

	if err != nil {
		p.logger.Error(err, "publish failed", "type", msgType, "queue", p.queueName)
		if pubCtx.Err() != nil {
			return fmt.Errorf("publish failed: %w", pubCtx.Err())
		}
		return fmt.Errorf("publish failed: %w", err)
	}

	p.logger.Info("message published", "type", msgType, "queue", p.queueName)
	return nil
}

// Close closes the publisher connection.
func (p *Publisher) Close() error {
	if p.sessionLock != nil {
		p.sessionLock <- struct{}{}
		defer func() { <-p.sessionLock }()
	}

	var errs []error
	if p.channel != nil {
		if err := p.channel.Close(); err != nil {
			errs = append(errs, fmt.Errorf("channel close failed: %w", err))
		}
		p.channel = nil
	}
	if p.conn != nil {
		if err := p.conn.Close(); err != nil {
			errs = append(errs, fmt.Errorf("connection close failed: %w", err))
		}
		p.conn = nil
	}
	p.rawConn = nil
	if len(errs) > 0 {
		return fmt.Errorf("close errors: %v", errs)
	}
	return nil
}
