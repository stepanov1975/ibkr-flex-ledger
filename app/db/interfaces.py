"""Typed interfaces for database-layer services.

All SQL and ORM access must remain in the db package and its submodules.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ContextManager, Protocol
from uuid import UUID

from app.domain import HealthStatus


class DatabaseHealthPort(Protocol):
    """Port definition for database connectivity verification."""

    def db_connection_label(self) -> str:
        """Return a stable label for the active database connection target.

        Returns:
            str: Database target label for diagnostics.

        Raises:
            RuntimeError: Raised when connection metadata is unavailable.
        """

    def db_check_health(self) -> HealthStatus:
        """Check database connectivity and return deterministic health payload.

        Returns:
            HealthStatus: Database health status payload.

        Raises:
            ConnectionError: Raised when database cannot be reached.
        """


class IngestionRunAlreadyActiveError(RuntimeError):
    """Raised when an ingestion trigger is rejected because one run is already active."""


@dataclass(frozen=True)
class IngestionRunReference:
    """Identity and input reference for one ingestion run.

    Attributes:
        period_key: Period identity key used for idempotency policy.
        flex_query_id: Upstream Flex query identifier.
        report_date_local: Optional local report date.
    """

    period_key: str
    flex_query_id: str
    report_date_local: date | None


@dataclass(frozen=True)
class IngestionRunState:
    """Runtime lifecycle and outcome state for one ingestion run.

    Attributes:
        status: Run status (`started`, `success`, `failed`).
        started_at_utc: Run start timestamp in UTC.
        ended_at_utc: Optional run end timestamp in UTC.
        duration_ms: Optional run duration in milliseconds.
        error_code: Optional deterministic error code.
        error_message: Optional human-readable error message.
        diagnostics: Optional structured diagnostics payload.
    """

    status: str
    started_at_utc: datetime
    ended_at_utc: datetime | None
    duration_ms: int | None
    error_code: str | None
    error_message: str | None
    diagnostics: list[dict[str, Any]] | None


@dataclass(frozen=True)
class IngestionRunRecord:
    """Persistence model for one ingestion run row.

    Attributes:
        ingestion_run_id: Unique run identifier.
        account_id: Internal account context identifier.
        run_type: Run type (`scheduled`, `manual`, `reprocess`).
        reference: Stable source and period reference values.
        state: Runtime lifecycle and outcome state values.
        created_at_utc: Persistence row creation timestamp in UTC.
    """

    ingestion_run_id: UUID
    account_id: str
    run_type: str
    reference: IngestionRunReference
    state: IngestionRunState
    created_at_utc: datetime


@dataclass(frozen=True)
class RawArtifactReference:
    """Immutable identity fields for one raw artifact.

    Attributes:
        account_id: Internal account context identifier.
        period_key: Ingestion period identity key.
        flex_query_id: Upstream Flex query identifier.
        payload_sha256: SHA-256 digest hex of immutable raw payload bytes.
        report_date_local: Optional local report date from payload metadata.
    """

    account_id: str
    period_key: str
    flex_query_id: str
    payload_sha256: str
    report_date_local: date | None


@dataclass(frozen=True)
class RawArtifactPersistRequest:
    """Input payload for one immutable raw artifact persistence operation.

    Attributes:
        ingestion_run_id: Ingestion run identifier.
        reference: Immutable dedupe identity values.
        source_payload: Immutable raw payload bytes from upstream.
    """

    ingestion_run_id: UUID
    reference: RawArtifactReference
    source_payload: bytes


@dataclass(frozen=True)
class RawArtifactRecord:
    """Persistence model for one immutable raw artifact row.

    Attributes:
        raw_artifact_id: Unique raw artifact identifier.
        ingestion_run_id: Ingestion run that first persisted the artifact.
        reference: Immutable dedupe identity values.
        source_payload: Immutable raw payload bytes.
        created_at_utc: Persistence row creation timestamp in UTC.
        completed_ingestion_run_id: Run that most recently completed semantic processing.
    """

    raw_artifact_id: UUID
    ingestion_run_id: UUID
    reference: RawArtifactReference
    source_payload: bytes
    created_at_utc: datetime
    completed_ingestion_run_id: UUID | None = None


@dataclass(frozen=True)
class RawArtifactPersistResult:
    """Result payload for immutable raw artifact upsert.

    Attributes:
        artifact: Persisted raw artifact row.
        deduplicated: Whether existing row was reused by unique key conflict.
    """

    artifact: RawArtifactRecord
    deduplicated: bool


@dataclass(frozen=True)
class RawArtifactReplayCandidate:
    """Successful immutable artifact eligible for canonical replay."""

    raw_artifact_id: UUID
    ingestion_run_id: UUID
    report_date_local: date
    created_at_utc: datetime
    open_positions_present: bool


@dataclass(frozen=True)
class RawRecordPersistRequest:
    """Input payload for one raw row persistence operation.

    Attributes:
        ingestion_run_id: Ingestion run identifier.
        raw_artifact_id: Parent immutable raw artifact identifier.
        artifact_reference: Immutable dedupe identity values.
        report_date_local: Optional local report date from payload metadata.
        section_name: Flex section name.
        source_row_ref: Deterministic source row reference within section.
        source_payload: Source row payload as JSON-compatible object.
    """

    ingestion_run_id: UUID
    raw_artifact_id: UUID
    artifact_reference: RawArtifactReference
    report_date_local: date | None
    section_name: str
    source_row_ref: str
    source_payload: dict[str, Any]


@dataclass(frozen=True)
class RawRecordPersistResult:
    """Summary result for raw row batch persistence.

    Attributes:
        inserted_count: Number of inserted raw rows.
        deduplicated_count: Number of rows skipped by unique-key conflict.
    """

    inserted_count: int
    deduplicated_count: int


@dataclass(frozen=True)
class RawRecordForCanonicalMapping:
    """Typed raw row payload required by canonical mapping workflows.

    Attributes:
        raw_record_id: Persistent raw row identifier.
        ingestion_run_id: Ingestion run that produced the row.
        account_id: Internal account context identifier.
        period_key: Ingestion period identity key.
        flex_query_id: Upstream Flex query identifier.
        report_date_local: Optional local report date.
        section_name: Flex section name.
        source_row_ref: Deterministic source row reference.
        source_payload: JSON-compatible source payload object.
    """

    raw_record_id: UUID
    ingestion_run_id: UUID
    account_id: str
    period_key: str
    flex_query_id: str
    report_date_local: date | None
    section_name: str
    source_row_ref: str
    source_payload: dict[str, Any]
    was_delivery: bool = False


@dataclass(frozen=True)
class CanonicalTradeFillUpsertRequest:
    """Canonical trade-fill upsert input contract.

    Attributes:
        account_id: Internal account context identifier.
        instrument_id: Canonical instrument identifier.
        ingestion_run_id: Ingestion run identifier.
        source_raw_record_id: Source raw row identifier.
        ib_exec_id: IB execution identity.
        transaction_id: Optional broker transaction identifier.
        trade_timestamp_utc: Trade timestamp in UTC ISO-8601 format.
        report_date_local: Local business date in YYYY-MM-DD format.
        side: Trade side (`BUY` or `SELL`).
        quantity: Trade quantity decimal string.
        price: Trade price decimal string.
        cost: Optional cost decimal string.
        commission: Optional commission decimal string.
        fees: Optional fees decimal string.
        realized_pnl: Optional realized PnL decimal string.
        net_cash: Optional net cash decimal string.
        net_cash_in_base: Optional net cash in base currency decimal string.
        fx_rate_to_base: Optional FX rate decimal string.
        currency: Trade currency code.
        functional_currency: Functional/base currency code.
        metadata_source_raw_record_id: Optional current metadata source when replay preserves an older origin.
    """

    account_id: str
    instrument_id: str
    ingestion_run_id: str
    source_raw_record_id: str
    ib_exec_id: str
    transaction_id: str | None
    trade_timestamp_utc: str
    report_date_local: str
    side: str
    quantity: str
    price: str
    cost: str | None
    commission: str | None
    fees: str | None
    realized_pnl: str | None
    net_cash: str | None
    net_cash_in_base: str | None
    fx_rate_to_base: str | None
    currency: str
    functional_currency: str
    metadata_source_raw_record_id: str | None = None
    option_multiplier: str | None = None


@dataclass(frozen=True)
class CanonicalCashflowUpsertRequest:
    """Canonical cashflow upsert input contract.

    Attributes:
        account_id: Internal account context identifier.
        instrument_id: Optional canonical instrument identifier.
        ingestion_run_id: Ingestion run identifier.
        source_raw_record_id: Source raw row identifier.
        transaction_id: Broker transaction identifier.
        cash_action: Canonical cash action label.
        report_date_local: Local business date in YYYY-MM-DD format.
        effective_at_utc: Optional effective timestamp in UTC ISO-8601 format.
        amount: Cash amount decimal string.
        amount_in_base: Optional base-currency cash amount decimal string.
        currency: Cash currency code.
        functional_currency: Functional/base currency code.
        withholding_tax: Optional withholding tax decimal string.
        fees: Optional fees decimal string.
    """

    account_id: str
    instrument_id: str | None
    ingestion_run_id: str
    source_raw_record_id: str
    transaction_id: str
    cash_action: str
    report_date_local: str
    effective_at_utc: str | None
    amount: str
    amount_in_base: str | None
    currency: str
    functional_currency: str
    withholding_tax: str | None
    fees: str | None


@dataclass(frozen=True)
class CanonicalFxUpsertRequest:
    """Canonical FX event upsert input contract.

    Attributes:
        account_id: Internal account context identifier.
        ingestion_run_id: Ingestion run identifier.
        source_raw_record_id: Source raw row identifier.
        transaction_id: Broker transaction identifier.
        report_date_local: Local business date in YYYY-MM-DD format.
        currency: Source currency code.
        functional_currency: Functional/base currency code.
        fx_rate: Optional FX rate decimal string.
        fx_source: Deterministic FX source label.
        provisional: Whether FX value is provisional.
        diagnostic_code: Optional deterministic diagnostic code.
    """

    account_id: str
    ingestion_run_id: str
    source_raw_record_id: str
    transaction_id: str
    report_date_local: str
    currency: str
    functional_currency: str
    fx_rate: str | None
    fx_source: str
    provisional: bool
    diagnostic_code: str | None


@dataclass(frozen=True)
class CanonicalCorpActionUpsertRequest:
    """Canonical corporate-action upsert input contract.

    Attributes:
        account_id: Internal account context identifier.
        instrument_id: Optional canonical instrument identifier.
        conid: Canonical IB instrument identifier.
        ingestion_run_id: Ingestion run identifier.
        source_raw_record_id: Source raw row identifier.
        action_id: Optional broker action identifier.
        transaction_id: Optional broker transaction identifier.
        reorg_code: Canonical corporate-action code.
        report_date_local: Local business date in YYYY-MM-DD format.
        description: Optional free-text description.
        requires_manual: Whether manual workflow is required.
        provisional: Whether downstream values are provisional.
        manual_case_id: Optional manual case identifier string.
    """

    account_id: str
    instrument_id: str | None
    conid: str
    ingestion_run_id: str
    source_raw_record_id: str
    action_id: str | None
    transaction_id: str | None
    reorg_code: str
    report_date_local: str
    description: str | None
    requires_manual: bool
    provisional: bool
    manual_case_id: str | None


@dataclass(frozen=True)
class CanonicalInstrumentUpsertRequest:
    """Canonical instrument upsert input contract with conid-first identity.

    Attributes:
        account_id: Internal account context identifier.
        conid: Canonical IB instrument identifier.
        symbol: Broker symbol.
        local_symbol: Optional broker local symbol.
        isin: Optional ISIN alias.
        cusip: Optional CUSIP alias.
        figi: Optional FIGI alias.
        asset_category: IB asset category.
        currency: Instrument currency code.
        description: Optional instrument description.
    """

    account_id: str
    conid: str
    symbol: str
    local_symbol: str | None
    isin: str | None
    cusip: str | None
    figi: str | None
    asset_category: str
    currency: str
    description: str | None
    statement_date: date | None = None


@dataclass(frozen=True)
class CanonicalInstrumentRecord:
    """Canonical instrument persistence record.

    Attributes:
        instrument_id: Canonical instrument identifier.
        account_id: Internal account context identifier.
        conid: Canonical IB instrument identifier.
    """

    instrument_id: UUID
    account_id: str
    conid: str


class IngestionRunRepositoryPort(Protocol):
    """Port definition for ingestion run lifecycle persistence and reads."""

    def db_ingestion_run_guard(self, account_id: str) -> ContextManager[None]:
        """Own an atomic workflow and recover only abandoned started rows."""

    def db_ingestion_run_create_started(
        self,
        account_id: str,
        run_type: str,
        period_key: str,
        flex_query_id: str,
        report_date_local: date | None,
    ) -> IngestionRunRecord:
        """Create a new started ingestion run under a single-active-run lock.

        Args:
            account_id: Internal account identifier.
            run_type: Trigger source (`scheduled`, `manual`, `reprocess`).
            period_key: Ingestion period identity key.
            flex_query_id: Upstream Flex query id.
            report_date_local: Optional report date in local business timezone.

        Returns:
            IngestionRunRecord: Newly created run row with `started` status.

        Raises:
            IngestionRunAlreadyActiveError: Raised when another started run exists.
            ValueError: Raised when an input value is invalid.
        """

    def db_ingestion_run_finalize(
        self,
        ingestion_run_id: UUID,
        status: str,
        error_code: str | None,
        error_message: str | None,
        diagnostics: list[dict[str, Any]] | None,
    ) -> IngestionRunRecord:
        """Finalize a started ingestion run to success or failed.

        Args:
            ingestion_run_id: Run identifier to finalize.
            status: Final status (`success` or `failed`).
            error_code: Optional deterministic error code.
            error_message: Optional human-readable error message.
            diagnostics: Optional structured diagnostics payload.

        Returns:
            IngestionRunRecord: Updated run row after finalization.

        Raises:
            LookupError: Raised when the run id is not found.
            ValueError: Raised when status or payload values are invalid.
        """

    def db_ingestion_run_get_by_id(self, ingestion_run_id: UUID) -> IngestionRunRecord | None:
        """Fetch one ingestion run by primary key.

        Args:
            ingestion_run_id: Run identifier.

        Returns:
            IngestionRunRecord | None: Matching run row, or None when absent.

        Raises:
            ValueError: Raised when input id is invalid.
        """

    def db_ingestion_run_list(
        self,
        limit: int,
        offset: int,
        sort_by: str = "started_at_utc",
        sort_dir: str = "desc",
    ) -> list[IngestionRunRecord]:
        """List ingestion runs with deterministic endpoint sort support.

        Args:
            limit: Max rows to return.
            offset: Rows to skip.
            sort_by: Sort field name.
            sort_dir: Sort direction (`asc` or `desc`).

        Returns:
            list[IngestionRunRecord]: Deterministically ordered run rows.

        Raises:
            ValueError: Raised when pagination arguments are invalid.
        """


class RawPersistenceRepositoryPort(Protocol):
    """Port definition for immutable raw artifact and raw row persistence."""

    def db_raw_successful_broker_account_ids(self, account_id: str) -> frozenset[str]:
        """Return broker account identities from successfully applied reports."""

    def db_raw_artifact_upsert(self, request: RawArtifactPersistRequest) -> RawArtifactPersistResult:
        """Persist or reuse immutable raw artifact by dedupe identity key.

        Args:
            request: Raw artifact persistence request payload.

        Returns:
            RawArtifactPersistResult: Persisted row and dedupe indicator.

        Raises:
            ValueError: Raised when request data is invalid.
            RuntimeError: Raised when persistence fails.
        """

    def db_raw_record_insert_many(self, requests: list[RawRecordPersistRequest]) -> RawRecordPersistResult:
        """Insert raw rows with deterministic conflict handling.

        Args:
            requests: Raw row persistence requests.

        Returns:
            RawRecordPersistResult: Inserted and deduplicated row counters.

        Raises:
            ValueError: Raised when requests are invalid.
            RuntimeError: Raised when persistence fails.
        """

    def db_raw_artifact_mark_completed(
        self,
        raw_artifact_id: UUID,
        completed_ingestion_run_id: UUID,
    ) -> None:
        """Record the ingestion run that completed semantic artifact processing.

        Args:
            raw_artifact_id: Raw artifact identifier.
            completed_ingestion_run_id: Completing ingestion run identifier.

        Returns:
            None: Completion lineage is updated as a side effect.

        Raises:
            ValueError: Raised when identifiers are invalid.
            RuntimeError: Raised when persistence fails or the artifact is absent.
        """


class RawRecordReadRepositoryPort(Protocol):
    """Port definition for raw-row reads used by canonical mapping workflows."""

    def db_raw_newer_open_positions_run(self, account_id: str, raw_artifact_id: UUID) -> UUID | None:
        """Return the raw-row owner of a newer published OpenPositions section for the same date."""

    def db_raw_record_list_successful_events_for_account(
        self, account_id: str,
    ) -> list[RawRecordForCanonicalMapping]:
        """List replayable event sources across periods and queries, oldest first."""

    def db_raw_record_list_changed_for_run(self, ingestion_run_id: UUID) -> list[RawRecordForCanonicalMapping]:
        """List raw rows that differ from their immediate prior ingestion version.

        Args:
            ingestion_run_id: Ingestion run identifier.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered changed raw rows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when read operation fails.
        """

    def db_raw_record_list_for_run(self, ingestion_run_id: UUID) -> list[RawRecordForCanonicalMapping]:
        """List raw rows for one ingestion run identity.

        Args:
            ingestion_run_id: Ingestion run identifier.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered raw rows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when read operation fails.
        """

    def db_raw_record_list_for_artifact(
        self,
        raw_artifact_id: UUID,
    ) -> list[RawRecordForCanonicalMapping]:
        """List every raw row persisted for one immutable artifact.

        Args:
            raw_artifact_id: Raw artifact identifier.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered artifact rows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when read operation fails.
        """

    def db_raw_record_list_for_period(
        self,
        account_id: str,
        period_key: str,
        flex_query_id: str,
    ) -> list[RawRecordForCanonicalMapping]:
        """List raw rows for one account/period/query identity.

        Args:
            account_id: Internal account identifier.
            period_key: Ingestion period identity key.
            flex_query_id: Upstream Flex query id.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered raw rows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when read operation fails.
        """

    def db_raw_artifact_replay_candidate_list(
        self,
        account_id: str,
        period_key: str,
        flex_query_id: str,
    ) -> list[RawArtifactReplayCandidate]:
        """List successful raw artifacts eligible for deterministic replay."""


class CanonicalPersistenceRepositoryPort(Protocol):
    """Port definition for canonical event and instrument UPSERT operations."""

    def db_canonical_transaction(self) -> ContextManager[None]:
        """Publish canonical events, projections and completion atomically."""

    def db_canonical_validate_trade_fills(self, requests: list[CanonicalTradeFillUpsertRequest]) -> None:
        """Reject identity or protected execution economics conflicting with stored history."""

    def db_canonical_mark_valuation_pending(self, account_id: str, ingestion_run_id: str) -> None:
        """Record an attempt to project the semantic run's broker valuations."""

    def db_canonical_instrument_upsert_many(
        self,
        requests: list[CanonicalInstrumentUpsertRequest],
    ) -> list[CanonicalInstrumentRecord]:
        """Persist canonical instruments by conid-first identity in one batch.

        Args:
            requests: Instrument upsert requests.

        Returns:
            list[CanonicalInstrumentRecord]: Persisted canonical instrument records.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_instrument_upsert(self, request: CanonicalInstrumentUpsertRequest) -> CanonicalInstrumentRecord:
        """Persist or reuse canonical instrument by conid-first identity.

        Args:
            request: Instrument upsert request.

        Returns:
            CanonicalInstrumentRecord: Persisted canonical instrument record.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_trade_fill_upsert(self, request: CanonicalTradeFillUpsertRequest) -> None:
        """UPSERT one canonical trade-fill event by frozen natural key.

        Args:
            request: Canonical trade-fill upsert request.

        Returns:
            None: Event upsert is persisted as a side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_cashflow_upsert(self, request: CanonicalCashflowUpsertRequest) -> None:
        """UPSERT one canonical cashflow event by frozen natural key.

        Args:
            request: Canonical cashflow upsert request.

        Returns:
            None: Event upsert is persisted as a side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_fx_upsert(self, request: CanonicalFxUpsertRequest) -> None:
        """UPSERT one canonical FX event by frozen natural key.

        Args:
            request: Canonical FX upsert request.

        Returns:
            None: Event upsert is persisted as a side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_corp_action_upsert(self, request: CanonicalCorpActionUpsertRequest) -> None:
        """UPSERT one canonical corporate-action event by frozen natural key.

        Args:
            request: Canonical corporate-action upsert request.

        Returns:
            None: Event upsert is persisted as a side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

    def db_canonical_bulk_upsert(
        self,
        trade_requests: list[CanonicalTradeFillUpsertRequest],
        cashflow_requests: list[CanonicalCashflowUpsertRequest],
        fx_requests: list[CanonicalFxUpsertRequest],
        corp_action_requests: list[CanonicalCorpActionUpsertRequest],
    ) -> None:
        """UPSERT canonical event batches in one shared transaction.

        Args:
            trade_requests: Canonical trade-fill requests.
            cashflow_requests: Canonical cashflow requests.
            fx_requests: Canonical FX requests.
            corp_action_requests: Canonical corporate-action requests.

        Returns:
            None: Event upserts are persisted as side effects.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """


@dataclass(frozen=True)
class LedgerTradeFillRecord:
    """Typed trade-fill row used by FIFO ledger computations.

    Attributes:
        event_trade_fill_id: Canonical trade-fill identifier.
        account_id: Internal account context identifier.
        instrument_id: Canonical instrument identifier.
        source_raw_record_id: Source raw row identifier.
        trade_timestamp_utc: Trade timestamp in UTC.
        report_date_local: Local business date associated with trade.
        side: Trade side (`BUY` or `SELL`).
        quantity: Trade quantity.
        price: Trade price.
        fees: Optional fees amount.
        commission: Optional commission amount.
        commission_currency: Commission currency, defaulting to trade currency when absent.
        functional_currency: Functional/base currency code.
        asset_category: Canonical instrument asset category.
        multiplier: Optional raw execution contract multiplier.
    """

    event_trade_fill_id: UUID
    account_id: str
    instrument_id: UUID
    source_raw_record_id: UUID
    trade_timestamp_utc: datetime
    report_date_local: date
    side: str
    quantity: str
    price: str
    fees: str | None
    commission: str | None
    functional_currency: str
    currency: str = "USD"
    transaction_id: str | None = None
    net_cash: str | None = None
    net_cash_in_base: str | None = None
    fx_rate_to_base: str | None = None
    close_price: str | None = None
    asset_category: str = "STK"
    multiplier: str | None = None
    commission_currency: str | None = None
    delivery: dict[str, str] | None = None


@dataclass(frozen=True)
class LedgerCashflowRecord:
    """Typed cashflow row used to incorporate fees and withholding impacts.

    Attributes:
        event_cashflow_id: Canonical cashflow identifier.
        account_id: Internal account context identifier.
        instrument_id: Optional canonical instrument identifier.
        report_date_local: Local business date associated with cashflow.
        withholding_tax: Optional withholding tax amount.
        fees: Optional fees amount.
        functional_currency: Functional/base currency code.
    """

    event_cashflow_id: UUID
    account_id: str
    instrument_id: UUID | None
    report_date_local: date
    withholding_tax: str | None
    fees: str | None
    functional_currency: str
    amount: str = "0"
    amount_in_base: str | None = None
    currency: str = "USD"
    cash_action: str = ""
    fx_rate_to_base: str | None = None


@dataclass(frozen=True)
class LedgerFxRateRecord:
    """Canonical conversion rate available to ledger fallback resolution."""

    report_date_local: date
    currency: str
    functional_currency: str
    fx_rate: str | None
    fx_source: str
    ingestion_run_id: UUID
    source_raw_record_id: UUID


@dataclass(frozen=True)
class LedgerOpenPositionValuationRecord:
    """Typed OpenPositions valuation row used for strict snapshot valuation.

    Attributes:
        instrument_id: Canonical instrument identifier.
        asset_category: Broker-reported asset category.
        currency: Broker-reported instrument currency.
        position_qty: Broker-reported quantity when a unique summary is available.
        mark_price: Optional broker-reported mark price.
        cost_basis_money: Optional broker-reported cost basis.
        broker_unrealized_pnl: Optional broker-reported unrealized PnL.
        fx_rate_to_base: Optional broker-reported FX rate to base currency.
        multiplier: Optional broker-reported contract multiplier.
        report_date_local: Optional broker report date.
    """

    instrument_id: UUID
    asset_category: str
    currency: str
    position_qty: str | None
    mark_price: str | None
    cost_basis_money: str | None
    broker_unrealized_pnl: str | None
    fx_rate_to_base: str | None
    multiplier: str | None
    report_date_local: date | None


@dataclass(frozen=True)
class LedgerCorporateActionRecord:
    """Deterministic quantity adjustment available to the FIFO ledger."""

    instrument_id: UUID
    report_date_local: date
    action_type: str
    adjustment_factor: str


@dataclass(frozen=True)
class LedgerSecurityMovementRecord:
    """Approved dated transfer or independent distribution in action currency."""

    event_corp_action_id: UUID
    source_raw_record_id: UUID
    source_instrument_id: UUID | None
    destination_instrument_id: UUID
    report_date_local: date
    quantity: str
    cost_basis: str | None
    currency: str


@dataclass(frozen=True)
class PositionLotUpsertRequest:
    """Input contract for deterministic position-lot persistence.

    Attributes:
        position_lot_id: Deterministic lot identifier.
        account_id: Internal account context identifier.
        instrument_id: Canonical instrument identifier.
        open_event_trade_fill_id: Original opening trade-fill identifier, absent for distributions.
        open_event_corp_action_id: Distribution or transfer introducing the lot on this instrument.
        opened_at_utc: Lot-open timestamp in UTC.
        closed_at_utc: Optional lot-close timestamp in UTC.
        open_quantity: Original lot open quantity.
        remaining_quantity: Remaining lot quantity.
        open_price: Lot open price.
        cost_basis_open: Lot open cost basis.
        cost_basis_remaining: Signed basis of the remaining shares.
        realized_pnl_to_date: Realized PnL associated with this lot.
        status: Lot status (`open` or `closed`).
    """

    position_lot_id: str
    account_id: str
    instrument_id: str
    open_event_trade_fill_id: str | None
    opened_at_utc: datetime
    closed_at_utc: datetime | None
    open_quantity: str
    remaining_quantity: str
    open_price: str
    cost_basis_open: str
    cost_basis_remaining: str
    realized_pnl_to_date: str
    status: str
    open_event_corp_action_id: str | None = None


@dataclass(frozen=True)
class PnlSnapshotDailyUpsertRequest:
    """Input contract for deterministic daily PnL snapshot persistence.

    Attributes:
        account_id: Internal account context identifier.
        report_date_local: Local report date in YYYY-MM-DD format.
        instrument_id: Canonical instrument identifier.
        position_qty: Open quantity.
        cost_basis: Optional cost basis value.
        realized_pnl: Realized PnL value.
        unrealized_pnl: Unrealized PnL value.
        total_pnl: Total PnL value.
        fees: Total fees impact.
        withholding_tax: Total withholding-tax impact.
        currency: Functional/base currency code.
        provisional: Whether snapshot values are provisional.
        valuation_source: Optional valuation source label.
        fx_source: Optional FX source label.
        ingestion_run_id: Optional ingestion run identifier.
        fx_dependencies: Consumed fallback lookups; None means legacy/unknown, [] means none were needed.
    """

    account_id: str
    report_date_local: str
    instrument_id: str
    position_qty: str
    cost_basis: str | None
    realized_pnl: str | None
    unrealized_pnl: str | None
    total_pnl: str | None
    fees: str
    withholding_tax: str
    currency: str
    provisional: bool
    valuation_source: str | None
    fx_source: str | None
    ingestion_run_id: str | None
    fx_dependencies: list[dict[str, str | None]] | None = None
    market_value: str | None = None


@dataclass(frozen=True)
class PnlSnapshotDailyRecord:
    """Typed daily PnL snapshot read model.

    Attributes:
        pnl_snapshot_daily_id: Daily snapshot identifier.
        account_id: Internal account context identifier.
        report_date_local: Local report date.
        instrument_id: Canonical instrument identifier.
        position_qty: Open quantity.
        cost_basis: Optional cost basis value.
        realized_pnl: Realized PnL value.
        unrealized_pnl: Unrealized PnL value.
        total_pnl: Total PnL value.
        fees: Total fees impact.
        withholding_tax: Total withholding-tax impact.
        currency: Functional/base currency code.
        provisional: Whether snapshot values are provisional.
        valuation_source: Optional valuation source label.
        fx_source: Optional FX source label.
        ingestion_run_id: Optional ingestion run identifier.
        created_at_utc: Snapshot row creation timestamp in UTC.
    """

    pnl_snapshot_daily_id: UUID
    account_id: str
    report_date_local: date
    instrument_id: UUID
    position_qty: str
    cost_basis: str | None
    realized_pnl: str | None
    unrealized_pnl: str | None
    total_pnl: str | None
    fees: str
    withholding_tax: str
    currency: str
    provisional: bool
    valuation_source: str | None
    fx_source: str | None
    ingestion_run_id: UUID | None
    created_at_utc: datetime


@dataclass(frozen=True)
class SnapshotCleanupCandidate:
    """Unsupported snapshot date and its scoped row count."""

    report_date_local: date
    row_count: int


class LedgerSnapshotRepositoryPort(Protocol):
    """Port definition for Task 7 ledger inputs and snapshot persistence."""

    def db_ledger_projection_transaction(self) -> ContextManager['LedgerSnapshotRepositoryPort']:
        """Commit lot and snapshot projections together, joining an existing transaction."""

    def db_ledger_prior_holding_ids(self, account_id: str, report_date_local: str) -> list[str]:
        """List prior holdings with a nonzero or unavailable broker quantity."""

    def db_ledger_has_removed_positions(self, account_id: str, ingestion_run_id: str, report_date_local: str) -> bool:
        """Check for removed positions or a change in summary completeness."""

    def db_ledger_instrument_ids_for_scope(
        self,
        account_id: str,
        conids: tuple[str, ...],
        currencies: tuple[str, ...],
    ) -> list[str]:
        """Resolve canonical instrument identifiers for affected source keys."""

    def db_ledger_instrument_currency_list(
        self,
        instrument_ids: tuple[str, ...],
    ) -> list[str]:
        """List distinct currencies for selected canonical instruments."""

    def db_ledger_instrument_asset_category_map(
        self,
        account_id: str,
        instrument_ids: tuple[str, ...],
    ) -> dict[str, str]:
        """Map selected account instruments to canonical asset categories."""

    def db_ledger_trade_fill_list_for_account(
        self,
        account_id: str,
        through_report_date_local: str | None = None,
        instrument_ids: tuple[str, ...] | None = None,
    ) -> list[LedgerTradeFillRecord]:
        """List trade-fill rows for FIFO computation in deterministic order.

        Args:
            account_id: Internal account identifier.
            through_report_date_local: Optional inclusive local-date upper bound.

        Returns:
            list[LedgerTradeFillRecord]: Deterministically ordered trade fills.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when database read fails.
        """

    def db_ledger_cashflow_list_for_account(
        self,
        account_id: str,
        through_report_date_local: str | None = None,
        instrument_ids: tuple[str, ...] | None = None,
    ) -> list[LedgerCashflowRecord]:
        """List cashflow rows for fee/withholding adjustments in deterministic order.

        Args:
            account_id: Internal account identifier.
            through_report_date_local: Optional inclusive local-date upper bound.

        Returns:
            list[LedgerCashflowRecord]: Deterministically ordered cashflows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when database read fails.
        """

    def db_ledger_open_position_valuation_list_for_run(
        self,
        account_id: str,
        ingestion_run_id: str,
        instrument_ids: tuple[str, ...] | None = None,
    ) -> list[LedgerOpenPositionValuationRecord]:
        """List broker OpenPositions valuation rows for one ingestion run.

        Args:
            account_id: Internal account identifier.
            ingestion_run_id: Ingestion run identifier.

        Returns:
            list[LedgerOpenPositionValuationRecord]: Broker valuation rows keyed by instrument.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when database read fails.
        """

    def db_ledger_fx_rate_list_for_account(
        self,
        account_id: str,
        through_report_date_local: str,
        currencies: tuple[str, ...] | None = None,
    ) -> list[LedgerFxRateRecord]:
        """List conversion rates through a report date in fallback order."""

    def db_ledger_corporate_action_list_for_account(
        self,
        account_id: str,
        through_report_date_local: str,
        instrument_ids: tuple[str, ...] | None = None,
    ) -> list[LedgerCorporateActionRecord]:
        """List deterministic auto-handled quantity adjustments."""

    def db_ledger_security_movement_list_for_account(
        self, account_id: str, through_report_date_local: str,
    ) -> list[LedgerSecurityMovementRecord]:
        """List active security resolutions globally so connected scopes can expand."""

    def db_position_lot_upsert_many(self, requests: list[PositionLotUpsertRequest]) -> None:
        """UPSERT deterministic position-lot rows in one batch operation.

        Args:
            requests: Position-lot upsert requests.

        Returns:
            None: Persistence is applied as side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence fails.
        """

    def db_position_lot_reconcile(
        self,
        account_id: str,
        through_report_date_local: str,
        requests: list[PositionLotUpsertRequest],
        instrument_ids: tuple[str, ...] | None = None,
    ) -> int:
        """Replace the scoped account lot projection with its complete FIFO history."""

    def db_pnl_snapshot_daily_upsert_many(self, requests: list[PnlSnapshotDailyUpsertRequest]) -> None:
        """UPSERT daily snapshot rows in one batch operation.

        Args:
            requests: Daily snapshot upsert requests.

        Returns:
            None: Persistence is applied as side effect.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence fails.
        """

    def db_pnl_snapshot_daily_unsupported_list(
        self,
        account_id: str,
        period_key: str,
        flex_query_id: str,
        supported_report_dates: tuple[str, ...],
    ) -> list[SnapshotCleanupCandidate]:
        """List unsupported snapshot dates within one explicit replay scope."""

    def db_pnl_snapshot_daily_unsupported_delete(
        self,
        account_id: str,
        period_key: str,
        flex_query_id: str,
        supported_report_dates: tuple[str, ...],
    ) -> int:
        """Delete unsupported snapshots within one explicit replay scope."""

    def db_pnl_snapshot_daily_list(
        self,
        account_id: str,
        limit: int,
        offset: int,
        sort_by: str,
        sort_dir: str,
        report_date_from: str | None = None,
        report_date_to: str | None = None,
    ) -> list[PnlSnapshotDailyRecord]:
        """List persisted daily snapshots for API/report surfaces.

        Args:
            account_id: Internal account identifier.
            limit: Maximum row count.
            offset: Number of rows to skip.
            sort_by: Sort field name.
            sort_dir: Sort direction (`asc` or `desc`).
            report_date_from: Optional inclusive lower report-date bound.
            report_date_to: Optional inclusive upper report-date bound.

        Returns:
            list[PnlSnapshotDailyRecord]: Deterministically ordered daily snapshots.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when database read fails.
        """

    def db_pnl_snapshot_daily_count(
        self,
        account_id: str,
        report_date_from: str | None = None,
        report_date_to: str | None = None,
    ) -> int:
        """Count snapshot rows for the list response envelope."""
