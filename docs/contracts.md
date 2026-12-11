# Accounting, API, and reliability contracts

Baseline approved: 2026-02-14
Documentation reviewed: 2026-09-12
Status: Maintained contracts and explicitly identified operational targets

## Purpose

This document defines accounting, ingestion, API, export, and reliability contracts.
The [technical reference](technical_reference.md) describes their runtime integration;
the [operations guide](operations.md) distinguishes installed procedures from recovery targets.
The [original freeze sheet](archive/MVP_spec_freeze.md) preserves approval history.

Rules:
- Values here are normative for code, tests, API responses, and UI labels.
- If a value changes, update this document and matching fixtures in the same change.

## Global decisions

- Account scope: strictly single IBKR account.
- Single-account API contract: `account_id` remains internal-only in API payloads; backend data-access layers use one fixed configured account context.
- Base reporting currency: `USD`, fixed at initial setup and immutable.
- Time policy: interpret offset-free trade times in `America/New_York`, honor explicit offsets and persist timestamps in UTC; use `Asia/Jerusalem` for timestamp display and timestamp-derived business boundaries. Explicit Flex statement dates retain their reported calendar date. UI date-only values use zero-padded `dd/mm/yy`; UI timestamps use zero-padded `dd/mm/yy hh:mm` with 24-hour time. API payloads retain their ISO date and UTC timestamp contracts.
- Ingestion overlap policy: single active run lock; reject overlapping triggers with `409` and message `run already active`.
- Live report context: exactly one broker account, consistent header/row account IDs, and AccountInformation USD base currency. Bind to successful broker history, not the internal account label.
- Publication is atomic across canonical events, projections, artifact completion and success audit. Persist downloaded evidence before validation. Session ownership covers the whole ingestion/replay run; recover abandoned started rows only after acquiring ownership.
- Live execution conflicts fail with `TRADE_CONSISTENCY_CONFLICT`: identity, instrument, side, quantity, timestamp, currency, price, commission, fees, option multiplier and net cash are protected. Derived broker valuation/FX/description fields may refresh. Replay applies the same execution-consistency checks before restoring source provenance.
- Failed atomic publications do not invalidate duplicate skips; no per-version run marker is maintained.
- Authentication hardening for proxy headers/trust assumptions: not implemented; access is restricted to a trusted network or an operator-managed reverse proxy.
- Reverse-proxy identity header contract validation in application code: not implemented; access is restricted to a trusted network or an operator-managed reverse proxy.

## Reference basis used for this baseline

- `references/finx-reports-ib/ngv_reports_ibkr/unified_df.py` (execution-ID dedup and unified trade mapping)
- `references/finx-reports-ib/data/unified_trades.md` (schema contracts and UTC normalization pattern)
- `references/ibflex/ibflex/Types.py` (`Trade`, `OpenPosition`, and corporate-action identifiers such as `actionID`, `transactionID`, `ibExecID`)
- `references/ibflex/ibflex/enums.py` (cash action and corporate-action `Reorg` taxonomy)
- `references/flexquery/flexquery/transform_csv.py` (stable CSV field ordering and explicit fieldname contracts)

---

## 1) Canonical Event Natural Keys by Type

Goal: define exact UPSERT natural keys for deterministic replay and deduplication.

| Event Type | Natural Key Fields (ordered) | Uniqueness Constraint Name | Collision Handling Rule | Notes |
|---|---|---|---|---|
| `trade_fill` | `account_id`, `ib_exec_id` | `uq_event_trade_fill_account_exec` | Ingestion and replay reject conflicting execution identity/economics, refresh validated derived figures, and retain earliest successful origin. | Mirrors execution-level identity in references (`fill_execution_id`/`ibExecID`). |
| `cashflow` | `account_id`, `transaction_id`, `cash_action`, `currency` | `uq_event_cashflow_account_txn_action_ccy` | Refresh incoming date, effective timestamp, amount, base amount, withholding, fees, and source/run pointers; replace instrument only when the incoming instrument is non-null. Set `is_correction` on amount/date changes and retain an existing correction flag. | `transactionID` is present across IB Flex sections and is the primary anchor. |
| `fx` | `account_id`, `transaction_id`, `currency`, `functional_currency` | `uq_event_fx_account_txn_ccy_pair` | If duplicate key reappears, UPSERT computed fields and preserve first-seen source row pointer. | Uses transaction identity first, then currency pair for deterministic uniqueness. |
| `corp_action` | `account_id`, `action_id`; also `account_id`, `transaction_id`, `conid`, `report_date_local`, `reorg_code` | `uq_event_corp_action_account_action`; `uq_event_corp_action_fallback` | With `action_id`, UPSERT targets the action key; without it, UPSERT targets the fallback tuple and marks a conflicting row manual/provisional. Both uniqueness constraints are always present, subject to PostgreSQL NULL semantics. A collision on the other constraint fails publication rather than creating a manual case. | The fallback constraint is not conditional on `action_id` being null. |

Acceptance checks:
- Reprocessing same raw input produces identical canonical row identities.
- Duplicate business events are not created across reruns.
- Historical replay resolves each selected event to its latest successful application across account periods and queries; failed versions do not override successful corrections.
- Rebuilding a missing trade uses immutable fields from its earliest recorded successful application and overlays only supported corrections from its latest application. Deleted failed-write origins are not inferred.

---

## 2) Fallback Hierarchies (EOD Marks and Execution FX)

Goal: define deterministic ordered source lists and tie-break behavior.

### 2.1 EOD Mark Fallback

| Priority | Source | Eligibility Condition | Tie-Break Rule | Missing-Data Behavior |
|---|---|---|---|---|
| 1 | `OpenPositions.markPrice` | Matching instrument/date and FIFO quantity, with strictly positive mark and multiplier | Highest source priority always wins | If unavailable, continue to priority 2 |
| 2 | `Trades.closePrice` | At least one trade row for `conid` on target `report_date` with non-null `closePrice` | Last eligible row in the deterministic trade ordering below | If unavailable, continue to priority 3 |
| 3 | Last execution `tradePrice` on or before target `report_date` | Trade exists for `conid` with non-null `tradePrice` | Last eligible row in the deterministic trade ordering below | Use value but mark valuation as provisional with persisted `valuation_source=trades_last_trade_price` |

Trade candidates are ordered ascending by execution timestamp, numeric transaction ID
(NULLS FIRST), textual transaction ID (NULLS FIRST), source raw-record UUID, then event
UUID; the last eligible row wins. This retains a deterministic distinction between IDs
such as `01` and `1` even when their numeric values match.

Marks and close prices are multiplied by the contract multiplier; last-trade prices also
divide by the applicable subsequent corporate-action adjustment factor. A zero position
uses zero with `valuation_source=no_open_position` outside completed broker authority.

If all three sources are missing, valuation is marked provisional and diagnostic code `EOD_MARK_MISSING_ALL_SOURCES` is emitted.

Broker-authority rule: completed `OpenPositions` artifacts follow the broker-authoritative
reconciliation design in [broker-position reconciliation design](superpowers/specs/2026-08-21-broker-position-reconciliation-design.md).
For an exact FIFO/broker quantity match, broker mark, positive multiplier, and FX are required
to compute economic unrealized P&L; priorities 2 and 3 apply only outside completed broker
position authority.

When a statement declares a business date, explicit OpenPositions row dates must match
it. A missing optional row date inherits the statement date. Ingestion retains and rejects
reports with contradictory row dates. Historical rebuilds flag affected snapshots provisional
and leave their broker valuation unavailable. Portfolio, account insights, and reconciliation
withhold affected broker position comparisons from inconsistent published sections.

### 2.2 Execution FX Fallback

If currency equals functional currency after trimming and uppercasing, return `1.0`
with `fx_source=base_currency` before consulting any trade or conversion-rate source.
The hierarchy below applies to non-base currencies.

| Priority | Source | Eligibility Condition | Tie-Break Rule | Missing-Data Behavior |
|---|---|---|---|---|
| 1 | `Trades.fxRateToBase` | Event row has strictly positive `fxRateToBase`; no net-cash denominator is required | Highest source priority always wins | If unavailable, continue to priority 2 |
| 2 | Derived from `netCashInBase / netCash` | Both values are present, `netCash != 0`, and the absolute quotient is positive | Use the positive `abs(netCashInBase) / abs(netCash)` Decimal quotient under the active Decimal context; no explicit ten-place quantization | If unavailable, continue to priority 3 |
| 3 | `ConversionRates` for (`currency`, base, `report_date`) | Matching pair has a strictly positive rate on the report date (or nearest previous eligible date) | Pick exact date first, otherwise nearest previous date; within same date pick latest `ingestion_run_id`, then highest raw record primary key | If unavailable, mark the non-base-currency calculation provisional and leave economic FX output unavailable |

If all three sources are missing for non-base currency events, emit diagnostic code `FX_RATE_MISSING_ALL_SOURCES`.

Acceptance checks:
- Same inputs always produce same valuation and economic FX outputs.
- Diagnostics explain which fallback source was applied.

---

### 2.3 Cash conversions and unavailable values

Cash amounts use the supplied `amountInBase` in the reporting currency first.
For other amounts and local deductions, base currency uses 1. A positive
`CashTransaction.fxRateToBase` precedes the exact or nearest earlier daily rate.
Apply this order to the ledger, dividend and cost summaries, and reconciliation.

Missing historical FX makes dependent cost and P&L amounts unavailable. Currency
and label totals are unavailable if any contributing amount is unknown. A known
market value remains visible separately. JSON uses `null` and CSV uses a blank field.

## 3) Corporate Action Auto-Handle Allowlist

Goal: explicitly list which action types are auto-resolved vs mandatory manual.

| Action Type | Auto or Manual | Conditions for Auto | If Manual, Blocking Scope | Rationale |
|---|---|---|---|---|
| `FORWARDSPLIT (FS)` | Auto | One-to-one deterministic split ratio present | N/A | Deterministic quantity/cost basis transform |
| `REVERSESPLIT (RS)` | Auto | One-to-one deterministic reverse-split ratio present | N/A | Deterministic inverse quantity/cost basis transform |
| `STOCKDIV (SD)` | Auto | Deterministic stock dividend factor available | N/A | Deterministic lot adjustment |
| `CASHDIV (CD)` | Manual | N/A | Affected instrument remains provisional until payment and withholding are verified | CashTransactions is the cash accounting source; a CorporateActions row alone cannot establish whether the payment is already represented there |
| `SPINOFF (SO)` | Manual | N/A | Affected outputs remain provisional until accounting is resolved | Requires discretionary cost-basis allocation |
| `MERGER (TC)` | Manual | N/A | Affected outputs remain provisional until accounting is resolved | Consideration mix and ratio ambiguity |
| `RIGHTSISSUE (RI/SR)` | Manual | N/A | Affected outputs remain provisional until accounting is resolved | Election/valuation ambiguity |
| `CHOICEDIV (CH/HD/HI)` | Manual | N/A | Affected outputs remain provisional until accounting is resolved | Election-based action, not deterministic |
| `GENERICVOLUNTARY (GV)` | Manual | N/A | Affected outputs remain provisional until accounting is resolved | Explicitly non-deterministic without user choice |

Manual handling now includes verified split corrections, paired security transfers, and
single-security distributions with explicit basis. Preview/apply recalculates accounting;
status acknowledgement alone cannot clear uncertainty. Unsupported parent-basis allocation,
incomplete transfers, and cash matching remain provisional. See the
[corporate-action workflow](technical_reference.md#corporate-action-review-workflow-task-8)
for eligibility, source binding, invalidation, and replay rules.

Manual workflow minimum fields:
- `case_id`
- `action_type`
- `instrument_id`
- `status` (`open`, `resolved`, `dismissed`)
- `owner`
- `resolution_note`
- `resolved_at_utc`

Acceptance checks:
- Any non-allowlisted corporate action becomes mandatory manual.
- Affected outputs remain provisional until accounting is resolved; status-only acknowledgement does not resolve it.
- Unresolved manual cases do not block unrelated instruments or global report generation; only affected instruments carry provisional status and unresolved counters.

---

## 4) Reconciliation Tolerance Matrix

Goal: define exact numeric thresholds and precision for mismatch evaluation.

| Metric | Currency | Absolute Threshold | Relative Threshold | Decimal Precision | Comparison Formula |
|---|---|---|---|---|---|
| `realized_pnl` | Per currency minor unit | `max(0.01, minor_unit)` | `0.0001` | Currency precision (`USD/EUR/ILS=2`, `JPY=0`) | `abs(a-b) <= abs_tol OR abs(a-b)/max(abs(b),1e-9) <= rel_tol` |
| `unrealized_pnl` | Per currency minor unit | `max(0.01, minor_unit)` | `0.0001` | Currency precision (`USD/EUR/ILS=2`, `JPY=0`) | `abs(a-b) <= abs_tol OR abs(a-b)/max(abs(b),1e-9) <= rel_tol` |
| `fees` | Per currency minor unit | `max(0.01, minor_unit)` | `0.0001` | Currency precision (`USD/EUR/ILS=2`, `JPY=0`) | `abs(a-b) <= abs_tol OR abs(a-b)/max(abs(b),1e-9) <= rel_tol` |
| `withholding_tax` | Per currency minor unit | `max(0.01, minor_unit)` | `0.0001` | Currency precision (`USD/EUR/ILS=2`, `JPY=0`) | `abs(a-b) <= abs_tol OR abs(a-b)/max(abs(b),1e-9) <= rel_tol` |
| `position_qty` | N/A | `0.000001` | `0` | 6 | `abs(a-b) <= 0.000001` |

Acceptance checks:
- Backend diff engine and UI use the same matrix values.
- Tests verify pass/fail boundary behavior at threshold edges.

---

## 5) Reliability SLO Targets

These are policy targets. The current operations endpoint evaluates success rate and
duration over 30 days; the original 14-day p95 target below remains a policy target,
not a claim that the endpoint implements a separate 14-day window.

Goal: define measurable reliability targets and alert thresholds.

| SLO Metric | Target | Measurement Window | Alert Threshold | Owner | Remediation Trigger |
|---|---|---|---|---|---|
| Ingestion success rate | `>= 99.0%` successful scheduled runs | Rolling 30 days | Alert if `< 98.0%` | App owner | Two consecutive failures or 30-day breach |
| Max ingestion duration | `p95 <= 15 minutes` | Rolling 14 days | Alert if any run `> 30 minutes` | App owner | Timeout breach or backlog risk |
| Recovery time objective (RTO) | `<= 4 hours` to restore successful daily ingestion after incident | Per incident | Alert if unresolved at `2 hours` | App owner | Incident open beyond warning threshold |

Acceptance checks:
- Targets are observable from runtime metrics/logs.
- Alerts can be simulated in test/staging runbooks.
- The original observability target called for `run_id`, `stage`, `status`, `started_at_utc`, `ended_at_utc`, `duration_ms`, `source_section`, `source_record_ref`, `error_code`, `error_message`, `exception_type`, `stack_trace`, `retry_count`, and `next_retry_at_utc`. This is a historical target, not the emitted field schema.
- Current timeline events contain `stage`, `status`, `at_utc`, and optional stage-specific `details`. Ingestion failures use `details.error_type`, `details.error_message`, and `details.traceback`; duration, source, and retry details depend on the stage.
- Run detail responses supply `ingestion_run_id`, `started_at_utc`, `ended_at_utc`, `duration_ms`, `error_code`, `error_message`, and the `diagnostics` array in the run envelope. Run IDs and timing fields are not repeated in every timeline event. See section 9.4 for retry fields.

---

## 6) CSV Export Contracts per Endpoint

Goal: lock stable schema per report endpoint.

### 6.1 Endpoint: `GET /reports/pnl/by-instrument`

| Column Name | Type | Nullable | Description | Order |
|---|---|---|---|---|
| `report_date_local` | `date` | No | Report date in `Asia/Jerusalem` | 1 |
| `instrument_id` | `uuid` | No | Internal instrument identifier | 2 |
| `conid` | `text` | No | IBKR canonical instrument identifier | 3 |
| `symbol` | `text` | No | Instrument symbol | 4 |
| `currency` | `text` | No | Reporting currency | 5 |
| `position_qty` | `decimal(24,8)` | No | Open quantity at report boundary | 6 |
| `cost_basis` | `decimal(24,8)` | Yes | Open cost basis | 7 |
| `realized_pnl` | `decimal(24,8)` | Yes | Realized P&L in report currency | 8 |
| `unrealized_pnl` | `decimal(24,8)` | Yes | Unrealized P&L in report currency | 9 |
| `total_pnl` | `decimal(24,8)` | Yes | `realized_pnl + unrealized_pnl` | 10 |
| `provisional` | `boolean` | No | True if affected by unresolved manual case | 11 |

### 6.2 Endpoint: `GET /reports/pnl/by-label`

| Column Name | Type | Nullable | Description | Order |
|---|---|---|---|---|
| `report_date_local` | `date` | No | Report date in `Asia/Jerusalem` | 1 |
| `label_id` | `uuid` | No | Label identifier | 2 |
| `label_name` | `text` | No | Label display name | 3 |
| `instrument_count` | `integer` | No | Count of instruments in label group | 4 |
| `realized_pnl` | `decimal(24,8)` | Yes | Group realized P&L | 5 |
| `unrealized_pnl` | `decimal(24,8)` | Yes | Group unrealized P&L | 6 |
| `total_pnl` | `decimal(24,8)` | Yes | Group total P&L | 7 |
| `fees` | `decimal(24,8)` | No | Group fees total | 8 |
| `withholding_tax` | `decimal(24,8)` | No | Group withholding total | 9 |
| `provisional` | `boolean` | No | True if any contributing row is provisional | 10 |

### 6.3 Endpoint: `GET /reports/reconciliation/diff`

| Column Name | Type | Nullable | Description | Order |
|---|---|---|---|---|
| `report_date_local` | `date` | No | Report date in `Asia/Jerusalem` | 1 |
| `instrument_id` | `uuid` | No | Internal instrument identifier | 2 |
| `conid` | `text` | No | IBKR canonical instrument identifier | 3 |
| `symbol` | `text` | No | Instrument symbol | 4 |
| `metric` | `text` | No | Compared metric name | 5 |
| `broker_value` | `decimal(24,8)` | Yes | Broker-aligned value | 6 |
| `economic_value` | `decimal(24,8)` | Yes | Economic value | 7 |
| `abs_diff` | `decimal(24,8)` | Yes | Absolute difference | 8 |
| `rel_diff` | `decimal(24,8)` | Yes | Relative difference | 9 |
| `tolerance_abs` | `decimal(24,8)` | No | Applied absolute tolerance | 10 |
| `tolerance_rel` | `decimal(24,8)` | No | Applied relative tolerance | 11 |
| `within_tolerance` | `boolean` | No | Whether diff passes policy | 12 |
| `formula_context` | `text` | Yes | Formula/rule identifier text | 13 |
| `source_event_id` | `uuid` | Yes | Canonical event link | 14 |
| `source_raw_record_id` | `uuid` | Yes | Raw row provenance link | 15 |
| `provisional` | `boolean` | No | True if unresolved manual case affects output | 16 |

Schema versioning:
- Current schema version: `v1`
- Breaking-change policy: increment version and keep fixtures per version.

Acceptance checks:
- Exports are deterministic in column order and naming.
- Fixture regression tests validate schema and sample rows.

---

## 7) Derived Diagnostics Retention and Archival

The table retains the approved retention and restore targets. The installed job archives
old ingestion-run diagnostics to checksum-verified compressed JSONL before clearing their
payloads; it does not implement separate monthly reprocess or snapshot archive pipelines.
See [diagnostic retention](operations.md#diagnostic-retention) for the current procedure.

Goal: define bounded retention for high-volume derived diagnostics while keeping raw data indefinitely.

| Data Class | Keep Duration | Archival Policy | Purge Method | Restore Expectation |
|---|---|---|---|---|
| Ingestion diagnostics | 60 days hot | Archive monthly to compressed JSONL (`.jsonl.gz`) by run date | Purge hot rows older than 60 days after archive checksum success | Restorable to analysis tables within 4 hours |
| Reprocess diagnostics | 60 days hot | Archive monthly to compressed JSONL (`.jsonl.gz`) by run date | Purge hot rows older than 60 days after archive checksum success | Restorable to analysis tables within 4 hours |
| Snapshot diagnostics | 60 days hot | Archive monthly aggregates only (not full row-level payload) | Purge full-row diagnostics older than 60 days | Aggregate-level restore available within 24 hours |

Acceptance checks:
- Retention jobs run without deleting immutable raw payloads.
- Archived diagnostics remain queryable within agreed restore process.

---

## 8) Required Flex Section Matrix

Goal: freeze section-level ingestion requirements so supported features are deterministic and schema-drift behavior is explicit.

### 8.1 Hard-required sections (fail ingestion run if missing)

- `Trades`
- `OpenPositions`
- `CashTransactions`
- `CorporateActions`
- `ConversionRates`
- `SecuritiesInfo`
- `AccountInformation`

### 8.2 Reconciliation-required sections (fail when reconciliation mode is enabled)

- `MTMPerformanceSummaryInBase`
- `FIFOPerformanceSummaryInBase`

### 8.3 Future-proof ingest-now sections (non-blocking if absent)

- `InterestAccruals`
- `ChangeInDividendAccruals`
- `OpenDividendAccruals`
- `ChangeInNAV`
- `StmtFunds`
- `UnbundledCommissionDetails`

### 8.4 Other optional sections

`CashReport` supplies broker cash balances and portfolio totals without being a hard-required
section. Other sections are retained in immutable raw artifacts and extracted raw rows;
canonical mapping applies only to explicitly supported section types.

Validation behavior:
- Missing hard-required sections must fail ingestion with deterministic diagnostic code `MISSING_REQUIRED_SECTION` and explicit section names.
- Missing reconciliation-required sections must fail reconciliation publish paths with the same diagnostic convention.

---

## 9) API List Pagination, Sorting, and Filter Contract

Goal: freeze deterministic list endpoint behavior while keeping page-size defaults configurable.

Global list query contract:
- Query params: `limit`, `offset`, `sort_by`, `sort_dir`.
- Configurable defaults: `API_DEFAULT_LIMIT=50`, `API_MAX_LIMIT=200`.
- Sort direction defaults are endpoint-specific code constants; `API_DEFAULT_SORT_DIR` is not a supported setting.
- Validation:
	- `limit < 1` -> `400 INVALID_PAGINATION`
	- `offset < 0` -> `400 INVALID_PAGINATION`
	- unsupported `sort_by` -> `400 INVALID_SORT_FIELD`
	- unsupported `sort_dir` -> `400 INVALID_SORT_DIRECTION`
	- `limit > API_MAX_LIMIT` -> clamp to `API_MAX_LIMIT` and expose `applied_limit` in response metadata.

Endpoint-specific defaults and allowed fields:

### 9.1 `GET /instruments`
- Default sort: `symbol asc, instrument_id asc`
- Allowed `sort_by`: `symbol`, `conid`, `updated_at_utc`
- Allowed filters: `label_id`, `search`, `active_only`

### 9.2 `GET /notes`
- Default sort: `created_at_utc desc, note_id desc`
- Allowed `sort_by`: `created_at_utc`, `updated_at_utc`, `instrument_id`
- Allowed filters: `instrument_id`, `label_id`, `created_from`, `created_to`

### 9.3 `GET /ingestion/runs`
- Default sort: `started_at_utc desc, ingestion_run_id desc`
- Allowed `sort_by`: `started_at_utc`, `ended_at_utc`, `status`, `duration_ms`
- Allowed filters: `status`, `from_utc`, `to_utc`, `run_type`

### 9.4 Ingestion operations endpoints
- `POST /ingestion/run`
- `POST /ingestion/reprocess`
- `GET /ingestion/runs/{ingestion_run_id}`
- `GET /ingestion/runs/{ingestion_run_id}/missing-sections`

`POST /ingestion/reprocess` explicit-scope query contract:
- `period_key` and `flex_query_id` are both required when explicit scope is provided.
- `period_key` format must be `YYYY-MM-DD`.

Ingestion diagnostics timeline contract:
- Adapter polling retries may emit `download` stage entries with `status=retrying`.
- Retry details include `poll_attempt`, `error_code`, `error_message`, and `retry_after_seconds`.
- Timeout failures are surfaced in run diagnostics with `error_type=TimeoutError`.

Paginated resource-list response envelope:
- `items`: array
- `page`: `{limit, offset, returned, total, has_more, applied_limit}`
- `sort`: `{sort_by, sort_dir}`
- `filters`: requested filter values serialized by the endpoint; these are not guaranteed to reflect database normalization. For example, instrument `search` is echoed as supplied, while the repository strips whitespace and treats a blank result as no search filter.

This shared envelope applies to paginated resource lists; report endpoints have their
own schemas. For example, reconciliation JSON exposes `schema_version`, `tolerance_policy`,
`items`, and `filters`. Consult the running OpenAPI documentation for each endpoint.

Contract boundary:
- Runtime-configurable: `API_DEFAULT_LIMIT`, `API_MAX_LIMIT`.
- Code-level constants: per-endpoint allowed sort/filter fields, default sort keys, and default sort directions.

---

## 10) Backup, PITR, and Restore Runbook Policy

Goal: ensure production recovery behavior can satisfy frozen reliability targets (`RTO <= 4h`) with measurable restore confidence.

Backup scope:
- PostgreSQL physical base backup.
- PostgreSQL WAL archive for point-in-time recovery.
- Application restore prerequisites: runtime config and migration metadata.

Cadence and retention:
- Full base backup every `24h`.
- WAL archive shipping every `5m` (archive lag target `<= 5m`).
- PITR window: `14 days`.
- Backup retention:
	- Daily backups: `14 days`
	- Weekly backups: `8 weeks`
	- Monthly backups: `12 months`

Recovery objectives:
- RPO target: `<= 15 minutes`.
- RTO target: `<= 4 hours`.
- Preferred restore path: latest successful base backup + WAL replay to selected recovery timestamp.

Verification and drills:
- After each backup: checksum/integrity verification and backup catalog entry.
- Weekly: non-production restore smoke test from latest successful backup.
- Monthly: full restore drill with measured elapsed recovery time and post-restore validation checklist.
- Failed backup or drill must open an incident with owner, remediation action, and due date.

Post-restore validation minimum:
- Application health endpoint responds successfully.
- Database migration state matches expected schema.
- Latest ingestion runs are queryable.
- Reporting endpoints return successful responses for a known date range.

Operational ownership:
- Runbook owner role is required and must be documented.
- Runbook must include trigger conditions, command sequence, escalation path, and completion sign-off.

---

## Original decision sign-off (2026-02-14)

| Section | Status (`open`/`approved`) | Decision Owner | Decision Date | Notes |
|---|---|---|---|---|
| Natural keys | approved | Product + Engineering | 2026-02-14 | Reference-informed initial baseline frozen |
| Fallback hierarchies | approved | Product + Engineering | 2026-02-14 | Deterministic ordering and tie-breaks frozen |
| Corporate action allowlist | approved | Product + Engineering | 2026-02-14 | Deterministic auto-only policy frozen |
| Tolerance matrix | approved | Product + Engineering | 2026-02-14 | Baseline thresholds frozen |
| SLO targets | approved | Product + Engineering | 2026-02-14 | Operational baseline frozen |
| CSV contracts | approved | Product + Engineering | 2026-02-14 | v1 column contracts frozen |
| Retention windows | approved | Product + Engineering | 2026-02-14 | Hot/archival windows frozen |
| Required Flex section matrix | approved | Product + Engineering | 2026-02-14 | Hard-required, reconciliation-required, and non-blocking future-proof section policy frozen |
| API list contract | approved | Product + Engineering | 2026-02-14 | Configurable pagination defaults and deterministic sort/filter/envelope rules frozen |
| Backup/restore policy | approved | Product + Engineering | 2026-02-14 | Base backup, WAL/PITR, retention, drill cadence, and validation/runbook requirements frozen |
| Single-account API contract (`account_id`) | approved | Product + Engineering | 2026-02-14 | `account_id` internal-only in initial payloads; fixed configured account context in backend |
