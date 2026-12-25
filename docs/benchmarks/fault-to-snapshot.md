# Fault to alert to snapshot

One live run of each fault (variation 1) on 2026-12-25, 16 GB laptop, about 2.5 requests/s from Locust. Times are UTC and
seconds are counted from the moment the fault took effect.

| Fault | In effect | Alert | Alert active after | Snapshot rows (metrics / logs / spans) |
|---|---|---|---|---|
| `toxiproxy_latency` | 19:17:13 | `GatewayHighLatency` | 127 s | 2,781 / 19,751 / 78,458 |
| `bad_redis_url` | 19:28:39 | `GatewayHighErrorRate` | 86 s | 2,781 / 22,566 / 77,535 |
| `bad_deploy` | 19:39:47 | `GatewayHighErrorRate` | 93 s | 2,845 / 25,735 / 87,634 |

- Every snapshot has all five sources `ok`, is centred on the alert and passes the leak check. The injection time is not
  in it.
- Every fault cleared, and the alerts stopped 216-226 s after recovery. No alert fired in 10 fault-free minutes before
  the first run.
- **The first attempt failed** for two of the three faults. Loki could not return a page of large error lines (its
  internal message limit is 4 MB) and the exporter ran too many queries at once. Both are fixed, and all three faults
  were then run again; the table shows that second run.
- **Limits of this test:** one run per fault, variation 1 only. The faults were about 11 minutes apart, so each snapshot's
  30 minutes of history also contains the previous faults. Evaluation captures need at least 35 quiet minutes in between.
