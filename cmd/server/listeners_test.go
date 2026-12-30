package main

import (
	"context"
	"errors"
	"net"
	"net/http"
	"syscall"
	"testing"
	"time"
)

func TestBindFailureExitCode(t *testing.T) {
	for index, name := range []string{"application", "metrics"} {
		t.Run(name, func(t *testing.T) {
			occupied, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = occupied.Close() }()

			servers := []*http.Server{{Addr: "127.0.0.1:0"}, {Addr: "127.0.0.1:0"}}
			servers[index].Addr = occupied.Addr().String()
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
			defer cancel()
			err = serve(ctx, servers...)
			if !errors.Is(err, syscall.EADDRINUSE) || exitCode(err) != 1 {
				t.Fatalf("expected bind failure with exit code 1, got %v (exit code %d)", err, exitCode(err))
			}
			if err := servers[1-index].ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
				t.Fatalf("peer listener remained open: %v", err)
			}
		})
	}
}

func TestActiveListenersDrainTogether(t *testing.T) {
	for _, name := range []string{"graceful", "forced"} {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			release := make(chan struct{})
			defer func() {
				if name == "forced" {
					close(release)
				}
			}()
			var servers []*http.Server
			type activeListener struct {
				stopping chan struct{}
				active   chan struct{}
				canceled chan struct{}
				response chan error
			}
			var requests []*activeListener
			for range 2 {
				address := make(chan string, 1)
				req := &activeListener{
					stopping: make(chan struct{}), active: make(chan struct{}),
					canceled: make(chan struct{}), response: make(chan error, 1),
				}
				server := &http.Server{
					Addr: "127.0.0.1:0",
					BaseContext: func(listener net.Listener) context.Context {
						address <- listener.Addr().String()
						return context.Background()
					},
					Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
						close(req.active)
						select {
						case <-release:
							w.WriteHeader(http.StatusNoContent)
						case <-r.Context().Done():
							close(req.canceled)
						}
					}),
				}
				server.RegisterOnShutdown(func() { close(req.stopping) })
				servers = append(servers, server)
				requests = append(requests, req)
				go func() {
					client := &http.Client{Timeout: 5 * time.Second}
					select {
					case addr := <-address:
						resp, err := client.Get("http://" + addr)
						if err == nil {
							_ = resp.Body.Close()
							if resp.StatusCode != http.StatusNoContent {
								err = errors.New(resp.Status)
							}
						}
						req.response <- err
					case <-ctx.Done():
					}
				}()
			}

			timeout := 3 * time.Second
			if name == "forced" {
				timeout = 500 * time.Millisecond
			}
			done := make(chan error, 1)
			go func() { done <- serveWithShutdownTimeout(ctx, timeout, servers...) }()
			for _, req := range requests {
				waitForListenerEvent(t, req.active)
			}
			start := time.Now()
			cancel()
			for index, req := range requests {
				waitForListenerEvent(t, req.stopping)
				// Shutdown closes the listening socket before invoking its callback.
				// The active request must still be pending when each callback fires.
				select {
				case err := <-req.response:
					t.Fatalf("listener %d completed before both entered shutdown: %v", index, err)
				default:
				}
			}
			if name == "graceful" {
				close(release)
			}
			for _, req := range requests {
				select {
				case err := <-req.response:
					if (err == nil) != (name == "graceful") {
						t.Fatalf("unexpected client result: %v", err)
					}
				case <-time.After(4 * time.Second):
					t.Fatal("request did not complete")
				}
				if name == "forced" {
					waitForListenerEvent(t, req.canceled)
				}
			}
			select {
			case err := <-done:
				if err != nil {
					t.Fatal(err)
				}
				if name == "forced" && time.Since(start) < timeout {
					t.Fatal("connections closed before the shared budget expired")
				}
			case <-time.After(4 * time.Second):
				t.Fatal("listeners did not exit")
			}
		})
	}
}

func waitForListenerEvent(t *testing.T, event <-chan struct{}) {
	t.Helper()
	select {
	case <-event:
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for listener event")
	}
}
