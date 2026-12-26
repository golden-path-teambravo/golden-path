package main

import "context"

// handle is where the service's work goes. Return an error if the message
// could not be processed, so it is retried instead of lost.
//
// The worker already logs each message's ID and result. If you add your own
// logs here, use logger and include "message_id", msg.ID; never log msg.Body,
// which can contain personal data or secrets.
func handle(ctx context.Context, msg Message) error {
	return nil
}
