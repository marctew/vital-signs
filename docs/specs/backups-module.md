# Backups module (SafeHarbour)

From SafeHarbour's brief of 2 Dec 2026. Built in `pages/backups/` and `fetch_backups` / `parse_backups` in `server/modules.py`.

## Source

SafeHarbour (LXC 464, `http://192.168.4.91:8650`) follows Design Uniformity's `API-STANDARD.md`. A **read** token
(`sh_…`, Settings → System → API tokens) is sent as `Authorization: Bearer sh_…`. Feeds from SafeHarbour commit `80ed9f6`.

- `GET /api/v1/feeds/live`: running runs first, then queued in start order; empty `items` is idle; `refresh_s` 5.
  `meta`: `run_id`, `job`, `job_type` (`snapshot` | `pbs`), `kind` (`backup` | `prune` | `check` | `restore`),
  `status` (`running` | `queued`), `first_run`, `phase`, `percent`, `bytes_done`, `total_bytes`, `files_done`,
  `total_files`, `eta_s`, `current_file`, `started_at`. The numbers are `null` while unknown (connecting, waiting for
  PBS, reading indexes; prunes and checks only ever have a `phase`). `current_file` is a file name, never a path, but
  can be personal. `total_bytes` can rise in a backup's first minutes. `url` links to the run in SafeHarbour.
- `GET /api/v1/feeds/runs?limit=N`: newest first; `meta.status` `success` | `warning` | `failed` | `cancelled`
  (skip `running` / `queued`), `kind`, `job`, `bytes_added`, `duration_s`; `at_label` ready to show.
- Errors: `401` wrong or missing token, `403` revoked, connection refused when down.

## Behaviour

- Polled every 4 s (provider cache), page refresh 5 s. Errors go through the usual failure backoff and fallback to the
  last good data; 401/403 read "did not accept the token".
- `live` is always fetched; `runs?limit=8` only when `live` is empty and `idle_mode` is `recent`, keeping the first 4
  finished runs.
- The server returns `{"state", "running", "queued", "recent", "fetched"}`. `current_file` is dropped (and any path
  stripped) unless `show_file`; queued jobs are dropped unless `show_queued`. The run's `url` is not passed on: screens
  aren't touch-driven yet.
- Accent defaults to SafeHarbour's graphite `#64748b` (a module may override a common option's default).

## Out of scope

Starting or stopping jobs (would need a write token); SafeHarbour's device watches (`feeds/problems`, a later module).
