package main

import (
	"context"
	"log"
)

// handle is where the service's work goes. Return an error if the message
// could not be processed, so it is retried instead of lost.
func handle(ctx context.Context, msg Message) error {
	log.Printf("received message %s: %s", msg.ID, msg.Body)
	return nil
}
