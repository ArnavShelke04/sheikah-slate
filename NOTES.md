# Notes

Decisions and deviations from the build plan, newest first. When a requirement is unclear
or an API response differs from the plan, record it here and pick the simplest option that
keeps the demo working.

## M0 scaffold (Dec 17, 2026)

- Python pinned to 3.12 via `requires-python = ">=3.12,<3.13"` and a committed `uv.lock`.
  The host has 3.14, which OR-Tools does not support yet.
- `docker-compose.yml` starts `app` only. `valhalla` joins at M4, `proxy` at M8.
- Scheduler is not wired yet; `/health` reports `null` poll times until M1 adds the pollers.
- `app/events.py` is an in-process asyncio queue bus. Revisit if the Lambda path is chosen,
  where SQS replaces it.
- `app/planner/candidates.py` is a score-sorted stub so the package shape exists. The real
  candidate pipeline (time bound, status factor, top 50) lands at M5.
- `data/risk_rules.yaml` is seeded from the plan's starting thresholds; M2 is the first
  consumer and may adjust keys.

## Open questions

- Demo region: Uttarakhand and/or Himachal Pradesh. Needed before M3 seeding and M4 tiles.
- Travel mode: plan assumes driving. Trekking or public transport would need another cost model.
- Domain for HTTPS, or CloudFront in front of the instance.
- Team confirmed Python for OR-Tools.
