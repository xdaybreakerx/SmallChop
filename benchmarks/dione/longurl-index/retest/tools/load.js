import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';

// Offered-load script for part C2 (creates) and part D (redirects +/- creates).
// Every response is recorded: latency of ALL responses (incl. 503 and timeouts) and a counter per status.
const cfg = JSON.parse(__ENV.BENCH_CONFIG);
const fixtures = JSON.parse(open(__ENV.BENCH_FIXTURES));
const STATUSES = [200, 308, 400, 429, 500, 502, 503, 504, 0];

function mk(p) {
  const o = { lat: new Trend(p + '_lat', true), n: new Counter(p + '_n'), ok: new Counter(p + '_ok'),
              invalid: new Counter(p + '_invalid'), s: {} };
  for (const s of STATUSES) o.s[s] = new Counter(`${p}_status_${s}`);
  return o;
}
const create = mk('create');
const redirect = mk('redirect');

function record(o, res, valid) {
  o.n.add(1);
  o.lat.add(res.timings.duration);
  if (o.s[res.status] !== undefined) o.s[res.status].add(1);
  if (valid) o.ok.add(1); else o.invalid.add(1);
}

const scenarios = {};
const thresholds = {};
if (cfg.create_rate > 0) {
  scenarios.create = { executor: 'constant-arrival-rate', rate: cfg.create_rate, timeUnit: '1s', duration: `${cfg.duration}s`,
    preAllocatedVUs: cfg.vus, maxVUs: cfg.max_vus, gracefulStop: '15s', exec: 'doCreate' };
  thresholds['dropped_iterations{scenario:create}'] = ['count>=0'];
}
if (cfg.redirect_rate > 0) {
  scenarios.redirect = { executor: 'constant-arrival-rate', rate: cfg.redirect_rate, timeUnit: '1s', duration: `${cfg.duration}s`,
    preAllocatedVUs: cfg.vus, maxVUs: cfg.max_vus, gracefulStop: '15s', exec: 'doRedirect' };
  thresholds['dropped_iterations{scenario:redirect}'] = ['count>=0'];
}

export const options = {
  scenarios,
  thresholds,
  maxRedirects: 0,
  summaryTrendStats: ['avg', 'min', 'med', 'p(95)', 'p(99)', 'max'],
  systemTags: ['method', 'name', 'status', 'scenario', 'error_code'],
};

export function doCreate() {
  const url = `https://example.com/longurl/${cfg.token}/${exec.scenario.iterationInTest}`;
  const res = http.post(`${cfg.target}/shorten`, { url }, { timeout: `${cfg.timeout_ms}ms`, tags: { name: 'POST /shorten' } });
  const valid = res.status === 200 && typeof res.body === 'string' && /href="\/r\/[A-Za-z0-9]+"/.test(res.body);
  record(create, res, valid);
}

export function doRedirect() {
  const f = fixtures[exec.scenario.iterationInTest % cfg.fixtures_n];
  const res = http.get(`${cfg.target}/r/${f.code}`, { redirects: 0, timeout: `${cfg.timeout_ms}ms`, responseType: 'none', tags: { name: 'GET /r/{code}' } });
  record(redirect, res, res.status === 308 && res.headers['Location'] === f.destination);
}

export function handleSummary(data) {
  return { [__ENV.BENCH_SUMMARY]: JSON.stringify(data) + '\n' };
}
