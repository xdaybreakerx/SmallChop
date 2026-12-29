package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"sync"
	"time"
)

func serve(ctx context.Context, servers ...*http.Server) error {
	return serveWithShutdownTimeout(ctx, 5*time.Second, servers...)
}

// Stop accepting on every listener before waiting for active HTTP work to drain.
func serveWithShutdownTimeout(ctx context.Context, timeout time.Duration, servers ...*http.Server) error {
	results := make(chan error, len(servers))
	for _, server := range servers {
		go func() {
			err := server.ListenAndServe()
			if errors.Is(err, http.ErrServerClosed) {
				err = nil
			} else if err != nil {
				// Log the configured address and a fixed message, without the raw error.
				slog.Error("HTTP listener stopped unexpectedly", "address", server.Addr)
				err = fmt.Errorf("HTTP listener %s: %w", server.Addr, err)
			}
			results <- err
		}()
	}

	var failure error
	remaining := len(servers)
	select {
	case <-ctx.Done():
	case failure = <-results:
		remaining--
	}

	// A signal cancels ctx. Active requests still get the full HTTP budget.
	shutdownCtx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	var draining sync.WaitGroup
	for _, server := range servers {
		draining.Go(func() {
			if err := server.Shutdown(shutdownCtx); err != nil {
				_ = server.Close()
				slog.Warn("HTTP shutdown forced connection close", "address", server.Addr)
			}
		})
	}
	draining.Wait()

	// Observe every result, including bind failures that race with cancellation.
	for range remaining {
		failure = errors.Join(failure, <-results)
	}
	return failure
}
