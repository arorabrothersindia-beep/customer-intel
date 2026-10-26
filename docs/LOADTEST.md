# Load test: 300 customers per night

Run on 2026-10-27, dev laptop (Windows 11, Postgres 17 in Docker), `tests/test_load.py`:

```powershell
$env:LOAD_TEST = "1"; $env:REQUIRE_DB = "1"; uv run python -m pytest tests/test_load.py -s
```

The real worker loop (5 threads, Postgres queue) runs every step for 300 customers.
External calls are fakes with realistic latency scaled by 0.01; measured overhead is
added back to unscaled latencies to project a real night.

| Assumed real latency per call | Seconds |
|---|---|
| Website page | 2 |
| Provider profile / posts | 8 / 40 |
| Model extract / verify / images / pitch | 20 / 10 / 12 / 25 |

Faults injected: 10% of primary provider calls fail (fallback answers), 5% of profiles private.

## Result

| Measure | Value |
|---|---|
| Customers finished | 300 of 300 (282 done, 18 partial: private profiles, gaps shown) |
| Failed steps, steps run twice | 0, 0 |
| Reports | 300 |
| Overhead per customer (DB, queue, parsing) | 331 ms |
| Projected real night at 5 threads | 2.0 h (limit 8 h) |
| Cost per customer (fake token counts at configured prices) | avg Rs 2.56, max Rs 2.74 (PRD: Rs 8 avg, Rs 15 stop) |
| Ledger check | sum of run costs = provider + model ledgers |
| Provider calls | primary 550, fallback 90 |

Step timings (scaled): website 21 ms, social 9 ms, collect 499 ms median (898 ms p95),
analyze 510 ms, report 284 ms.

## Reading it

- Throughput is bound by provider and model latency, not by the app. Overhead is about
  1% of a customer's real time; doubling `WORKER_CONCURRENCY` roughly halves the night.
- Real provider actors can be slower than 40 s; at 120 s per posts call the projection is
  about 4.2 h, still inside the night.
- Cost uses fake token counts (9K in / 900 out for extraction). Rerun the cost check with
  real keys on the 30-customer test set before the pilot (PLAN gate).
