"""Reduce one point's app.log to counts plus a short excerpt, then delete the raw log."""
import gzip, json, re

GC = re.compile(r"gc \d+ @[\d.]+s \d+%: .*? ms clock, ([\d.]+)\+([\d.]+)/([\d.]+)/([\d.]+)\+([\d.]+) ms cpu, (\d+)->(\d+)->(\d+) MB")


def reduce(directory):
    host = json.loads((directory / "host.json").read_text())
    start, end = host["start"][:26], host["end"][:26]
    path = directory / "app.log"
    s = dict(log_lines=0, log_bytes=0, request_log_lines=0, completion_lines_total=0, warn=0, error=0, gc_cycles=0, gc_cpu_ms=0.0)
    excerpt = []
    with path.open(errors="replace") as f:
        for number, line in enumerate(f):
            stamp, _, body = line.partition(" ")
            inside = start <= stamp[:26] <= end
            completion = '"http request completed"' in body and '"/r/{code}"' in body
            s["completion_lines_total"] += completion
            g = GC.match(body)
            bad = '"level":"WARN"' in body or '"level":"ERROR"' in body
            if number < 40 or bad and len(excerpt) < 400:
                excerpt.append(line)
            if not inside:
                continue
            if g:
                a, b, c, _, e = map(float, g.groups()[:5])
                s["gc_cycles"] += 1
                s["gc_cpu_ms"] += a + b + c + e
            s["log_lines"] += 1
            s["log_bytes"] += len(body.encode())
            s["request_log_lines"] += completion
            s["warn"] += '"level":"WARN"' in body
            s["error"] += '"level":"ERROR"' in body
    (directory / "logstats.json").write_text(json.dumps(s, indent=2) + "\n")
    (directory / "app.log.excerpt").write_text("".join(excerpt))
    path.unlink()
    for other in directory.parent.rglob("*.log"):
        if other.name == "app.log":
            other.unlink()
