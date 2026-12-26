package main

import (
	"io"
	"log/slog"
	"os"
)

// logger writes one JSON object per line with the same fields as the other
// Golden Path templates: time, level, msg, service and environment, plus
// message_id for each message. On-call engineers can then search every service
// the same way. Message bodies are never logged: they can contain personal data.
var logger = newLogger(os.Stdout)

func newLogger(w io.Writer) *slog.Logger {
	environment := os.Getenv("ENVIRONMENT") // set by the platform: dev or prod
	if environment == "" {
		environment = "local"
	}
	return slog.New(slog.NewJSONHandler(w, nil)).With("service", serviceName, "environment", environment)
}
