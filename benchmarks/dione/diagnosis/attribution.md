## Steps: difference of medians; * = per-run ranges do not overlap

### 8000 RPS
| step | app_cpu_us_req | p50 | p95 | p99 | throttled_s | dockerd_us_req | containerd_us_req | gc_cpu_ms |
|---|---|---|---|---|---|---|---|---|
| residual | +1.263 | +0.003 | +0.024 | +0.524* | +0.000 | +0.267 | +0.139 | +12.004 |
| request ID | +1.136 | +0.002 | -0.010 | +0.136 | +0.000 | -0.178 | +0.200 | +26.640* |
| metrics | +1.699 | +0.003 | -0.005 | -0.457* | +0.000 | -0.155 | -0.075 | +2.970 |
| JSON encode | +7.713 | +0.010 | +0.016 | +0.567* | +0.009 | +0.248 | -0.407 | +3.569 |
| write + Docker | +11.495* | +0.036* | +0.219* | +1.219* | +0.039* | +35.167* | +16.174* | +8.020 |
| completion log total | +19.208* | +0.047* | +0.236* | +1.786* | +0.048* | +35.415* | +15.767* | +11.589 |
| total | +23.306* | +0.054* | +0.245* | +1.989* | +0.048* | +35.349* | +16.031* | +53.203* |
| sample vs cand | -18.271* | -0.045* | -0.222* | -1.051 | -0.047* | -34.099* | -15.284* | -18.802 |
| rotation vs cand | -0.673 | -0.002 | +0.062 | +0.023 | -0.007 | -0.332 | +0.373 | -117.746* |
| non-blocking vs cand | -0.055 | -0.001 | -0.055 | -0.582 | -0.004 | +2.170 | +0.533 | -9.707 |

Paired same-repetition app CPU µs/request differences (median [min, max]):
- residual: +0.8 [+0.5, +1.3], n=3
- request ID: +2.7 [+1.0, +3.4], n=3
- metrics: +1.6 [+1.4, +1.7], n=3
- JSON encode: +8.0 [+7.4, +8.0], n=3
- write + Docker: +10.9 [+9.6, +11.5], n=3
- completion log total: +18.3 [+17.6, +19.5], n=3
- total: +23.3 [+22.9, +23.5], n=3
- sample vs cand: -17.9 [-18.3, -17.4], n=3
- rotation vs cand: -0.8 [-1.7, -0.7], n=3
- non-blocking vs cand: +0.2 [-0.1, +0.3], n=3

#38 thresholds against base:
- noid: within thresholds
- idonly: p99 +22%
- nolog: within thresholds
- discard: p99 +26%
- cand: p95 +74%, p99 +67%, app_cpu_us_req +27%
- sample: p99 +32%
- cand-rot: p95 +92%, p99 +68%, app_cpu_us_req +26%
- cand-nb: p95 +57%, p99 +48%, app_cpu_us_req +27%

### 11000 RPS
| step | app_cpu_us_req | p50 | p95 | p99 | throttled_s | dockerd_us_req | containerd_us_req | gc_cpu_ms |
|---|---|---|---|---|---|---|---|---|
| residual | +1.921 | +0.011 | +0.457 | +1.609 | +0.115 | +2.137 | +0.073 | +27.637 |
| request ID | +0.849 | +0.001 | +0.020 | -1.210 | -0.063 | -0.936 | +0.118 | +57.379 |
| metrics | +2.672 | +0.012 | +0.808 | +2.404 | +0.423 | +2.194 | -0.227 | -16.747 |
| JSON encode | +3.203* | +0.012 | +2.941* | +4.097* | +1.992* | -1.369 | +0.269 | +91.079 |
| write + Docker | +0.784* | +0.101* | +10.077* | +12.328* | +3.257* | +26.959* | +12.789* | +66.302* |
| completion log total | +3.987* | +0.112* | +13.018* | +16.424* | +5.249* | +25.590* | +13.058* | +157.381* |
| total | +9.429* | +0.137* | +14.302* | +19.228* | +5.723* | +28.985* | +13.022* | +225.650* |
| sample vs cand | -1.930* | -0.105* | -12.598* | -16.886* | -4.603* | -24.207* | -12.592* | -162.812* |
| rotation vs cand | -0.365 | +0.004 | +3.739 | +3.252 | +0.929 | +0.695 | +0.292 | -358.640* |
| non-blocking vs cand | -0.748 | -0.052 | -3.298 | -3.669 | -1.313 | -1.504 | +0.086 | -33.079 |

Paired same-repetition app CPU µs/request differences (median [min, max]):
- residual: +0.8 [+0.3, +2.7], n=3
- request ID: +1.2 [+0.8, +2.2], n=3
- metrics: +2.2 [+1.7, +2.7], n=2
- JSON encode: +3.5 [+3.2, +3.8], n=2
- write + Docker: +0.8 [+0.7, +0.8], n=3
- completion log total: +4.3 [+4.0, +4.6], n=2
- total: +8.9 [+4.7, +10.2], n=3
- sample vs cand: -2.0 [-5.5, -1.9], n=3
- rotation vs cand: -0.2 [-0.6, +0.2], n=2
- non-blocking vs cand: -0.6 [-0.7, -0.1], n=3

#38 thresholds against base:
- noid: p95 +45%, p99 +24%
- idonly: p95 +47%
- nolog: p95 +127%, p99 +41%
- discard: p95 +419%, p99 +101%
- cand: p95 +1418%, p99 +282%
- sample: p95 +169%, p99 +34%
- cand-rot: p95 +1789%, p99 +330%
- cand-nb: p95 +1091%, p99 +228%
