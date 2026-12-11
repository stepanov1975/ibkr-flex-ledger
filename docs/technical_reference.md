# Technical reference

Developer architecture, implementation rules, accounting contracts, API details, and
validation guidance for the current application. Task numbers identify the original
implementation milestones. Commands and code paths below are relative to the repository
root unless explicitly absolute.

For features and deployment, see the [README](../README.md). For contributor guidance,
see [AGENTS.md](../AGENTS.md). The [documentation index](README.md) separates current
guidance, historical evidence, and future design ideas.

## Implementation policy (important)

The codebase must be structured in a strongly modular way from the start because additional functionality will be added later.

### Reference code boundary (mandatory)

Code under `references/` is reference material only. It is not part of this application runtime.

- Do not import Python/TypeScript modules from `references/` into project code.
- Do not call CLI entry points from `references/` as part of app jobs or services.
- Reuse ideas and patterns only; implement project-native code in the main application modules.

- [long-term architecture](design/long_term_architecture.md) is the reference for end-state architecture and future modules.
- [references/REFERENCE_NOTES.md](../references/REFERENCE_NOTES.md) is the reference index of external projects and reusable patterns.
- The long-term design is a source of future ideas, not an implementation mandate. Scope each change to the requested behavior.
- Implementation should keep stable boundaries so future capabilities can be added with minimal changes to already working modules.
- New domains (options, strategies, advanced performance, expanded corporate actions) should be added as new modules that integrate through existing interfaces.
- All database operations must be centralized in the database layer only. No direct database queries are allowed outside `db` modules.
- Before implementing any feature or significant bug fix, scan [references/REFERENCE_NOTES.md](../references/REFERENCE_NOTES.md) first to reuse proven patterns and avoid reinventing existing solutions.

## Architecture summary

- Runtime: Ubuntu LXC deployment
- Services: app + PostgreSQL (Docker Compose)
- Scheduler: systemd timers for ingestion and operational maintenance CLIs
- Layering:
	- Adapter layer: Flex fetch and immutable raw persistence
	- Mapping layer: raw records to canonical events
	- Ledger layer: lots, positions, P&L
	- Analytics layer: label/instrument aggregations
	- API/UI layer: CRUD and reporting
	- Job layer: ingestion, reprocess, and snapshot workflows

Core rule: raw inputs are immutable; derived datasets are reproducible from raw records.

Modularity rule: architecture must be prepared for future domains without forcing rewrites of already working modules.

Data-access rule: API routes, services, adapters, CLI, and jobs must use database-layer interfaces/repositories rather than issuing direct SQL/ORM queries.

## Data model highlights

Core entities:

- instrument, label, instrument_label, note
- ingestion_run, raw_record
- event_trade_fill, event_cashflow, event_fx, event_corp_action
- position_lot, pnl_snapshot_daily

Traceability is first-class: report values are designed to link back to canonical events and original raw records.

## Original implementation milestones

1. Foundation and project skeleton
2. Ingestion and raw persistence
3. Canonical event mapping
4. Positions and P&L engine
5. Labels, notes, and reporting
6. Reconciliation and audit UX

These milestones explain historical task identifiers; they are not the current backlog.
For preserved acceptance criteria and design rationale, see:

- [original implementation plan](archive/MVP.md)
- [contracts](contracts.md) (maintained accounting, API, and reliability values)
- [original task checklist](archive/implementation_task_list.md) (outcome-ordered implementation execution checklist)
- [initial design](archive/initial_plan.md)
- [long-term architecture](design/long_term_architecture.md) (historical end-state design; not a delivery commitment)
- [references/REFERENCE_NOTES.md](../references/REFERENCE_NOTES.md) (external reference projects and reuse guidance)

## Quickstart

1. Create a virtual environment in the project root:

	```bash
	python3 -m venv .venv
	```

2. Activate the environment:

	```bash
	source .venv/bin/activate
	```

3. Install dependencies:

	```bash
	pip install -r requirements.txt
	pip install -r requirements-dev.txt
	```

## Runtime foundation (Task 1)

The runtime foundation includes:

- FastAPI application skeleton with modular layer boundaries under `app/`
- Centralized database connectivity in `app/db/` only
- Startup settings via `.env` plus environment variable overrides
- Health endpoint at `GET /health` with database connectivity verification

Generated API documentation is available at `/docs` on the running application.

### Container publishing

The `Publish container image` workflow checks migrations and `/health` against
a temporary PostgreSQL database before publishing. Its manual run accepts an
existing stable release tag to retry publishing. The workflow summary records
the image digest. New GHCR packages default to private; the owner can make the
package public in GitHub package settings. Private pulls require `docker login
ghcr.io` with a token that has `read:packages` permission.

### UI date and time display

The dashboard displays date-only values as `dd/mm/yy` and timestamps as
`dd/mm/yy hh:mm`, using zero-padded values and 24-hour time. Timestamp display
uses the `Asia/Jerusalem` timezone; date-only business values retain their
reported calendar date. The portfolio table hides zero-position instruments by
default; its toggle can reveal them, and unavailable display values use `N/A`.
Inline symbol search is case-insensitive. Stocks and Options checkboxes are both
enabled by default and filter rows using the report's `asset_category` (`STK`/`OPT`),
without changing portfolio totals. The instrument table scroll area allows up to 760 px.
API payloads and persisted timestamps remain ISO/UTC.

Each portfolio symbol links to `/ui/stocks/{instrument_id}`. This page shows the
stock and its related options, total realized and unrealized P&L, open and closed
FIFO lots (including partial closes), and all imported trades, cashflows, and
corporate actions. The backing report is `GET /reports/stock-history/{instrument_id}`.
Totals use the latest cumulative snapshot per instrument and include cashflows;
lot P&L includes trading costs. Amounts are grouped by snapshot currency, while
activity prices and cash amounts retain their transaction currency. Missing or
unreconciled lot valuations display `N/A`. Option grouping uses IBKR underlying
identifiers where available, with standard option-symbol matching as a fallback.
Symbol-only matches are excluded when multiple stocks share that symbol. Metadata
backing committed option activity remains available even if its snapshot build fails.
If imported activity is newer than its P&L snapshot, the page labels the report
provisional and warns that the displayed P&L does not yet include all activity.
Migration `20260909_11` records canonical mutation and P&L calculation times so
corrections and replays also invalidate outdated values. Existing snapshots have
unknown freshness and remain provisional on this page until rebuilt by reprocessing.
Migration `20260910_12` extends freshness checks to FX rates and broker valuations,
including removed positions and repeated valuation attempts after a failed import.
Successful imports also rebuild positions omitted from the broker statement.
Migration `20260910_13` records the fallback FX conversions each snapshot actually
consumed and ignores provenance-only cashflow updates. Existing snapshots need
reprocessing to establish their FX dependencies; direct overrides and superseded
rates do not cause stale warnings.

The application includes corporate-action manual cases, instrument labels and notes,
PnL/provenance/reconciliation reports, stable CSV v1 exports, and operational
SLO visibility. Backup, retention, and restore procedures are documented in
[docs/operations.md](../docs/operations.md).

### Database runtime mode (Docker-only recommended)

Project runtime is standardized on Docker PostgreSQL.

- Recommended: do not run a host PostgreSQL server for this project.
- Keep database service in Docker Compose only to avoid hostname/port drift.

`DATABASE_URL` must match where the app process runs:

- App running inside Docker network: `postgresql+psycopg://stock_user:stock_password@postgres:5432/stock_app`
- App running from host shell: `postgresql+psycopg://stock_user:stock_password@127.0.0.1:5433/stock_app`

### Configuration loading

Runtime settings are defined in `app/config/settings.py` and loaded in this order:

1. Environment variables
2. `.env` file values

Credential storage guidance:

- Keep real credentials in local `.env` only (gitignored).
- Use `.env.example` as the committed template for required variables.
- `docker-compose.yml` reads credentials from environment-variable interpolation and should not contain hardcoded secrets.

Required settings for startup validation:

- `IBKR_FLEX_TOKEN`
- `IBKR_FLEX_QUERY_ID`

`ACCOUNT_ID` has a development fallback of `DEFAULT_ACCOUNT`, but deployments should
set it explicitly so ingestion and repair commands target the intended account.

Optional Flex retry strategy tuning settings:

- `IBKR_FLEX_INITIAL_WAIT_SECONDS` (default `5.0`)
- `IBKR_FLEX_RETRY_ATTEMPTS` (default `10`)
- `IBKR_FLEX_BACKOFF_BASE_SECONDS` (default `10.0`)
- `IBKR_FLEX_BACKOFF_MAX_SECONDS` (default `45.0`)
- `IBKR_FLEX_JITTER_MIN_MULTIPLIER` (default `0.5`)
- `IBKR_FLEX_JITTER_MAX_MULTIPLIER` (default `1.5`)

Both report requests and statement polling use bounded retries with exponential
backoff, jitter, and IBKR code-specific retry floors for `1009`, `1018`, and `1019`.
Each phase uses the configured attempt limit independently; fatal errors fail immediately.
Each HTTP operation has at most three transport attempts for transient connection/read
failures and HTTP 429/502/503/504. Retry-After seconds or dates are honored within the
configured maximum wait; excessive delays fail explicitly. Poll retries reuse the same
statement reference. Credentials are redacted from adapter errors.

If required settings are missing or invalid, startup fails with actionable validation output.

## Schema and migrations baseline (Task 2)

Task 2 established the initial schema and migration workflow. The
[baseline schema contract](archive/task2_schema_contract.md) preserves its column-level
definitions; [migration guidance](migrations.md) covers the current revision chain.

Included baseline tables:

- `instrument`, `label`, `instrument_label`, `note`
- `ingestion_run`, `raw_record`
- `event_trade_fill`, `event_cashflow`, `event_fx`, `event_corp_action`
- `position_lot`, `pnl_snapshot_daily`

Key implementation decisions:

- Full column-level initial schema is implemented in Task 2 (no partial placeholder schema).
- UUID primary keys are database-generated with PostgreSQL `gen_random_uuid()`.
- Canonical event natural-key constraints follow [contracts](contracts.md) names and contracts.

Migration files and configuration:

- `alembic.ini`
- `alembic/env.py`
- `alembic/versions/20260214_01_task2_mvp_schema_baseline.py`

Run migrations:

```bash
alembic upgrade head
```

Migration usage details:

- [docs/migrations.md](../docs/migrations.md)
- The incremental-ingestion indexes use ordinary transactional `CREATE INDEX`.
  Apply these migrations in a maintenance window when the tables are materially
  larger than the current dataset because writes can be blocked while each index
  is built.

## Ingestion orchestration baseline (Task 3)

Task 3 introduces ingestion orchestration with deterministic run lifecycle and preflight validation.

Included behavior:

- Single active ingestion run lock with rejection response `409` and message `run already active`
- Deterministic ingestion stages (`request` -> `poll` -> `download` -> `persist`)
- Typed Flex adapter failure classification with deterministic ingestion error codes for token/request/statement failures
- Required Flex section preflight with deterministic diagnostic code `MISSING_REQUIRED_SECTION`
- Structured stage timeline persisted in `ingestion_run.diagnostics` as a JSON array
- Trigger surfaces for both API and CLI

Operational note for live IBKR runs:

- If ingestion fails with `MISSING_REQUIRED_SECTION`, update the IBKR Flex query configuration to include the missing sections, then re-run ingestion.
- During assisted troubleshooting, the operator should be asked to add missing sections in IBKR query settings before retrying.

### Import validation and interrupted-run recovery

Live reports must contain one FlexStatement for one broker account and an
AccountInformation section with USD base currency. Include accountId in the header
or AccountInformation. All row account IDs must agree, and subsequent imports must
match successful broker-account history. The configured internal account label may differ.
Dated statements also require any explicit OpenPositions row date to match the
statement date. A position row with no date may use the statement date.

Downloaded bytes are retained even when XML, required-section, or account validation
fails. Canonical events, lots, snapshots, artifact completion and successful run status
publish in one transaction. A failed publication leaves the previous ledger intact.

Ingestion and replay check execution identity and financial fields before publication. A changed
execution/transaction identity, instrument, side, quantity, timestamp, currency, price,
commission, fees, option multiplier or net cash fails with `TRADE_CONSISTENCY_CONFLICT`; retained raw IDs
and conflicting fields identify the evidence. Optional IDs learned from successful raw
reports remain part of later consistency checks without rewriting the canonical origin.
No automatic merging or correction occurs.
Report-derived close prices, FIFO/tax figures, descriptions and base FX values may refresh.
Explicit placeholder execution IDs (`-`, `--`, `N/A`) are rejected; genuinely blank
execution IDs on BookTrade rows use the transaction or trade ID even when the
detail level is omitted. Explicit non-execution rows are excluded. Option multipliers
must agree across fills and the position for that contract. When a priced option
reports commission, fees and taxes in the trade currency, the signed premium plus
commission less fees and taxes must agree with net cash within 0.01. An omitted
charge skips only the net cash check.

Ingestion and replay hold the account's PostgreSQL session lock through the entire run,
sharing that session with publication. Once an interrupted worker loses ownership, the
next trigger records its unfinished run as `INGESTION_RUN_INTERRUPTED` and proceeds.
A live lock owner is never displaced based on elapsed time. Manual split corrections
use the same lock. A committed success remains successful if its acknowledgement is lost.

All imports publish atomically, so failed runs do not disable duplicate-report skipping.
The application requires the current repository guard and transaction interfaces.
Restart ingestion/replay workers together when deploying this behavior. Migrations
`20260911_16` and `20260911_17` add a separate source for refreshed trade metadata and
store broker account identity without repeatedly loading historical report bytes.
Existing trade origins and raw payloads remain unchanged.

API endpoints:

- `POST /ingestion/run`
- `POST /ingestion/reprocess`
- `GET /ingestion/runs`
- `GET /ingestion/runs/{ingestion_run_id}`
- `GET /ingestion/runs/{ingestion_run_id}/missing-sections`

CLI trigger command:

```bash
/stock_app/.venv/bin/python -m app.main ingestion-run
```

## Immutable raw persistence baseline (Task 4)

Task 4 replaces the Task 3 persist placeholder with immutable raw artifact and raw row persistence.

Included behavior:

- Dedicated immutable `raw_artifact` persistence with dedupe key `account_id + period_key + flex_query_id + payload_sha256`
- Raw section-row extraction persisted into `raw_record` for all detected sections (including sections without canonical mappings)
- Raw row provenance linked through `raw_record.raw_artifact_id -> raw_artifact.raw_artifact_id`
- Persist-stage diagnostics now include `payload_sha256`, `raw_artifact_id`, artifact dedupe flag, and inserted/deduplicated raw row counts
- A duplicate artifact takes the semantic no-op fast path only when
  `completed_ingestion_run_id` references an ingestion run persisted as
  `success`; otherwise ingestion recovers and processes that artifact's rows

Migration files and configuration additions:

- `alembic/versions/20260214_02_task4_raw_artifact_persistence.py`
- `alembic/versions/20260821_05_raw_artifact_completion.py`

Task 4 implementation modules:

- `app/db/raw_persistence.py`
- `app/jobs/raw_extraction.py`
- `app/jobs/ingestion_orchestrator.py`

## Canonical mapping and reprocess baseline (Task 5)

Task 5 implements deterministic canonical mapping from immutable raw rows and adds replay/reprocess trigger surfaces.

Included behavior:

- Canonical mapping service for `Trades`, `CashTransactions`, `ConversionRates`, and `CorporateActions` with fail-fast contract validation
- Conid-first instrument upsert before event upserts so canonical event rows resolve deterministic `instrument_id`
- Canonical UPSERT persistence for `event_trade_fill`, `event_cashflow`, `event_fx`, and `event_corp_action` using frozen natural keys and collision policies
- Normal distinct ingestion runs `canonical_mapping` after raw persistence using
  changed current-run rows; incomplete duplicate recovery reads the immutable
  artifact's complete row set
- Successfully completed duplicate artifacts are canonical no-ops; incomplete
  duplicate attempts replay semantic work before they can establish completion
- Deterministic reprocess workflow replays canonical mapping from `raw_record` only, without adapter request/poll/download
- Reprocess trigger surfaces exposed through both API and CLI

API endpoint additions:

- `POST /ingestion/reprocess`

Reprocess explicit scope query parameters:

- `period_key` (required when explicit scope is provided; format `YYYY-MM-DD`)
- `flex_query_id` (required when explicit scope is provided)

Example:

```bash
curl -X POST "http://127.0.0.1:8000/ingestion/reprocess?period_key=2026-02-14&flex_query_id=query"
```

The HTTP endpoint is replay-only. Supplying an explicit scope does not authorize
deletion of unsupported snapshot dates.

Ingestion run list/detail payload additions:

- `canonical_input_row_count`: Number of raw rows considered by canonical mapping for this run.
- `canonical_duration_ms`: Canonical stage duration in milliseconds.
- `canonical_skip_reason`: Optional reason when canonical mapping is skipped (for example `no_new_raw_rows_for_run`).

Ingestion diagnostics timeline additions:

- Poll retry events can include `download` stage entries with `status=retrying` and retry metadata (`poll_attempt`, `error_code`, `error_message`, `retry_after_seconds`).
- Timeout failures are surfaced through run failure diagnostics with `error_type=TimeoutError` and the propagated error message.

### Incremental ingestion diagnostics

Normal ingestion keeps every distinct Flex artifact and its raw rows. An exact
duplicate artifact skips raw-row insertion, canonical mapping, and snapshot
rebuilding only when that artifact has a successfully completed prior processing
run. For a distinct artifact, unchanged canonical rows can skip mapping when
the last successful application contains the same source reference, Flex query,
payload, and inherited business date. Other canonical rows are mapped again so a
correction or a change of Flex query cannot reuse an outdated comparison.
OpenPositions compare against the latest published whole section for the same
statement date. A successful retry of an older artifact keeps newer published
position evidence for that date. Snapshot updates for an existing report date
remain limited to affected instruments and FX source currencies; the first
snapshot for a report date automatically widens to a full rebuild and records
`missing_report_date_baseline`. Explicit reprocess commands remain full replays.
When an instrument already has a later published snapshot, historical imports
and replays reuse its current identity and preserve its current symbol and aliases.

Broker identifiers shared by distinct lot or dividend-accrual rows receive
deterministic suffixes so every row survives raw persistence. Migration
`20261211_21` appends missing occurrences from checksum-verified XML. Original
artifacts and previously extracted rows remain immutable.

A backdated correction rebuilds affected snapshots in the publication transaction,
using the original valuation run for each date. A late first trade also contributes
to subsequent published dates. Unresolved corporate actions retain their review state.

Run-detail diagnostics include request transport, polling, cumulative poll wait,
preflight, XML extraction, artifact persistence, raw persistence, canonical raw
read, canonical mapping/persistence, snapshot, and total run durations in integer
milliseconds. Exact-duplicate skips and full-fallback stages include their
reason. An empty affected scope is reported as `snapshot_scope_mode="skipped"`;
it does not carry a separate skip reason.

Ingestion interprets changed raw rows into a `SnapshotRebuildScope` request and
records the snapshot module's resulting scope mode and reason. The snapshot module
owns full-rebuild fallback, removed-holding detection, missing-baseline widening,
and security-movement scope expansion. Removed-holding evidence is read through
the snapshot database adapter in the workflow's transaction. Existing explicit
replay and corporate-action rebuild requests retain their full or historical
scope, and the workflows retain lock and transaction ownership.

CLI trigger command additions:

```bash
/stock_app/.venv/bin/python -m app.main reprocess-run
```

The command above is also replay-only. The operator-only cleanup path requires both
`--period-key` and `--flex-query-id`, a verified backup, and the candidate checks in
[docs/operations.md](../docs/operations.md):

```bash
/stock_app/.venv/bin/python -m app.main reprocess-run \
  --period-key 2026-02-14 \
  --flex-query-id query
```

Task 5 implementation modules:

- `app/mapping/service.py`
- `app/db/canonical_persistence.py`
- `app/jobs/canonical_pipeline.py`
- `app/jobs/reprocess_orchestrator.py`

## Valuation and FX fallback engine (Task 6)

Snapshot accounting uses broker authority when a completed `OpenPositions` artifact
is available and deterministic fallbacks outside that authority:

- With matching FIFO and broker quantities, economic unrealized P&L is broker position
  quantity x `OpenPositions.markPrice` x contract multiplier x FX, less FIFO cost basis.
  Missing mark, positive multiplier, or FX makes the row provisional; broker-reported
  unrealized P&L is not substituted for an exact match.
- Same-day `Trades.closePrice` and last known trade price are fallback marks only when
  completed broker-position authority is not being applied.
- Execution FX: `Trades.fxRateToBase` -> derived net-cash ratio -> exact/nearest-previous `ConversionRates`
- IBKR trade commissions retain their signs: negative charges become positive FIFO costs,
  while positive rebates reduce cost basis or increase realized P&L. Reconciliation uses
  the same signed commission costs. Trade fees retain magnitude-based cost normalization.
- Base-currency events use `1.0`; missing non-base FX marks the snapshot provisional rather than labeling native amounts as USD
- Flex statement `reportDate` drives the snapshot business date, including delayed imports

Completed `OpenPositions` data is authoritative for daily snapshot quantity. Event-derived
FIFO lots remain independently auditable and can temporarily disagree with the broker;
quantity mismatches, broker-only positions, and missing valuation or FX inputs mark the
affected snapshot row provisional. Execution-level assignment and exercise (BookTrade)
rows without `ibExecID` use stable namespaced identities such as `FLEX_TXN:<transactionID>`
or `FLEX_TRADE:<tradeID>`.

Every reprocess reads immutable artifacts, replays their actual report dates
chronologically, and rebuilds canonical events and snapshots without requesting a new
IBKR Flex statement. Replayed events use their latest successful application across
the account's periods and queries, while broker valuation retains the selected artifact.
This rebuilds corrected history without rolling canonical values back to an older
report. Failed imports cannot supersede successful source versions. Replay validates
original and current execution values before restoring source provenance; conflicting
values fail the replay. Derived base cash and FX rates can refresh.
Missing trades retain immutable fields from the earliest recorded successful application
and retain validated report-derived values from the latest one.
Valid split approvals remain in place during replay; equivalent corporate-action
copies retain their existing source links without making later snapshots stale.
The ordinary HTTP endpoint, including explicit HTTP scopes, never
deletes snapshots. Only the CLI command with both scope flags may remove unsupported
derived snapshot dates in that exact account/period/query scope. Back up and verify
PostgreSQL before using that cleanup-capable command; see [docs/operations.md](../docs/operations.md).

## FIFO ledger and daily snapshots (Task 7)

Task 7 adds the project-native FIFO ledger computation flow and persists daily snapshot outputs.

Included behavior:

- Deterministic FIFO lot matching for canonical trades with stable tie-break ordering
  (`trade_timestamp_utc` then source row id), including validated contract multipliers
  for option and other multiplier-bearing executions
- Base-currency realized and unrealized PnL computation with cashflow, fee, and withholding impacts
- Automatic snapshot stage execution after successful ingestion runs (`snapshot` timeline stage persisted in run diagnostics)
- Day-level snapshot persistence into `pnl_snapshot_daily` and reconciled open-lot persistence into `position_lot`
- Stale open lots are closed when deterministic replay no longer produces them
- UTC timestamps are retained while Flex statement dates drive daily snapshot boundaries

Flex timestamps configured as `yyyy-MM-dd;HH:mm:ss Timezone`, including explicit
`EST` and `EDT`, are converted to UTC using the supplied offset. Offset-free execution
times use `America/New_York` and follow daylight saving. Cash timestamps without
an offset retain the UTC assumption. Explicit Flex business dates always take precedence.

API endpoint additions:

- `GET /snapshots/daily`

Snapshot list query parameters:

- Pagination: `limit`, `offset`
- Sort: `sort_by` in (`report_date_local`, `instrument_id`, `total_pnl`, `created_at_utc`), `sort_dir` in (`asc`, `desc`)
- Date filters: `report_date_from`, `report_date_to` (inclusive, `YYYY-MM-DD`)

Task 7 implementation modules:

- `app/ledger/fifo_engine.py`
- `app/ledger/snapshot_dates.py`
- `app/ledger/snapshot_service.py`
- `app/db/ledger_snapshot.py`
- `app/api/routers/snapshot.py`
- `app/jobs/ingestion_orchestrator.py`
- `tests/test_ledger_fifo_snapshot.py`
- `tests/test_api_snapshot.py`

## Corporate-action review workflow (Task 8)

Corporate actions are classified using the frozen automatic/manual policy. Deterministic
actions such as complete split records can update the ledger automatically; ambiguous or
unsupported actions create manual cases and mark only affected instruments provisional.

Operator endpoints:

- `GET /corporate-actions/cases` lists cases and accepts a status filter.
- `PATCH /corporate-actions/cases/{case_id}` records status, owner, and resolution notes.
- `POST /corporate-actions/cases/{case_id}/split/preview` accepts `new_shares`, `old_shares`,
  and a broker-evidence `note`. It returns before/after snapshots, open FIFO lots, and a preview token.
- `POST /corporate-actions/cases/{case_id}/split/apply` accepts the same fields plus
  `preview_token`. It recalculates and commits only if the preview still matches.
- `POST /corporate-actions/cases/{case_id}/resolution/preview` accepts a `treatment`
  (`security_transfer` or `distribution`) and broker-evidence `note`. Distributions
  also require an explicit nonnegative `cost_basis` in the credited security's currency.
- `POST /corporate-actions/cases/{case_id}/resolution/apply` accepts those fields plus
  the returned `preview_token`, and atomically applies an unchanged preview.

The operations queue shows the broker description, report date, reason for review, and
required check. **Enter split ratio** opens **Preview changes**, **Apply correction**,
and **Cancel** controls for uniquely identified splits and stock dividends. Preview
saves nothing. Apply atomically stores the verified factor and rebuilds affected FIFO
lots and snapshots, including realized P&L after subsequent sales. Earlier snapshots
retain their amounts while their manual-review flags are refreshed. A failed rebuild
rolls back the whole correction; ingestion and corrections cannot run concurrently.
Preview tokens bind exact accounting inputs, including closed execution history,
so a failed ingestion cannot silently change an accepted preview.

Corrections retain the immutable broker source, approved action date, and security
identity. Identical replay preserves the factor; changed source data or context invalidates it and returns unresolved accounting to
the queue. Restoring the approved source rebuilds invalidated historical snapshots
before reactivating the correction. Explicit broker descriptions such as `SPLIT 3 FOR 2 (...)` are handled
automatically during ingestion, along with supported structured ratios. Fractional
adjusted share quantities use the database's eight-decimal share precision. Lots
eliminated by split rounding retain their realized gains and close on the action's
business date. Fully traded lots retain their execution closing time and corrected
quantity, basis, and realized P&L including closing fees. Opening and remaining
basis are stored separately so tiny-lot transfers into partially sold lots do not
inflate historical basis; migration `20260908_10` backfills existing remaining basis. Reconciliation removes
derived lots that no longer represent an opening fill in the corrected FIFO history.
Revisions to automatic splits also invalidate and rebuild historical calculations.
Instrument reassignment rebuilds both the previous and current instruments.
Older-period replay preserves newer lot projections; restoring a saved correction
rebuilds both affected history and its latest eligible lot projection. Future
manual actions do not block earlier snapshot or lot rebuilds. The legacy status
endpoint rejects status changes on handled actions while allowing metadata edits.
Migration `20260908_09` backfills approval dates and moves incompatible
legacy automatic splits into manual review.

The review queue counts only available decisions. Paired identifier changes show both
broker legs and offer **Preview transfer**. Equal outgoing/incoming quantities must match
the full long holding; the transfer carries surviving FIFO basis and acquisition dates,
leaves earlier realized gains with the source, and supports later sales under the new
security. Stock history includes the original purchases referenced by transferred lots.
Same-day chains follow their holding dependencies; cyclic or competing
transfers require accounting support. A single credited distribution offers **Enter distribution basis**, followed
by preview and apply. Blank basis is never zero. This treatment records an independent
received security; allocating basis out of the parent still requires accounting support.
The preview shows one event with its IBKR action ID, event date, security, quantity,
proposed basis treatment and broker note. All affected snapshots and lots are still
recalculated on apply.
No synthetic trades are created. Migration `20260911_18` stores source-bound resolutions
and permits corporate-action opening lots.

Both treatments retain all broker legs from the action's current report artifact.
Identical replay preserves the resolution; changed legs invalidate it and rebuild the
affected accounting. Instrument metadata updates and manual split corrections also
recheck saved treatments. Unsupported actions, including incomplete transfers, parent basis
allocations and cash matching, appear separately under **Unsupported accounting** and
remain provisional. **Show handled actions** exposes resolved history. The legacy PATCH
endpoint only records acknowledgement; it cannot correct accounting or clear independent
calculation uncertainty.
The API and persistence workflow are implemented in
`app/api/routers/corporate_actions.py`, `app/domain/corporate_actions.py`, and
`app/db/corporate_action_correction.py` / `app/db/corporate_action_resolution.py`.

Corporate-action accounting revisions live in `app/db/corporate_action_accounting.py`.
Its named split, movement, and canonical revision contexts use an explicit caller-owned
SQLAlchemy connection. Workflows retain treatment validation, evidence writes, preview
formatting/fingerprints, account locks, and commit/rollback decisions. Context entry
captures affected holdings and historical valuation contexts; successful exit repairs
accounting. Body failures skip repair, and repair failures propagate to the enclosing
transaction. The revision module never opens or completes a transaction.

Canonical revisions preserve saved split approvals and invalidate old/new instrument
history before replacing source events. After the writes, they recheck saved movements,
synchronize manual cases, rebuild dirty history, and refresh provisional flags, in that
order. Instrument-only revisions also recheck saved treatments. Movement revisions
preserve each date/run/currency valuation context and reconcile lots only in the final
context. Split revisions first recheck saved movements, rebuild affected split dates
through the latest existing snapshot, and clear only manual-case uncertainty on earlier
dates. Canonical history rebuilds retain the ledger's existing lot horizon guard.

## Labels and notes (Task 9)

Portfolio metadata APIs support label CRUD, many-to-many instrument assignment, and notes
attached to instruments or labels:

- `GET|POST /labels`, `PATCH|DELETE /labels/{label_id}`
- `POST|DELETE /instruments/{instrument_id}/labels/{label_id}`
- `GET|POST /notes`, `PATCH|DELETE /notes/{note_id}`

List endpoints enforce the configured pagination bounds and their documented sort/filter
allowlists. See the generated OpenAPI documentation for request and response schemas.

## Reporting and provenance (Task 10)

The reporting API exposes:

- `GET /reports/pnl/by-instrument`
- `GET /reports/pnl/by-label`
- `GET /reports/pnl/latest`
- `GET /reports/portfolio-summary`
- `GET /reports/transfer-history`
- `GET /reports/provenance`

PnL endpoints return JSON by default. Pass `format=csv` for the stable CSV `v1` contract;
responses include the fixed column order and `X-Schema-Version: v1`. Provenance rows link
reported values to canonical events, raw-record identities, section names, and immutable
source payloads. Instrument PnL JSON also exposes average cost per position unit, total cost,
and last-day value for open positions. These values use the snapshot's functional currency;
closed positions return `null` for all three fields. An unavailable basis leaves both
cost fields null. Independent market values remain available when historical FX is missing.
A missing historical conversion makes dependent P&L fields and their aggregate totals
null, including label totals. CSV exports use empty fields for these amounts.
Last-day value also returns `null` when stored valuation provenance is unknown or
required market or valuation FX inputs are missing; available cost fields remain visible.
Historical trade, commission, or cashflow FX gaps and the provisional flag alone do not
hide an otherwise available valuation. Missing FX for a trade-price fallback is recorded
in `valuation_source` as `FX_RATE_MISSING_ALL_SOURCES`.
Instrument PnL excludes `CASH` and `FX` pseudo-instruments; currency cash balances remain
available through the portfolio-summary report.
The latest PnL report returns the most recent security Snapshot date, its instrument
rows, and decimal realized, unrealized, and total PnL for each reporting currency.
The portfolio and operations dashboards use those totals directly.

Existing snapshots and FIFO lots calculated with commission rebates as expenses need
explicit reprocessing after this accounting fix. Snapshots using trade-price fallbacks
with missing valuation FX also need replay to refresh their valuation provenance. Replay
the affected stored-report scopes through
`POST /ingestion/reprocess?period_key=...&flex_query_id=...`; identical report ingestion
alone takes the duplicate fast path and does not rebuild them.

The portfolio-summary report supplies the `/ui` overview with the latest broker cash
balance per currency, all canonical deposits and withdrawals in their original currency,
and net/gross transfer totals per currency. Cash and positions each come from the newest
successful artifact containing that section, so a corrected same-day report replaces the
older section. The portfolio summary reads all inputs in one repeatable-read transaction.
Duplicate cash rows for a currency leave that balance unknown. Net liquidation value
requires a unique `BASE_SUMMARY` cash row.
Estimated net liquidation value is same-date base-currency cash plus position values
converted to USD. It requires a unique summary row per reported security. Legacy rows
without a detail field are eligible as summaries. Missing or ambiguous summaries make
account valuation unavailable and the affected instrument snapshots provisional. Use
[stored-report replay](operations.md#broker-position-repair-by-immutable-replay) to rebuild
snapshots previously calculated from lot detail.
An explicitly mismatched position date makes the selected legacy section unusable
for current holdings comparisons. Migration `20261121_20` marks linked historical
snapshots provisional and clears their valuation provenance. Replay affected report
scopes to rebuild them from the immutable evidence.

USD net transfers use the transaction's IBKR base amount or FX rate. Profit subtracts net
transfers through the valuation date, and profit percentage divides by that same total
when it is positive. The transfer totals and history cover all imported transfers.
Estimated value and profit are unavailable when cash and position dates differ or a
required input is missing.

The shared Transfers navigation links to `/ui/transfers`, which shows deposit and
withdrawal history with Previous/Next navigation, 25 rows per page. `/reports/transfer-history` applies `limit` and `offset` in the database,
honors the configured API pagination bounds, and returns page counts. Transfers
are ordered by report date descending, then event ID descending for stable pages;
amounts retain their original currency and display withdrawals as positive magnitudes.

The portfolio-summary report also summarizes all imported cost and dividend history in USD. Cost categories
include trade and FX commissions, signed commission adjustments, paid or received interest, withholding and transaction
taxes, and other instrument- or account-level fees. Net cost is positive for an expense and
negative for a credit. Each category states whether it is already included in instrument
PnL; the separate outside-instrument-PnL subtotal explains which costs affect the portfolio
profit bridge without being counted in that report. Dividend payments show gross regular
dividends and payments in lieu, withholding tax, and the resulting net payment.
The `/ui/costs` page presents the category summary separately from the portfolio dashboard
and breaks securities commissions down by instrument type and buy/sell side, with execution
and instrument counts plus the covered date range.

## Reconciliation diff mode (Task 11)

### Account insights

`GET /reports/account-insights` and `/ui/account` expose broker NAV components,
normalized daily NAV history, and ChangeInNAV period movements/TWR. Read-only
queries select whole sections from successful artifacts in a repeatable read.
Failed reports cannot supersede published sources. Raw IDs, artifact IDs and
statement dates accompany sections. NAV history takes the latest published equity
section per statement date before normalizing and deduplicating the row dates.
Cash/position comparisons require matching statement
dates; summary positions exclude lot detail. Missing inputs remain unknown.
MTM and realized/change-in-unrealized are alternative modes; TWR is never added
to money.

Published Flex section selection lives in `app/db/published_flex_sections.py`.
Its latest and history relation builders own account isolation, publication
eligibility, whole-section presence and latest-version ordering. Portfolio summary
and account insights compose these relations into their existing calculation
statements on caller-owned connections; the builders perform no database I/O or
transaction management. Latest sections and account-insights history require a
statement date, while transaction-tax history explicitly includes undated sources.
Explicit empty section markers supersede older sources; omitted sections do not.

`GET /reports/reconciliation/diff` compares broker-aligned and economic values using the
frozen tolerance matrix in [contracts](contracts.md). JSON and `format=csv` outputs include
absolute/relative differences, tolerances, pass/fail state, provisional state, and source
identities. The comparison and required-section checks share a repeatable-read transaction.
Requests fail clearly when required Published Flex sections are absent for the requested range.

## Operations, alerts, and recovery (Task 12)

`GET /operations/slo` and `/ui/operations` expose the 30-day scheduled-ingestion SLO state. The
`alerts-evaluate` CLI sends transition-only alert and recovery notifications through
independently optional JSON webhook and SMTP channels, with durable per-destination
deduplication.

Checked-in systemd timers schedule:

- daily verified PostgreSQL backups;
- daily 60-day diagnostics retention;
- weekly isolated restore drills;
- daily ingestion; and
- SLO alert evaluation every 15 minutes.

Installation, environment variables, manual commands, locking, alert semantics, backup
retention, PITR, and incident recovery are documented in [deploy/systemd/README.md](../deploy/systemd/README.md) and
[docs/operations.md](../docs/operations.md).

## Release quality gate (Task 13)

The release gate combines deterministic unit/regression fixtures with PostgreSQL-backed
seeded ingestion, replay, reporting, provenance, and reconciliation scenarios. Run the
general gates:

```bash
IBKR_FLEX_TOKEN=test IBKR_FLEX_QUERY_ID=test .venv/bin/pytest -q
.venv/bin/ruff check app tests
.venv/bin/mypy
```

Then point `DATABASE_URL` at a reachable PostgreSQL database whose user may create and drop
databases, and run the isolated seeded gate explicitly:

```bash
IBKR_FLEX_TOKEN=test IBKR_FLEX_QUERY_ID=test \
  .venv/bin/pytest -q tests/test_end_to_end_seeded.py
```

The seeded tests create uniquely named temporary databases and remove them afterward. Do not
accept a release based only on the general suite when this file was skipped for lack of a
reachable PostgreSQL server.

Historical operational release proof—including backup checksums, replay run IDs, reconciliation and
provisional results, migration state, and measured RPO/RTO—is recorded in
[docs/releases/2026-08-22-release-evidence.md](../docs/releases/2026-08-22-release-evidence.md).

## VS Code virtual environment setup

This workspace is configured to automatically use the project virtual environment.

- Interpreter path: `${workspaceFolder}/.venv/bin/python`
- Python terminal environment activation: enabled

Configuration file:

- `.vscode/settings.json`

If VS Code was already open when this was configured, run **Developer: Reload Window** once.

Account insights calculation checks use signed remaining FIFO lots, remaining
basis and current broker marks; broker-authoritative snapshot quantities are not
treated as independent evidence. Period trading gains require exact fresh
opening/closing snapshots and subtract canonical cash impacts. Cash rollforwards
use native currency net cash; unsupported FX legs remain not comparable. MTM
component checks are explicitly broker arithmetic, not independent ledger checks.

Pending income reads current open dividend accruals as a snapshot and historical
accruals as payment-check evidence, never summing repeated snapshots. Payment
matches require action, security and currency identity; unmatched or fee-bearing
cases remain unverified. Accrual reversals are not cash payments. Interest accrual
rollforwards retain their periods and distinguish base summaries from currencies.

The account lending panel preserves shares-at-IB as owned quantity, displays the
magnitude of lent shares, and checks net shares using signed broker fields. Owned
shares are compared only with unique same-date position summaries. NAV collateral
and its securities offsets retain their own date and are not spendable cash.

Cash settlement shows ending and settled cash per native currency, with unsettled
cash calculated as their difference only when both exist. BASE_SUMMARY is excluded
from the currency rows. Negative balances retain their signs; settled cash is not
labelled buying power or withdrawable funds.

Option lifecycle rows from the selected OptionEAE section link through unique
trade/security/currency identity to existing canonical executions and instrument
history. Quantity and gross-proceeds checks exclude commissions/taxes. Underlying
delivery checks require a unique same-date leg and use the reported multiplier;
ambiguous or missing legs remain unverified. No synthetic trades are inserted.

Concentration shows signed whole-account NAV weights separately from IBKR
OpenPositions.percentOfNAV, which IBKR defines against the asset-class total:
https://www.ibkrguides.com/reportingreference/reportguide/open%20positionsfq.htm .
Broker percentage checks therefore use asset-class totals. Securities allocation
excludes cash/accruals; quotation currency is not economic FX exposure, and option
market value is not delta exposure. Missing FX or duplicate summaries remain unknown.

Commission details preserve broker signs (negative charges, positive rebates).
Component totals include thirdPartyRegulatoryCharge once; its regulatory detail
is displayed separately. Comparisons require unique trade/security/commission-
currency identity. Duplicate details invalidate aggregate amounts. Coverage counts
use CashReport period metadata from the same artifact and never imply that missing
detail means zero commission. These amounts are not added to portfolio costs again.

Physical stock deliveries on assignment or exercise use the option closing row's
signed cost to allocate its net premium. Matching requires one base-currency
stock leg and one option leg for the underlying and date, consistent action,
side, strike and multiplier, and a zero-price option close with zero reported
realized P&L. Unsupported or ambiguous delivery evidence makes the affected
calculations provisional. Existing snapshots and lots require a rebuild.

Reconciliation omits securities position comparisons for FX conversions. Its JSON
`sources` list identifies the position summary or the historical trade and cash
records used by each metric. CSV v1 keeps one representative source per metric.
When a trade-linked commission adjustment exactly explains the broker's revision
to realized P&L, reconciliation uses the original trade P&L plus the adjustment
on its cash posting date.

Import finalization uses the timestamp of the finalizing SQL statement. Migration
`20261117_19` repairs understated durations where the retained final diagnostic
establishes a later completion time.
