package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
)

func TestHealthz(t *testing.T) {
	rec := httptest.NewRecorder()
	newMux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/healthz", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
}

func TestRootNamesTheService(t *testing.T) {
	rec := httptest.NewRecorder()
	newMux().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/", nil))

	if !strings.Contains(rec.Body.String(), serviceName) {
		t.Fatalf("expected the service name in %q", rec.Body.String())
	}
}

// serve sends one request through the logging middleware and returns the
// response and the JSON log lines it wrote.
func serve(t *testing.T, req *http.Request) (*httptest.ResponseRecorder, []map[string]any) {
	t.Helper()
	var buf bytes.Buffer
	rec := httptest.NewRecorder()
	logRequests(newLogger(&buf), newMux()).ServeHTTP(rec, req)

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
	return rec, lines
}

var generatedID = regexp.MustCompile(`^[0-9a-f]{32}$`)

func TestRequestIsLoggedAsJSONWithOwnerFields(t *testing.T) {
	t.Setenv("ENVIRONMENT", "dev")
	_, lines := serve(t, httptest.NewRequest(http.MethodGet, "/", nil))

	if len(lines) != 1 {
		t.Fatalf("expected 1 log line, got %d", len(lines))
	}
	l := lines[0]
	want := map[string]any{"msg": "request", "level": "INFO", "service": serviceName,
		"environment": "dev", "method": "GET", "path": "/", "status": float64(200)}
	for k, v := range want {
		if l[k] != v {
			t.Errorf("%s: expected %v, got %v", k, v, l[k])
		}
	}
	for _, k := range []string{"time", "duration_ms"} {
		if _, ok := l[k]; !ok {
			t.Errorf("missing %s", k)
		}
	}
	if !generatedID.MatchString(l["request_id"].(string)) {
		t.Errorf("unexpected request_id %v", l["request_id"])
	}
}

func TestQueryStringIsNeverLogged(t *testing.T) {
	_, lines := serve(t, httptest.NewRequest(http.MethodGet, "/?token=secret-value", nil))

	raw, _ := json.Marshal(lines)
	if strings.Contains(string(raw), "secret-value") {
		t.Fatalf("query string was logged: %s", raw)
	}
	if lines[0]["path"] != "/" {
		t.Fatalf("expected path /, got %v", lines[0]["path"])
	}
}

func TestCallerRequestIDIsKeptAndReturned(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/", nil)
	req.Header.Set("X-Request-Id", "abc-123")
	rec, lines := serve(t, req)

	if lines[0]["request_id"] != "abc-123" {
		t.Errorf("expected abc-123 in the log, got %v", lines[0]["request_id"])
	}
	if got := rec.Header().Get("X-Request-Id"); got != "abc-123" {
		t.Errorf("expected abc-123 in the response, got %q", got)
	}
}

func TestUnsafeRequestIDIsReplaced(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/", nil)
	req.Header.Set("X-Request-Id", strings.Repeat("x", 65))
	_, lines := serve(t, req)

	if !generatedID.MatchString(lines[0]["request_id"].(string)) {
		t.Fatalf("expected a generated request_id, got %v", lines[0]["request_id"])
	}
}

func TestSuccessfulHealthChecksAreNotLogged(t *testing.T) {
	_, lines := serve(t, httptest.NewRequest(http.MethodGet, "/healthz", nil))

	if len(lines) != 0 {
		t.Fatalf("expected no log lines, got %v", lines)
	}
}

func TestEnvironmentDefaultsToLocal(t *testing.T) {
	t.Setenv("ENVIRONMENT", "")
	_, lines := serve(t, httptest.NewRequest(http.MethodGet, "/", nil))

	if lines[0]["environment"] != "local" {
		t.Fatalf("expected local, got %v", lines[0]["environment"])
	}
}
