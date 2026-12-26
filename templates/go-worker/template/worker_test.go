package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

// fakeQueue returns prepared batches, then cancels the run once they are used up.
type fakeQueue struct {
	batches  [][]Message
	errs     []error
	deleted  []string
	received int
	stop     context.CancelFunc
}

func (q *fakeQueue) Receive(ctx context.Context) ([]Message, error) {
	q.received++
	if len(q.errs) > 0 {
		err := q.errs[0]
		q.errs = q.errs[1:]
		return nil, err
	}
	if len(q.batches) == 0 {
		q.stop()
		return nil, ctx.Err()
	}
	batch := q.batches[0]
	q.batches = q.batches[1:]
	return batch, nil
}

func (q *fakeQueue) Delete(ctx context.Context, receiptHandle string) error {
	q.deleted = append(q.deleted, receiptHandle)
	return nil
}

func run(t *testing.T, q *fakeQueue, handle Handler) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	q.stop = cancel

	done := make(chan struct{})
	go func() {
		Run(ctx, q, handle)
		close(done)
	}()

	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("worker did not stop")
	}
}

func TestProcessedMessageIsDeleted(t *testing.T) {
	q := &fakeQueue{batches: [][]Message{{{ID: "1", Body: "hello", ReceiptHandle: "r1"}}}}

	run(t, q, func(ctx context.Context, msg Message) error { return nil })

	if len(q.deleted) != 1 || q.deleted[0] != "r1" {
		t.Fatalf("expected r1 to be deleted, got %v", q.deleted)
	}
}

func TestFailedMessageIsNotDeleted(t *testing.T) {
	q := &fakeQueue{batches: [][]Message{{
		{ID: "1", ReceiptHandle: "bad"},
		{ID: "2", ReceiptHandle: "good"},
	}}}

	run(t, q, func(ctx context.Context, msg Message) error {
		if msg.ID == "1" {
			return errors.New("processing failed")
		}
		return nil
	})

	if len(q.deleted) != 1 || q.deleted[0] != "good" {
		t.Fatalf("expected only the successful message to be deleted, got %v", q.deleted)
	}
}

func TestReceiveErrorIsRetried(t *testing.T) {
	retryDelay = time.Millisecond
	q := &fakeQueue{
		errs:    []error{errors.New("temporary failure")},
		batches: [][]Message{{{ID: "1", ReceiptHandle: "r1"}}},
	}

	run(t, q, func(ctx context.Context, msg Message) error { return nil })

	if len(q.deleted) != 1 {
		t.Fatalf("expected the message to be processed after a retry, got %v", q.deleted)
	}
}

func TestShutdownFinishesCurrentMessageAndStops(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	q := &fakeQueue{stop: cancel, batches: [][]Message{{
		{ID: "1", ReceiptHandle: "r1"},
		{ID: "2", ReceiptHandle: "r2"},
	}}}

	// Shutdown starts while the first message is being processed.
	Run(ctx, q, func(ctx context.Context, msg Message) error {
		cancel()
		return nil
	})

	if len(q.deleted) != 1 || q.deleted[0] != "r1" {
		t.Fatalf("expected the in-progress message to finish and the rest to stay queued, got %v", q.deleted)
	}
}

// captureLogs sends the worker's logs to a buffer for one test.
func captureLogs(t *testing.T) *bytes.Buffer {
	t.Helper()
	var buf bytes.Buffer
	saved := logger
	logger = newLogger(&buf)
	t.Cleanup(func() { logger = saved })
	return &buf
}

func logLines(t *testing.T, buf *bytes.Buffer) []map[string]any {
	t.Helper()
	var lines []map[string]any
	for _, raw := range strings.Split(strings.TrimSpace(buf.String()), "\n") {
		if raw == "" {
			continue
		}
		var line map[string]any
		if err := json.Unmarshal([]byte(raw), &line); err != nil {
			t.Fatalf("log line is not JSON: %q", raw)
		}
		lines = append(lines, line)
	}
	return lines
}

func TestProcessedMessageIsLoggedWithOwnerFieldsAndID(t *testing.T) {
	t.Setenv("ENVIRONMENT", "dev")
	buf := captureLogs(t)
	q := &fakeQueue{batches: [][]Message{{{ID: "m-1", Body: "hello", ReceiptHandle: "r1"}}}}

	run(t, q, func(ctx context.Context, msg Message) error { return nil })

	lines := logLines(t, buf)
	if len(lines) != 1 {
		t.Fatalf("expected 1 log line, got %v", lines)
	}
	want := map[string]any{"msg": "message processed", "level": "INFO", "service": serviceName,
		"environment": "dev", "message_id": "m-1"}
	for k, v := range want {
		if lines[0][k] != v {
			t.Errorf("%s: expected %v, got %v", k, v, lines[0][k])
		}
	}
}

func TestFailedMessageIsLoggedAsErrorWithoutItsBody(t *testing.T) {
	buf := captureLogs(t)
	q := &fakeQueue{batches: [][]Message{{{ID: "m-2", Body: "card=4111111111111111", ReceiptHandle: "r2"}}}}

	run(t, q, func(ctx context.Context, msg Message) error { return errors.New("processing failed") })

	lines := logLines(t, buf)
	if len(lines) != 1 || lines[0]["level"] != "ERROR" || lines[0]["message_id"] != "m-2" {
		t.Fatalf("expected one ERROR line for m-2, got %v", lines)
	}
	if strings.Contains(buf.String(), "4111111111111111") {
		t.Fatalf("message body was logged: %s", buf.String())
	}
}
