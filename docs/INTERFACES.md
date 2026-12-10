# INTERFACES — Personal Data Quality & Reconciliation Engine

## 1. Engine Entrypoint (`PersonalDataQualityEngine.run`)

- **Signature**: `PersonalDataQualityEngine().run(bundle: dict, *, as_of_kst: str | None = None) -> dict`
- **Read-Only Contract**: Never mutates `bundle` or any external ledger (`read_only: true`, `auto_mutate_ledger: false`).
- **Input Bundle Keys**:
  - `as_of_kst`: Reference KST ISO-8601 timestamp (e.g. `"2026-12-10T02:16:17+09:00"`).
  - `source_statuses`: List of `{source_id, source_name, last_synced_at, fresh_threshold_hours?, stale_threshold_hours?}`.
  - `api_hub_status` *(optional)*: Hub status payload with a `tools` list (compatible with [personal-api-hub](https://github.com/alsgh9877/personal-api-hub) `Hub.status()`).
  - `transactions`: Card, cash, bank transfer, and webhook records (`tx_id`, `source`, `tx_type`, `status`, `amount_krw`, `merchant`, `timestamp`, `timezone`, `approval_no`, `linked_tx_id`, `memo`, `reported_date`).
  - `sleep_sessions`, `activitywatch_events`, `location_pings`: Raw life-data records with original timestamps/timezones.
  - `life_analytics`: Daily-summary payload with a `daily` (or `timeline`) array (`date`, `sleep_hours`, `steps`, `activity_minutes`, `spending_krw`, `focus_minutes`, optional `confirmed_zero_metrics`, `uncollected_metrics`).

## 2. Read-Only Integration Outputs

1. **LifeAnalytics Daily Briefing Block** (`report["integrations"]["life_analytics_briefing"]`):
   - `schema_version`: `"life_analytics_quality_briefing.v1"`
   - `lines` / `markdown`: Ready to append to any daily briefing/report.
2. **Unified Dashboard v2 Quality Card** (`report["integrations"]["unified_dashboard_v2_card"]`):
   - `schema_version`: `"unified_dashboard.quality_card.v1"`, `card_id`: `"life_data_quality_status"`, `page`: `"PERSONAL LIFE"`
   - Includes `badge` (`ok`/`fail`/`stale`/`unknown`), `quality_score` (0–100), `severity_counts`, `observation_states`, `source_freshness`, and `top_candidates` with `raw_evidence`.
3. **Control Dashboard Snapshot v2.0 Patch** (`report["integrations"]["control_snapshot_v2_patch"]`):
   - Matches `control-dashboard-snapshot.v2.schema.json` (`hero_card`, `service_entry`, `alert_entries` with `badge` in `{"ok","fail","unknown","stale"}`, `isoDatetimeKst`, and `sourceRef` tuples).
