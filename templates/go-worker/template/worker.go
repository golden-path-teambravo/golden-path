package main

import (
	"context"
	"time"
)

// Message is one message taken from the queue.
type Message struct {
	ID            string
	Body          string
	ReceiptHandle string
}

// Queue is the part of SQS the worker uses, so tests can use a fake queue.
type Queue interface {
	Receive(ctx context.Context) ([]Message, error)
	Delete(ctx context.Context, receiptHandle string) error
}

// Handler processes one message. Returning an error leaves the message on
// the queue: SQS makes it visible again for a retry, and after repeated
// failures moves it to the dead-letter queue.
type Handler func(ctx context.Context, msg Message) error

var retryDelay = 5 * time.Second

// Run receives and processes messages until ctx is cancelled.
func Run(ctx context.Context, q Queue, handle Handler) {
	for ctx.Err() == nil {
		messages, err := q.Receive(ctx)
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			logger.Error("receive failed, retrying", "retry_in", retryDelay.String(), "error", err.Error())
			wait(ctx, retryDelay)
			continue
		}

		for _, msg := range messages {
			// After shutdown starts, leave the rest of the batch on the queue.
			if ctx.Err() != nil {
				return
			}
			process(ctx, q, handle, msg)
		}
	}
}

// process handles one message and deletes it only if handling succeeded.
func process(ctx context.Context, q Queue, handle Handler, msg Message) {
	// Finish a message that has started, even if shutdown begins meanwhile.
	work := context.WithoutCancel(ctx)

	started := time.Now()

	if err := handle(work, msg); err != nil {
		logger.Error("message failed, left on the queue to retry", "message_id", msg.ID, "error", err.Error())
		return
	}

	if err := q.Delete(work, msg.ReceiptHandle); err != nil {
		logger.Warn("message processed but not deleted, it may be processed again", "message_id", msg.ID, "error", err.Error())
		return
	}

	logger.Info("message processed", "message_id", msg.ID,
		"duration_ms", float64(time.Since(started).Microseconds())/1000)
}

func wait(ctx context.Context, d time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(d):
	}
}
