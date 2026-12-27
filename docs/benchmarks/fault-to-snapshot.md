# Fault to alert to snapshot

## Clean recordings (2026-12-27)
Variation 1 of each fault, recorded unattended with `fault_injector record` (seed 1) at commit `a0d315b`, 16 GB laptop, about
2.5 requests/s. Each snapshot covers 15 minutes before the alert and 5 after it. Times are UTC; seconds count from the
moment the fault took effect.

| | `bad_deploy` | `bad_redis_url` | `toxiproxy_latency` |
|---|---|---|---|
| Incident | `inc-20261227T010000Z-4e1894` | `inc-20261227T020000Z-97c662` | `inc-20261227T030000Z-ec5134` |
| In effect | 01:35:22 | 02:37:20 | 03:08:39 |
| Alert | `GatewayHighErrorRate` | `GatewayHighErrorRate` | `GatewayHighLatency` |
| Alert active after | 88 s | 90 s | 131 s |
| Rows (metrics / logs / spans) | 1,701 / 13,132 / 56,585 | 1,701 / 17,286 / 55,358 | 1,701 / 11,960 / 56,861 |
| Size | 2.0 MB | 2.1 MB | 2.0 MB |
| Longest pause between gateway requests | 8.0 s | 3.2 s | 3.7 s |
| Failed checkouts when the fault began (2 min) | 9 % | 2-3 % | 0 % |
| Checkout p95 in the 20 minutes before | 70 ms | 133 ms | 71 ms |
| Host CPU, mean / worst 90 s | 46 % / 60 % | 19 % / 22 % | 18 % / 19 % |

- Every case passed all gates at the first attempt: all five sources `ok`, the expected alert, two releases and two
  restarts without a release in each snapshot, no trace of another fault, no leak.
- The failed checkouts before a fault come from the harmless events: a service is away for a few seconds while its
  container is replaced. The error alert needs more than 20 % for a minute.
- A case took 32 minutes on a quiet laptop (latency) and 61 minutes when other work kept the checkout p95 above the limit
  for half an hour (Redis URL). For 34 cases, plan about 18 hours on an idle machine.
- The bad deploy ran while the laptop was fairly busy (46 % CPU, limit 50 %).
- **Limits:** one run per fault, variation 1 only.
- This table gives the answers away and the tools were tried out on these three, so **none of them counts in scores**.
  The `bad_deploy` snapshot is committed for CI. Scored cases are recorded later and their answers stay private.

## First runs (2026-12-25)
These prove only that the pipeline works: they contain earlier faults and a pause in the traffic, and the events in them
give the answer away. The clean recordings above replace them.

One live run of each fault (variation 1) on 2026-12-25, 16 GB laptop, about 2.5 requests/s from Locust. Times are UTC and
seconds are counted from the moment the fault took effect.

| Fault | In effect | Alert | Alert active after | Snapshot rows (metrics / logs / spans) |
|---|---|---|---|---|
| `toxiproxy_latency` | 19:17:13 | `GatewayHighLatency` | 127 s | 2,781 / 19,751 / 78,458 |
| `bad_redis_url` | 19:28:39 | `GatewayHighErrorRate` | 86 s | 2,781 / 22,566 / 77,535 |
| `bad_deploy` | 19:39:47 | `GatewayHighErrorRate` | 93 s | 2,845 / 25,735 / 87,634 |

- Every snapshot has all five sources `ok`, is centred on the alert and passes the leak check. The injection time is not
  in it.
- Every fault cleared, and the alerts stopped 216-226 s after recovery. In a separate check before
  the first attempt (18:23-18:33 UTC), no alert fired in 10 fault-free minutes.
- **The first attempt failed** for two of the three faults. Loki could not return a page of large error lines (its
  internal message limit is 4 MB) and the exporter ran too many queries at once. Both are fixed, and all three faults
  were then run again; the table shows that second run.
- **Limits of this test:** one run per fault, variation 1 only. The faults were about 11 minutes apart, so each snapshot's
  30 minutes of history also contains the previous faults. The recorder now waits for 20 quiet
  minutes and exports 15 minutes of history.
