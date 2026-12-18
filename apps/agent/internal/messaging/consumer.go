// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

package messaging

import (
	"context"
	"fmt"
	"net"
	"net/url"
	"time"

	"github.com/go-logr/logr"
	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/silogen/agent/internal/config"
)

// MessageHandler processes a message. Return error to requeue.
type MessageHandler func(ctx context.Context, msg *RawMessage) error

// defaultRequeueBackoff is the pause before a failed message is delivered again.
const defaultRequeueBackoff = 2 * time.Second

// Consumer consumes messages from RabbitMQ.
type Consumer struct {
	amqpURL   string
	queueName string
	handler   MessageHandler
	logger    logr.Logger
	rawConn   net.Conn
	conn      *amqp.Connection
	channel   *amqp.Channel
	// requeueBackoff is how long a failed message waits before it goes back on the queue.
	requeueBackoff time.Duration
	connectTimeout time.Duration
}

// NewConsumer creates a consumer.
func NewConsumer(rabbitMqConfig config.RabbitMQConfig, handler MessageHandler, logger logr.Logger) *Consumer {
	encodedVHost := url.PathEscape(rabbitMqConfig.VHost)
	amqpURL := fmt.Sprintf("amqp://%s:%s@%s:%d/%s", rabbitMqConfig.User, rabbitMqConfig.Password, rabbitMqConfig.Host, rabbitMqConfig.Port, encodedVHost)

	return &Consumer{
		amqpURL:   amqpURL,
		queueName: rabbitMqConfig.Queue,
		handler:   handler,
		logger:    logger,

		requeueBackoff: defaultRequeueBackoff,
		connectTimeout: BrokerConnectionTimeout,
	}
}

// Start connects and consumes until context is canceled.
func (c *Consumer) Start(ctx context.Context) error {
	for {
		if err := ctx.Err(); err != nil {
			return err
		}

		if err := c.connectAndConsume(ctx); err != nil {
			c.logger.Error(err, "consumer error")
			c.close()
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(5 * time.Second):
			}
		}
	}
}

func (c *Consumer) connectAndConsume(ctx context.Context) error {
	timeout := c.connectTimeout
	if timeout <= 0 {
		timeout = BrokerConnectionTimeout
	}
	setupCtx, cancelSetup := context.WithTimeout(ctx, timeout)

	conn, rawConn, stopCancel, err := dialAMQPWithSetupContext(setupCtx, c.amqpURL)
	if err != nil {
		cancelSetup()
		return fmt.Errorf("connect failed: %w", err)
	}
	c.rawConn = rawConn
	c.conn = conn

	abortSetup := func() {
		c.close()
		stopCancel()
		cancelSetup()
	}

	ch, err := conn.Channel()
	if err != nil {
		setupErr := setupCtx.Err()
		abortSetup()
		if setupErr != nil {
			return fmt.Errorf("channel failed: %w", setupErr)
		}
		return fmt.Errorf("channel failed: %w", err)
	}
	c.channel = ch

	qos := DefaultQoSConfig()
	if qosErr := ch.Qos(qos.PrefetchCount, qos.PrefetchSize, qos.Global); qosErr != nil {
		setupErr := setupCtx.Err()
		abortSetup()
		if setupErr != nil {
			return fmt.Errorf("qos failed: %w", setupErr)
		}
		return fmt.Errorf("qos failed: %w", qosErr)
	}

	consumerCfg := DefaultConsumerConfig()
	deliveries, err := ch.Consume(
		c.queueName,
		consumerCfg.ConsumerTag,
		consumerCfg.AutoAck,
		consumerCfg.Exclusive,
		consumerCfg.NoLocal,
		consumerCfg.NoWait,
		consumerCfg.Args,
	)
	if err != nil {
		setupErr := setupCtx.Err()
		abortSetup()
		if setupErr != nil {
			return fmt.Errorf("consume failed: %w", setupErr)
		}
		return fmt.Errorf("consume failed: %w", err)
	}
	if !stopCancel() && setupCtx.Err() != nil {
		if rawConn != nil {
			_ = rawConn.Close()
		}
		c.close()
		cancelSetup()
		return fmt.Errorf("consume failed: %w", setupCtx.Err())
	}
	cancelSetup()

	c.logger.Info("consuming", "queue", c.queueName)
	return c.consumeLoop(ctx, conn, deliveries)
}

func (c *Consumer) consumeLoop(ctx context.Context, conn *amqp.Connection, deliveries <-chan amqp.Delivery) error {
	connClosed := conn.NotifyClose(make(chan *amqp.Error, 1))

	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case err := <-connClosed:
			return fmt.Errorf("connection closed: %v", err)
		case d, ok := <-deliveries:
			if !ok {
				return fmt.Errorf("channel closed")
			}
			c.handle(ctx, d)
		}
	}
}

func (c *Consumer) handle(ctx context.Context, d amqp.Delivery) {
	msg, err := ParseMessageEnvelope(d.Body)
	if err != nil {
		c.logger.Error(err, "parse failed")
		if nackErr := d.Nack(false, false); nackErr != nil {
			c.logger.Error(nackErr, "nack failed")
		}
		return
	}

	if err := c.handler(ctx, msg); err != nil {
		c.logger.Error(err, "handler failed", "type", msg.Type)
		// A requeued message comes straight back, so without a pause one that keeps failing
		// is retried in a tight loop against the API server. The pause makes it a slow retry;
		// it does not stop the message holding up the queue behind it. On shutdown the message
		// is left unacknowledged and returns to the queue when the channel closes.
		select {
		case <-ctx.Done():
			return
		case <-time.After(c.requeueBackoff):
		}
		if nackErr := d.Nack(false, true); nackErr != nil {
			c.logger.Error(nackErr, "nack failed")
		}
		return
	}

	if ackErr := d.Ack(false); ackErr != nil {
		c.logger.Error(ackErr, "ack failed")
	}
}

func (c *Consumer) close() {
	// Close the raw TCP socket first so AMQP Close cannot block waiting for Connection.Close-Ok
	// when the broker closed the channel or stopped responding.
	if c.rawConn != nil {
		_ = c.rawConn.Close()
		c.rawConn = nil
	}
	if c.channel != nil {
		_ = c.channel.Close()
		c.channel = nil
	}
	if c.conn != nil {
		_ = c.conn.Close()
		c.conn = nil
	}
}

// Close shuts down the consumer.
func (c *Consumer) Close() {
	c.close()
}
