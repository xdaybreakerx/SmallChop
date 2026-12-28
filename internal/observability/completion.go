package observability

import (
	"context"
	"log/slog"
	"net/http"
	"slices"
	"sync"
)

// maxRequestNotes bounds each list on a completion event.
const maxRequestNotes = 8

type requestStateKey struct{}

// requestState collects what one request reports, for its single completion event.
type requestState struct {
	mu       sync.Mutex
	warnings []string
	failures []string
}

func (s *requestState) add(list *[]string, value string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(*list) < maxRequestNotes && !slices.Contains(*list, value) {
		*list = append(*list, value)
	}
}

func (s *requestState) notes() (warnings, failures []string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Clone(s.warnings), slices.Clone(s.failures)
}

// AddWarning puts a fixed message on the request's completion event. It reports false
// outside an observed request, where the caller should log the message itself.
// Messages must be constants: never pass error text or request data.
func AddWarning(ctx context.Context, message string) bool {
	state, ok := ctx.Value(requestStateKey{}).(*requestState)
	if ok {
		state.add(&state.warnings, message)
	}
	return ok
}

// completionLevel applies the logging policy to a finished request. Server errors and
// degraded requests are always kept. Clean successful health checks are dropped. Every
// other request is kept only when its random sample value falls in the fixed 1%.
func completionLevel(route string, status int, degraded bool, sample uint64) (slog.Level, bool) {
	switch {
	case status >= http.StatusInternalServerError:
		return slog.LevelError, true
	case degraded:
		return slog.LevelWarn, true
	case status < http.StatusMultipleChoices && (route == "/livez" || route == "/readyz"):
		return slog.LevelInfo, false
	}
	level := slog.LevelInfo
	if status == http.StatusTooManyRequests {
		level = slog.LevelWarn
	}
	return level, sample%100 == 0
}
