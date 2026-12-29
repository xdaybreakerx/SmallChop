#!/usr/bin/env python3
"""Private unix-stream log sink. Usage: sink.py SOCKET RATE_FILE STATS_FILE. RATE: -1 unlimited, 0 stall, else bytes/s."""
import json, os, socket, sys, threading, time

path, rate_file, stats_file = sys.argv[1:4]
MARK = b'"http request completed"'
MAX_LIMITED_SECONDS, MAX_LIFETIME = 90, 500
stats = dict(bytes=0, completion_lines=0, warn=0)
lock = threading.Lock()
limited_since = [None]
budget = [0.0, time.monotonic()]


def rate():
    try:
        value = float(open(rate_file).read())
    except (OSError, ValueError):
        return -1
    if value < 0:
        limited_since[0] = None
        return -1
    limited_since[0] = limited_since[0] or time.monotonic()
    return -1 if time.monotonic() - limited_since[0] > MAX_LIMITED_SECONDS else value


def allowance():
    while True:
        r = rate()
        if r < 0:
            budget[0], budget[1] = 0.0, time.monotonic()
            return 65536
        with lock:
            now = time.monotonic()
            budget[0] = min(budget[0] + (now - budget[1]) * r, 4096.0)
            budget[1] = now
            if budget[0] >= 1024:
                budget[0] -= 1024
                return 1024
        time.sleep(0.005)


def serve(conn):
    tail = b""
    while True:
        data = conn.recv(allowance())
        if not data:
            return
        joined = tail + data
        with lock:
            stats["bytes"] += len(data)
            stats["completion_lines"] += joined.count(MARK)
            stats["warn"] += joined.count(b'"level":"WARN"')
        tail = joined[-(len(MARK) - 1):]


def report():
    start = time.monotonic()
    while time.monotonic() - start < MAX_LIFETIME:
        with open(stats_file + ".tmp", "w") as f:
            json.dump(stats, f)
        os.replace(stats_file + ".tmp", stats_file)
        time.sleep(0.2)
    os._exit(0)


server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(8)
threading.Thread(target=report, daemon=True).start()
while True:
    connection, _ = server.accept()
    threading.Thread(target=serve, args=(connection,), daemon=True).start()
