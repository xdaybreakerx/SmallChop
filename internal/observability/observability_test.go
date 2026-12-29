package observability

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestRequestMetricsAndLogsHaveBoundedDimensions(t *testing.T) {
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(&logs, nil)))
	o.random = sampledIDs() // Keep the clean 404 so its privacy is checked too.
	mux := http.NewServeMux()
	mux.HandleFunc("/r/", func(w http.ResponseWriter, r *http.Request) {
		o.DependencyFailure(r.Context(), "redis", "get")
		w.Header().Set("Location", "https://secret.example/?token=destination-secret")
		w.WriteHeader(308)
		w.WriteHeader(500) // The first final status is authoritative.
	})
	mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) { http.NotFound(w, nil) })
	handler := o.HTTP(mux)
	var ids []string
	for _, tc := range []struct{ method, path string }{{"GET", "/r/private-code?token=query-secret"}, {"CUSTOM-secret", "/unknown-secret"}} {
		request := httptest.NewRequest(tc.method, tc.path, strings.NewReader("body-secret"))
		request.Header.Set("X-Request-ID", "caller-secret")
		request.RemoteAddr = "192.0.2.123:1234"
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, request)
		id := w.Header().Get("X-Request-ID")
		if len(id) != 32 || id == "caller-secret" {
			t.Fatalf("invalid generated ID %q", id)
		}
		ids = append(ids, id)
	}
	if ids[0] == ids[1] {
		t.Fatal("request ID reused")
	}
	w := httptest.NewRecorder()
	o.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	metrics := w.Body.String()
	for _, want := range []string{
		`smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="3xx"} 1`,
		`smallchop_http_request_duration_seconds_count{method="GET",route="/r/{code}",status_class="3xx"} 1`,
		`smallchop_http_requests_total{method="other",route="unmatched",status_class="4xx"} 1`,
		`smallchop_dependency_failures_total{dependency="redis",operation="get"} 1`,
	} {
		if !strings.Contains(metrics, want) {
			t.Fatalf("missing %s in %s", want, metrics)
		}
	}
	for _, secret := range []string{"private-code", "query-secret", "destination-secret", "caller-secret", "body-secret", "192.0.2.123", "unknown-secret", "CUSTOM-secret"} {
		if strings.Contains(logs.String(), secret) || strings.Contains(metrics, secret) {
			t.Fatalf("leaked %s", secret)
		}
	}
	events := decodeLogs(t, &logs)
	if len(events) != 2 {
		t.Fatalf("want one event per request, got %v", events)
	}
	degraded, clean := events[0], events[1]
	if degraded["request_id"] != ids[0] || degraded["status"] != float64(308) || degraded["level"] != "WARN" ||
		fmt.Sprint(degraded["dependency_failures"]) != "[redis get]" {
		t.Fatalf("degraded response/event correlation failed: %v", degraded)
	}
	if clean["request_id"] != ids[1] || clean["status"] != float64(404) || clean["level"] != "INFO" || clean["dependency_failures"] != nil {
		t.Fatalf("notes leaked between requests: %v", clean)
	}
}

// sampledIDs returns distinct request IDs that all fall in the sampled 1%.
func sampledIDs() func([]byte) (int, error) {
	var next byte
	return func(id []byte) (int, error) {
		clear(id)
		next++
		id[len(id)-1] = next // Sampling reads only the first eight bytes.
		return len(id), nil
	}
}

func decodeLogs(t *testing.T, logs *bytes.Buffer) []map[string]any {
	t.Helper()
	var rows []map[string]any
	decoder := json.NewDecoder(bytes.NewReader(logs.Bytes()))
	for decoder.More() {
		var row map[string]any
		if err := decoder.Decode(&row); err != nil {
			t.Fatal(err)
		}
		rows = append(rows, row)
	}
	return rows
}

func TestCompletionPolicy(t *testing.T) {
	const sampled, unsampled = uint64(100), uint64(101)
	for _, tc := range []struct {
		name     string
		route    string
		status   int
		degraded bool
		sample   uint64
		keep     bool
		level    slog.Level
	}{
		{"server error", "/shorten", 500, false, unsampled, true, slog.LevelError},
		{"unready", "/readyz", 503, true, unsampled, true, slog.LevelError},
		{"degraded redirect", "/r/{code}", 308, true, unsampled, true, slog.LevelWarn},
		{"degraded health", "/livez", 200, true, unsampled, true, slog.LevelWarn},
		{"degraded limit", "/shorten", 429, true, unsampled, true, slog.LevelWarn},
		{"clean liveness", "/livez", 200, false, sampled, false, slog.LevelInfo},
		{"clean readiness", "/readyz", 200, false, sampled, false, slog.LevelInfo},
		{"health method, sampled", "/livez", 405, false, sampled, true, slog.LevelInfo},
		{"health method, unsampled", "/livez", 405, false, unsampled, false, slog.LevelInfo},
		{"limited, sampled", "/r/{code}", 429, false, sampled, true, slog.LevelWarn},
		{"limited, unsampled", "/r/{code}", 429, false, unsampled, false, slog.LevelWarn},
		{"success, sampled", "/", 200, false, sampled, true, slog.LevelInfo},
		{"success, unsampled", "/", 200, false, unsampled, false, slog.LevelInfo},
		{"redirect, sampled", "/r/{code}", 308, false, sampled, true, slog.LevelInfo},
		{"redirect, unsampled", "/r/{code}", 308, false, unsampled, false, slog.LevelInfo},
		{"not found, sampled", "unmatched", 404, false, sampled, true, slog.LevelInfo},
		{"not found, unsampled", "unmatched", 404, false, unsampled, false, slog.LevelInfo},
	} {
		level, keep := completionLevel(tc.route, tc.status, tc.degraded, tc.sample)
		if keep != tc.keep || (keep && level != tc.level) {
			t.Errorf("%s: level=%s keep=%t", tc.name, level, keep)
		}
	}
}

func TestSamplingFollowsRequestIDWithoutAffectingHeadersOrMetrics(t *testing.T) {
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(&logs, nil)))
	var sample uint64
	o.random = func(id []byte) (int, error) {
		clear(id)
		binary.BigEndian.PutUint64(id, sample)
		return len(id), nil
	}
	handler := o.HTTP(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	var kept []string
	for sample = range uint64(300) {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest("GET", "/", nil))
		id := w.Header().Get("X-Request-ID")
		if len(id) != 32 {
			t.Fatalf("missing request ID for sample %d", sample)
		}
		if sample%100 == 0 {
			kept = append(kept, id)
		}
	}
	var logged []string
	for _, event := range decodeLogs(t, &logs) {
		logged = append(logged, fmt.Sprint(event["request_id"]))
	}
	if len(kept) != 3 || !slices.Equal(logged, kept) {
		t.Fatalf("logged %v, want %v", logged, kept)
	}
	w := httptest.NewRecorder()
	o.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	// The handler has no mux pattern, so its route is unmatched.
	for _, want := range []string{
		`smallchop_http_requests_total{method="GET",route="unmatched",status_class="2xx"} 300`,
		`smallchop_http_request_duration_seconds_count{method="GET",route="unmatched",status_class="2xx"} 300`,
	} {
		if !strings.Contains(w.Body.String(), want) {
			t.Fatalf("missing %s", want)
		}
	}
}

func TestRequestNotesShareOneBoundedEvent(t *testing.T) {
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(&logs, nil)))
	handler := o.HTTP(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithCancel(r.Context()) // Handlers report through derived contexts.
		defer cancel()
		o.DependencyFailure(ctx, "redis", "get")
		o.DependencyFailure(ctx, "redis", "get")
		o.DependencyFailure(ctx, "redis", "set")
		for i := range 3 * maxRequestNotes {
			o.Warn(ctx, "warning "+strconv.Itoa(i/2))
		}
	}))
	handler.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("GET", "/", nil))
	events := decodeLogs(t, &logs)
	if len(events) != 1 {
		t.Fatalf("want one event, got %v", events)
	}
	warnings, ok := events[0]["warnings"].([]any)
	if !ok || len(warnings) != maxRequestNotes || warnings[0] != "warning 0" || warnings[1] != "warning 1" {
		t.Fatalf("warnings not deduplicated and bounded: %v", events[0]["warnings"])
	}
	if got := fmt.Sprint(events[0]["dependency_failures"]); got != "[redis get redis set]" {
		t.Fatalf("dependency failures = %s", got)
	}
	w := httptest.NewRecorder()
	o.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	// Deduplication applies to the event only; every failed operation is counted.
	if !strings.Contains(w.Body.String(), `smallchop_dependency_failures_total{dependency="redis",operation="get"} 2`) {
		t.Fatal("dependency failure undercounted")
	}
}

func TestWarningsOutsideRequestsAreLoggedImmediately(t *testing.T) {
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(&logs, nil)))
	o.Warn(context.Background(), "background warning")
	o.DependencyFailure(context.Background(), "mongo", "ping")
	rows := decodeLogs(t, &logs)
	if len(rows) != 2 || rows[0]["msg"] != "background warning" || rows[1]["operation"] != "ping" {
		t.Fatalf("rows = %v", rows)
	}
}

type slowWriter time.Duration

func (s slowWriter) Write(p []byte) (int, error) {
	time.Sleep(time.Duration(s))
	return len(p), nil
}

func TestDurationMetricIncludesLogEmission(t *testing.T) {
	const delay = 50 * time.Millisecond
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(io.MultiWriter(&logs, slowWriter(delay)), nil)))
	handler := o.HTTP(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	handler.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("GET", "/", nil))
	events := decodeLogs(t, &logs)
	if len(events) != 1 {
		t.Fatalf("want one event, got %v", events)
	}
	logged, ok := events[0]["handler_duration_seconds"].(float64)
	families, err := o.registry.Gather()
	if err != nil {
		t.Fatal(err)
	}
	var observed float64
	for _, family := range families {
		if family.GetName() == "smallchop_http_request_duration_seconds" {
			observed = family.GetMetric()[0].GetHistogram().GetSampleSum()
		}
	}
	if !ok || logged < 0 || observed < logged+delay.Seconds() {
		t.Fatalf("handler duration %v, histogram %v; want the histogram to include %s of logging", logged, observed, delay)
	}
}

func TestConcurrentMetricsAndUnknownDimensions(t *testing.T) {
	o := New(nil)
	o.CacheRead(context.Background(), "arbitrary-secret")
	o.DependencyFailure(context.Background(), "unknown", "arbitrary-secret")
	handler := o.HTTP(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok")) }))
	var group sync.WaitGroup
	for range 40 {
		group.Go(func() {
			o.CacheRead(context.Background(), "hit")
			handler.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("GET", "/", nil))
		})
	}
	group.Wait()
	w := httptest.NewRecorder()
	o.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	if !strings.Contains(w.Body.String(), `smallchop_cache_reads_total{outcome="hit"} 40`) || strings.Contains(w.Body.String(), "arbitrary-secret") {
		t.Fatal("bad concurrent counter/cardinality")
	}
}

func TestMetricsMuxMethodAndPath(t *testing.T) {
	mux := New(nil).MetricsHandler()
	for _, tc := range []struct {
		method, path string
		status       int
	}{{"GET", "/metrics", 200}, {"POST", "/metrics", 405}, {"GET", "/", 404}} {
		w := httptest.NewRecorder()
		mux.ServeHTTP(w, httptest.NewRequest(tc.method, tc.path, nil))
		if w.Code != tc.status {
			t.Fatalf("%s %s = %d", tc.method, tc.path, w.Code)
		}
	}
}

func TestDurationBucketsAreCumulativeAroundOneMillisecond(t *testing.T) {
	o := New(nil)
	// 0.001 sits on a boundary (le is inclusive); 100 is beyond the last finite bucket.
	for _, seconds := range []float64{.0002, .0004, .001, .002, .004, .5, 100} {
		o.duration.WithLabelValues("/r/{code}", "GET", "3xx").Observe(seconds)
	}
	w := httptest.NewRecorder()
	o.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))

	var got []string
	for line := range strings.Lines(w.Body.String()) {
		if bucket, ok := strings.CutPrefix(line, `smallchop_http_request_duration_seconds_bucket{method="GET",route="/r/{code}",status_class="3xx",le=`); ok {
			got = append(got, strings.TrimSpace(bucket))
		}
	}
	want := []string{
		`"0.00025"} 1`, `"0.0005"} 2`, `"0.001"} 3`, `"0.0025"} 4`, `"0.005"} 5`,
		`"0.01"} 5`, `"0.025"} 5`, `"0.05"} 5`, `"0.1"} 5`, `"0.25"} 5`, `"0.5"} 6`,
		`"1"} 6`, `"2"} 6`, `"5"} 6`, `"15"} 6`, `"60"} 6`, `"+Inf"} 7`,
	}
	if !slices.Equal(got, want) {
		t.Fatalf("buckets = %q, want %q", got, want)
	}
}

func TestConcurrentRequestNotesStayIsolated(t *testing.T) {
	var logs bytes.Buffer
	o := New(slog.New(slog.NewJSONHandler(&logs, nil)))
	handler := o.HTTP(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		var reporters sync.WaitGroup
		for range 4 {
			reporters.Go(func() { o.DependencyFailure(r.Context(), "redis", r.URL.Path[1:]) })
		}
		reporters.Wait()
	}))
	const count = 32
	ids := make([]string, count)
	var requests sync.WaitGroup
	for i := range count {
		requests.Go(func() {
			w := httptest.NewRecorder()
			handler.ServeHTTP(w, httptest.NewRequest("GET", "/"+[]string{"get", "set"}[i%2], nil))
			ids[i] = w.Header().Get("X-Request-ID")
		})
	}
	requests.Wait()
	expected := map[string]string{}
	for i, id := range ids {
		expected[id] = []string{"[redis get]", "[redis set]"}[i%2]
	}
	events := decodeLogs(t, &logs)
	if len(events) != count {
		t.Fatalf("got %d events", len(events))
	}
	for _, event := range events {
		id, _ := event["request_id"].(string)
		if id == "" || fmt.Sprint(event["dependency_failures"]) != expected[id] {
			t.Fatalf("unexpected event %v", event)
		}
		delete(expected, id)
	}
}
