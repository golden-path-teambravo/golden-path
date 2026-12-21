package main

import (
	"context"
	"log"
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
			log.Printf("receive failed, retrying in %s: %v", retryDelay, err)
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

	if err := handle(work, msg); err != nil {
		log.Printf("message %s failed, leaving it on the queue to retry: %v", msg.ID, err)
		return
	}

	if err := q.Delete(work, msg.ReceiptHandle); err != nil {
		log.Printf("message %s processed but not deleted, it may be processed again: %v", msg.ID, err)
	}
}

func wait(ctx context.Context, d time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(d):
	}
}
