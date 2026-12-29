#!/usr/bin/env python3
"""Create the temporary experimental builds. Usage: variants.py NAME CHECKOUT (a clean 54fe7d3 checkout)."""
import sys
from pathlib import Path

name, root = sys.argv[1], Path(sys.argv[2])
OBS = root / "internal/observability/observability.go"
src = OBS.read_text()


def sub(old, new, count=1):
    global src
    assert src.count(old) == count, (old, src.count(old))
    src = src.replace(old, new)


LOG = '''		if o.logger != nil {
			o.logger.InfoContext(r.Context(), "http request completed", "request_id", id, "route", route, "method", method, "status", status, "duration_seconds", seconds)
		}
'''
TAIL = src[src.index("		next.ServeHTTP(response, r)\n"):src.index("func routeLabel")]

if name == "discard":
    sub(LOG, LOG.replace("o.logger.InfoContext", "discard.InfoContext"))
    sub('type requestIDKey struct{}', 'type requestIDKey struct{}\n\nvar discard = slog.New(slog.NewJSONHandler(io.Discard, nil))')
    sub('"encoding/hex"\n', '"encoding/hex"\n\t"io"\n')
elif name == "nolog":
    sub(LOG, "")
elif name in ("idonly", "noid"):
    sub(TAIL, "\t\tnext.ServeHTTP(response, r)\n\t})\n}\n\n")
    sub('o.cacheReads.WithLabelValues(outcome).Inc()\n', '\n')
    sub('o.cacheFills.WithLabelValues(outcome).Inc()\n', '_ = outcome\n')
    sub('		start := time.Now()\n', '')
    if name == "noid":
        a = src.index("		var random [16]byte")
        b = src.index("		response := &responseWriter")
        src = src[:a] + src[b:]
    src += "\nvar _, _ = time.Now, strconv.Itoa\n"
    if name == "noid":
        src += "var _, _ = rand.Read, hex.EncodeToString\n"
elif name == "sample":
    sub('type requestIDKey struct{}', '''type requestIDKey struct{}

type requestState struct {
	id     string
	warned atomic.Bool
}

var sampled atomic.Uint64''')
    sub('"strconv"\n', '"strconv"\n\t"sync/atomic"\n')
    sub('''	id, _ := ctx.Value(requestIDKey{}).(string)
''', '''	id := ""
	if state, ok := ctx.Value(requestIDKey{}).(*requestState); ok {
		state.warned.Store(true)
		id = state.id
	}
''')
    sub('r = r.WithContext(context.WithValue(r.Context(), requestIDKey{}, id))',
        'state := &requestState{id: id}\n\t\tr = r.WithContext(context.WithValue(r.Context(), requestIDKey{}, state))')
    sub(LOG, LOG.replace("if o.logger != nil {", "if o.logger != nil && (status >= 400 || state.warned.Load() || sampled.Add(1)%100 == 0) {"))
elif name != "diag":
    raise SystemExit("unknown variant")
OBS.write_text(src)

if name == "diag":  # goroutine dumps only; request path untouched
    main = root / "cmd/server/main.go"
    text = main.read_text().replace('"net/http"\n', '"net/http"\n\t_ "net/http/pprof"\n')
    text = text.replace('	logger.Info("HTTP listeners starting"', '	go func() { _ = http.ListenAndServe("127.0.0.1:6060", nil) }()\n	logger.Info("HTTP listeners starting"')
    main.write_text(text)
