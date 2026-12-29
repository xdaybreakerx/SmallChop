package main

import (
	"context"
	"io"
	"net"
	"net/http"
	"strings"
	"testing"
	"time"

	"gochop-it/internal/config"
	"gochop-it/internal/handlers"
	"gochop-it/internal/observability"
	"gochop-it/internal/routes"
)

func TestListenerFailureStopsOtherServer(t *testing.T) {
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = occupied.Close() }()
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	other := &http.Server{Addr: "127.0.0.1:0"}
	if err := serve(ctx, &http.Server{Addr: occupied.Addr().String()}, other); err == nil {
		t.Fatal("listener bind failure hidden")
	}
	if err := other.ListenAndServe(); err != http.ErrServerClosed {
		t.Fatalf("other listener not shut down: %v", err)
	}
}

func TestCancellationStopsListeners(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	server := &http.Server{Addr: "127.0.0.1:0"}
	if err := serve(ctx, server); err != nil {
		t.Fatal(err)
	}
	if err := server.ListenAndServe(); err != http.ErrServerClosed {
		t.Fatalf("listener not shut down: %v", err)
	}
}

func TestNewServersDefaultMetricsBindAddr(t *testing.T) {
	t.Setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8080")
	t.Setenv("METRICS_LISTEN_ADDR", "")
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	observer := observability.New(nil)
	appServer, metricsServer := newServers(":8080", http.NewServeMux(), cfg, observer)
	if appServer.Addr != ":8080" {
		t.Fatalf("appServer.Addr = %q; want :8080", appServer.Addr)
	}
	if metricsServer.Addr != config.DefaultMetricsListenAddr {
		t.Fatalf("metricsServer.Addr = %q; want %q", metricsServer.Addr, config.DefaultMetricsListenAddr)
	}

	_, fallbackMetrics := newServers(":8080", http.NewServeMux(), config.Config{}, observer)
	if fallbackMetrics.Addr != config.DefaultMetricsListenAddr {
		t.Fatalf("fallback metricsServer.Addr = %q; want %q", fallbackMetrics.Addr, config.DefaultMetricsListenAddr)
	}
}

func TestOccupiedMetricsPortStopsAppServer(t *testing.T) {
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = occupied.Close() }()

	t.Setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8080")
	t.Setenv("METRICS_LISTEN_ADDR", occupied.Addr().String())
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	observer := observability.New(nil)
	mux := routes.NewMux(&handlers.Handlers{Timeouts: cfg.Timeouts, Observer: observer}, cfg)
	appServer, metricsServer := newServers("127.0.0.1:0", mux, cfg, observer)

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := serve(ctx, appServer, metricsServer); err == nil {
		t.Fatal("occupied metrics port failure hidden")
	}
	if err := appServer.ListenAndServe(); err != http.ErrServerClosed {
		t.Fatalf("application listener not shut down: %v", err)
	}
}

func TestSeparateAppAndMetricsListeners(t *testing.T) {
	appAddr := freeLoopbackAddr(t, "tcp4", "127.0.0.1:0")
	metricsAddr := freeLoopbackAddr(t, "tcp4", "127.0.0.1:0")

	t.Setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8080")
	t.Setenv("METRICS_LISTEN_ADDR", metricsAddr)
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	observer := observability.New(nil)
	mux := routes.NewMux(&handlers.Handlers{Timeouts: cfg.Timeouts, Observer: observer}, cfg)
	appServer, metricsServer := newServers(appAddr, mux, cfg, observer)

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- serve(ctx, appServer, metricsServer) }()
	t.Cleanup(func() {
		cancel()
		if err := <-done; err != nil {
			t.Errorf("serve exited with error: %v", err)
		}
	})

	client := &http.Client{Timeout: time.Second}
	waitHTTP(t, client, "http://"+appAddr+"/livez", http.StatusOK)
	waitHTTP(t, client, "http://"+metricsAddr+"/metrics", http.StatusOK)

	// Application listener must never expose /metrics.
	appMetricsResp, appMetricsBody := doRequest(t, client, http.MethodGet, "http://"+appAddr+"/metrics")
	if appMetricsResp.StatusCode != http.StatusNotFound {
		t.Fatalf("app GET /metrics status = %d; want 404", appMetricsResp.StatusCode)
	}
	if strings.Contains(appMetricsBody, "smallchop_") {
		t.Fatalf("app GET /metrics leaked metrics: %s", appMetricsBody)
	}
	if len(appMetricsResp.Header.Get("X-Request-ID")) != 32 {
		t.Fatalf("app GET /metrics missing X-Request-ID: %q", appMetricsResp.Header.Get("X-Request-ID"))
	}

	// Configured metrics listener serves Prometheus output without counting scrapes as app traffic.
	firstResp, firstBody := doRequest(t, client, http.MethodGet, "http://"+metricsAddr+"/metrics")
	if firstResp.StatusCode != http.StatusOK {
		t.Fatalf("metrics GET /metrics status = %d; want 200", firstResp.StatusCode)
	}
	for _, want := range []string{
		`smallchop_http_requests_total{method="GET",route="/livez",status_class="2xx"}`,
		`smallchop_http_requests_total{method="GET",route="unmatched",status_class="4xx"} 1`,
	} {
		if !strings.Contains(firstBody, want) {
			t.Fatalf("metrics output missing %s\n%s", want, firstBody)
		}
	}

	secondResp, secondBody := doRequest(t, client, http.MethodGet, "http://"+metricsAddr+"/metrics")
	if secondResp.StatusCode != http.StatusOK {
		t.Fatalf("second metrics scrape status = %d; want 200", secondResp.StatusCode)
	}
	if requestCounterLines(firstBody) != requestCounterLines(secondBody) {
		t.Fatalf("metrics scrape altered application request counters:\nbefore:\n%s\nafter:\n%s",
			requestCounterLines(firstBody), requestCounterLines(secondBody))
	}

	postResp, _ := doRequest(t, client, http.MethodPost, "http://"+metricsAddr+"/metrics")
	if postResp.StatusCode != http.StatusMethodNotAllowed {
		t.Fatalf("metrics POST /metrics status = %d; want 405", postResp.StatusCode)
	}
	liveResp, _ := doRequest(t, client, http.MethodGet, "http://"+metricsAddr+"/livez")
	if liveResp.StatusCode != http.StatusNotFound {
		t.Fatalf("metrics GET /livez status = %d; want 404", liveResp.StatusCode)
	}
}

func TestMetricsListenerIPv6Loopback(t *testing.T) {
	ln, err := net.Listen("tcp6", "[::1]:0")
	if err != nil {
		t.Skipf("IPv6 loopback unavailable: %v", err)
	}
	metricsAddr := ln.Addr().String()
	_ = ln.Close()

	appAddr := freeLoopbackAddr(t, "tcp4", "127.0.0.1:0")
	t.Setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8080")
	t.Setenv("METRICS_LISTEN_ADDR", metricsAddr)
	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	observer := observability.New(nil)
	mux := routes.NewMux(&handlers.Handlers{Timeouts: cfg.Timeouts, Observer: observer}, cfg)
	appServer, metricsServer := newServers(appAddr, mux, cfg, observer)

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- serve(ctx, appServer, metricsServer) }()
	t.Cleanup(func() {
		cancel()
		if err := <-done; err != nil {
			t.Errorf("serve exited with error: %v", err)
		}
	})

	client := &http.Client{Timeout: time.Second}
	waitHTTP(t, client, "http://"+metricsAddr+"/metrics", http.StatusOK)
	resp, body := doRequest(t, client, http.MethodGet, "http://"+metricsAddr+"/metrics")
	if resp.StatusCode != http.StatusOK || !strings.Contains(body, "smallchop_") {
		t.Fatalf("IPv6 metrics scrape status=%d body=%s", resp.StatusCode, body)
	}
}

func freeLoopbackAddr(t *testing.T, network, addr string) string {
	t.Helper()
	ln, err := net.Listen(network, addr)
	if err != nil {
		t.Fatal(err)
	}
	bound := ln.Addr().String()
	if err := ln.Close(); err != nil {
		t.Fatal(err)
	}
	return bound
}

func waitHTTP(t *testing.T, client *http.Client, url string, wantStatus int) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	var lastErr error
	for time.Now().Before(deadline) {
		resp, err := client.Get(url)
		if err == nil {
			_, _ = io.Copy(io.Discard, resp.Body)
			_ = resp.Body.Close()
			if resp.StatusCode == wantStatus {
				return
			}
			lastErr = nil
		} else {
			lastErr = err
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("listener %s did not return %d before deadline (last err: %v)", url, wantStatus, lastErr)
}

func doRequest(t *testing.T, client *http.Client, method, url string) (*http.Response, string) {
	t.Helper()
	req, err := http.NewRequest(method, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	body, err := io.ReadAll(resp.Body)
	_ = resp.Body.Close()
	if err != nil {
		t.Fatal(err)
	}
	return resp, string(body)
}

func requestCounterLines(metrics string) string {
	var lines []string
	for _, line := range strings.Split(metrics, "\n") {
		if strings.HasPrefix(line, "smallchop_http_requests_total{") {
			lines = append(lines, line)
		}
	}
	return strings.Join(lines, "\n")
}
