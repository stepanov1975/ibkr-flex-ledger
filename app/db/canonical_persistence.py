"""Database service for canonical mapping reads and UPSERT persistence."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from .session import db_connection_scope, db_transaction_scope
from .published_flex_sections import db_published_flex_sections_by_date
from .raw_fields import db_cash_transaction_rate, db_raw_numeric, db_trade_is_delivery
from .trade_consistency import db_validate_trade_consistency

from app.db.interfaces import (
    CanonicalCashflowUpsertRequest,
    CanonicalCorpActionUpsertRequest,
    CanonicalFxUpsertRequest,
    CanonicalInstrumentRecord,
    CanonicalInstrumentUpsertRequest,
    CanonicalPersistenceRepositoryPort,
    CanonicalTradeFillUpsertRequest,
    RawArtifactReplayCandidate,
    RawRecordForCanonicalMapping,
    RawRecordReadRepositoryPort,
)


_SUCCESSFUL_APPLICATIONS = (
    "CROSS JOIN LATERAL ("
    "SELECT COALESCE(owner.ended_at_utc, owner.started_at_utc) AS applied_at_utc, "
    "owner.ingestion_run_id AS applied_run_id WHERE owner.status='success' "
    "UNION ALL SELECT COALESCE(completion.ended_at_utc, completion.started_at_utc), "
    "completion.ingestion_run_id WHERE completion.status='success' "
    "AND completion.ingestion_run_id<>owner.ingestion_run_id"
    ") application "
)


class SQLAlchemyCanonicalPersistenceService(CanonicalPersistenceRepositoryPort, RawRecordReadRepositoryPort):
    """SQLAlchemy implementation of canonical mapping read and UPSERT operations."""

    _RAW_RECORD_SELECT_COLUMNS = (
        "SELECT raw_record_id, ingestion_run_id, account_id, period_key, flex_query_id, "
        "report_date_local, section_name, source_row_ref, source_payload "
        "FROM raw_record "
    )
    _RAW_RECORD_QUERY_BY_PERIOD = (
        _RAW_RECORD_SELECT_COLUMNS
        + "WHERE account_id = :account_id AND period_key = :period_key AND flex_query_id = :flex_query_id "
        + "ORDER BY created_at_utc ASC, raw_record_id ASC"
    )
    _RAW_RECORD_QUERY_BY_RUN_ID = (
        _RAW_RECORD_SELECT_COLUMNS
        + "WHERE ingestion_run_id = CAST(:ingestion_run_id AS uuid) "
        + "ORDER BY created_at_utc ASC, raw_record_id ASC"
    )
    _RAW_RECORD_QUERY_BY_ARTIFACT_ID = (
        _RAW_RECORD_SELECT_COLUMNS
        + "WHERE raw_artifact_id = CAST(:raw_artifact_id AS uuid) "
        + "ORDER BY created_at_utc ASC, raw_record_id ASC"
    )
    _RAW_RECORD_QUERY_CHANGED_BY_RUN_ID = (
        "WITH current_artifact AS ("
        "SELECT artifact.raw_artifact_id, artifact.account_id, artifact.period_key, artifact.report_date_local, "
        "artifact.created_at_utc, COALESCE(run.ended_at_utc, run.started_at_utc) AS applied_at_utc "
        "FROM raw_artifact artifact JOIN ingestion_run run USING (ingestion_run_id) "
        "WHERE artifact.ingestion_run_id=CAST(:ingestion_run_id AS uuid)"
        "), preceding_applications AS MATERIALIZED ("
        "SELECT artifact.raw_artifact_id, artifact.created_at_utc, artifact.flex_query_id, "
        "artifact.report_date_local, artifact.period_key, application.applied_at_utc, application.applied_run_id, "
        "(completion.status='success' OR (artifact.completed_ingestion_run_id IS NULL AND owner.status='success')) "
        "AS is_published "
        "FROM current_artifact current JOIN raw_artifact artifact ON artifact.account_id=current.account_id "
        "JOIN ingestion_run owner ON owner.ingestion_run_id=artifact.ingestion_run_id "
        "LEFT JOIN ingestion_run completion ON completion.ingestion_run_id=artifact.completed_ingestion_run_id "
        + _SUCCESSFUL_APPLICATIONS
        + "WHERE artifact.raw_artifact_id<>current.raw_artifact_id AND application.applied_at_utc<=current.applied_at_utc"
        # Check the last account application before relying on a query-specific row reference.
        "), latest_application AS ("
        "SELECT flex_query_id, raw_artifact_id, applied_at_utc FROM preceding_applications "
        "ORDER BY applied_at_utc DESC, applied_run_id DESC, created_at_utc DESC, raw_artifact_id DESC LIMIT 1"
        "), preceding_positions AS ("
        "SELECT previous.raw_artifact_id FROM preceding_applications previous CROSS JOIN current_artifact current "
        "WHERE previous.is_published AND previous.report_date_local IS NOT DISTINCT FROM current.report_date_local "
        "AND (current.report_date_local IS NOT NULL OR previous.period_key=current.period_key) "
        "AND (previous.created_at_utc, previous.raw_artifact_id)<(current.created_at_utc, current.raw_artifact_id) "
        "AND EXISTS (SELECT 1 FROM raw_record position_row WHERE position_row.raw_artifact_id=previous.raw_artifact_id "
        "AND position_row.section_name='OpenPositions') "
        "ORDER BY previous.created_at_utc DESC, previous.raw_artifact_id DESC LIMIT 1"
        ") "
        "SELECT current.raw_record_id, current.ingestion_run_id, current.account_id, current.period_key, "
        "current.flex_query_id, current.report_date_local, current.section_name, current.source_row_ref, "
        "current.source_payload, "
        f"(current.section_name='Trades' AND COALESCE({db_trade_is_delivery('latest_row')}, "
        f"{db_trade_is_delivery('prior')})) AS was_delivery "
        "FROM current_artifact target JOIN raw_record current USING (raw_artifact_id) "
        "LEFT JOIN raw_record prior_position ON current.section_name='OpenPositions' "
        "AND prior_position.raw_artifact_id=(SELECT raw_artifact_id FROM preceding_positions) "
        "AND prior_position.section_name='OpenPositions' AND prior_position.source_row_ref=current.source_row_ref "
        "LEFT JOIN latest_application latest ON current.section_name<>'OpenPositions' "
        "AND latest.flex_query_id=current.flex_query_id "
        "LEFT JOIN raw_record latest_row ON latest_row.raw_artifact_id=latest.raw_artifact_id "
        "AND latest_row.section_name=current.section_name AND latest_row.source_row_ref=current.source_row_ref "
        "AND (latest.applied_at_utc<target.applied_at_utc OR "
        "(latest_row.created_at_utc, latest_row.raw_record_id)<(current.created_at_utc, current.raw_record_id)) "
        "LEFT JOIN LATERAL ("
        "SELECT previous.raw_record_id, previous.report_date_local, previous.source_payload "
        "FROM raw_record previous JOIN preceding_applications application USING (raw_artifact_id) "
        "WHERE latest_row.raw_record_id IS NULL "
        "AND current.section_name NOT IN ('OpenPositions','CashTransactions','ConversionRates','CorporateActions') "
        "AND previous.account_id = current.account_id "
        "AND previous.flex_query_id = current.flex_query_id "
        "AND previous.section_name = current.section_name "
        "AND previous.source_row_ref = current.source_row_ref "
        "AND (application.applied_at_utc<target.applied_at_utc OR "
        "(previous.created_at_utc, previous.raw_record_id)<(current.created_at_utc, current.raw_record_id)) "
        "ORDER BY application.applied_at_utc DESC, application.applied_run_id DESC, application.created_at_utc DESC, "
        "application.raw_artifact_id DESC, previous.created_at_utc DESC, previous.raw_record_id DESC "
        "LIMIT 1"
        ") AS prior ON TRUE "
        "WHERE current.ingestion_run_id = CAST(:ingestion_run_id AS uuid) "
        "AND ((current.section_name='CorporateActions' AND current.source_payload->>'type' IN ('IC','SO','SPINOFF')) "
        # A historical match may predate a changed reference or an application from another query.
        "OR (current.section_name IN ('Trades','CashTransactions','ConversionRates','CorporateActions') "
        "AND (latest_row.raw_record_id IS NULL OR (current.report_date_local IS DISTINCT FROM latest_row.report_date_local "
        # Explicit Flex dates contain digits. Missing dates and placeholders can inherit a new statement day.
        "AND COALESCE(current.source_payload->>'reportDate', '') !~ '[0-9]'))) "
        "OR current.source_payload IS DISTINCT FROM "
        "COALESCE(latest_row.source_payload, prior.source_payload, prior_position.source_payload)) "
        "ORDER BY current.created_at_utc ASC, current.raw_record_id ASC"
    )
    _RAW_ARTIFACT_REPLAY_CANDIDATE_QUERY = (
        "SELECT artifact.raw_artifact_id, artifact.ingestion_run_id, artifact.report_date_local, "
        "artifact.created_at_utc, EXISTS ("
        "SELECT 1 FROM raw_record position_row "
        "WHERE position_row.raw_artifact_id = artifact.raw_artifact_id "
        "AND position_row.section_name = 'OpenPositions'"
        ") AS open_positions_present "
        "FROM raw_artifact artifact "
        "JOIN ingestion_run owner ON owner.ingestion_run_id = artifact.ingestion_run_id "
        "LEFT JOIN ingestion_run completion ON completion.ingestion_run_id = artifact.completed_ingestion_run_id "
        "WHERE artifact.account_id = :account_id "
        "AND artifact.period_key = :period_key "
        "AND artifact.flex_query_id = :flex_query_id "
        "AND artifact.report_date_local IS NOT NULL "
        "AND ((artifact.completed_ingestion_run_id IS NOT NULL AND completion.status = 'success') "
        "OR (artifact.completed_ingestion_run_id IS NULL AND owner.status = 'success')) "
        "ORDER BY artifact.report_date_local ASC, artifact.created_at_utc ASC, artifact.raw_artifact_id ASC"
    )

    def __init__(self, engine: Engine):
        """Initialize canonical persistence service.

        Args:
            engine: SQLAlchemy engine used for all persistence operations.

        Returns:
            None: Initializer does not return values.

        Raises:
            ValueError: Raised when engine is invalid.
        """

        if engine is None:
            raise ValueError("engine must not be None")

        self._engine = engine

    @contextmanager
    def db_canonical_transaction(self) -> Iterator[None]:
        """Commit canonical events and their projections as one publication."""
        from .snapshot_repair import repair_changed_snapshots

        with db_transaction_scope(self._engine), db_connection_scope(self._engine) as connection:
            yield
            repair_changed_snapshots(connection)

    def db_canonical_validate_trade_fills(self, requests: list[CanonicalTradeFillUpsertRequest]) -> None:
        """Reject inconsistent source executions before canonical publication."""
        with db_connection_scope(self._engine) as connection:
            db_validate_trade_consistency(connection, requests)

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

        normalized_account_id = self._db_canonical_validate_non_empty_text(account_id, "account_id")
        normalized_period_key = self._db_canonical_validate_non_empty_text(period_key, "period_key")
        normalized_flex_query_id = self._db_canonical_validate_non_empty_text(flex_query_id, "flex_query_id")

        return self._db_canonical_read_raw_rows(
            query_template=self._RAW_RECORD_QUERY_BY_PERIOD,
            parameters={
                "account_id": normalized_account_id,
                "period_key": normalized_period_key,
                "flex_query_id": normalized_flex_query_id,
            },
        )

    def db_raw_record_list_successful_events_for_account(
        self, account_id: str,
    ) -> list[RawRecordForCanonicalMapping]:
        """Read first and latest known successful applications across periods and queries.

        Recovery can finish an older artifact after a newer one. Keep both a
        successful raw-row owner and a later completion so retries do not erase
        the first known successful application. Failed-write lineage is not
        inferred when no successful application record survives.
        """

        return self._db_canonical_read_raw_rows(
            query_template=(
                "SELECT raw.raw_record_id, raw.ingestion_run_id, raw.account_id, raw.period_key, "
                "raw.flex_query_id, raw.report_date_local, raw.section_name, raw.source_row_ref, raw.source_payload "
                "FROM raw_record raw JOIN raw_artifact artifact USING (raw_artifact_id) "
                "JOIN ingestion_run owner ON owner.ingestion_run_id=raw.ingestion_run_id "
                "LEFT JOIN ingestion_run completion ON completion.ingestion_run_id=artifact.completed_ingestion_run_id "
                + _SUCCESSFUL_APPLICATIONS
                + "WHERE raw.account_id=:account_id "
                "AND ((raw.section_name='Trades' AND raw.source_row_ref LIKE 'Trades:Trade:%') "
                "OR (raw.section_name='CashTransactions' AND raw.source_row_ref LIKE 'CashTransactions:CashTransaction:%') "
                "OR (raw.section_name='ConversionRates' AND raw.source_row_ref LIKE 'ConversionRates:ConversionRate:%') "
                "OR (raw.section_name='CorporateActions' AND raw.source_row_ref LIKE 'CorporateActions:CorporateAction:%')) "
                "ORDER BY application.applied_at_utc, application.applied_run_id, "
                "artifact.created_at_utc, artifact.raw_artifact_id, raw.created_at_utc, raw.raw_record_id"
            ),
            parameters={"account_id": self._db_canonical_validate_non_empty_text(account_id, "account_id")},
        )

    def db_raw_artifact_replay_candidate_list(
        self,
        account_id: str,
        period_key: str,
        flex_query_id: str,
    ) -> list[RawArtifactReplayCandidate]:
        """List successful immutable raw artifacts eligible for replay."""

        parameters = {
            "account_id": self._db_canonical_validate_non_empty_text(account_id, "account_id"),
            "period_key": self._db_canonical_validate_non_empty_text(period_key, "period_key"),
            "flex_query_id": self._db_canonical_validate_non_empty_text(flex_query_id, "flex_query_id"),
        }
        try:
            with db_connection_scope(self._engine) as connection:
                rows = connection.execute(
                    text(self._RAW_ARTIFACT_REPLAY_CANDIDATE_QUERY),
                    parameters,
                ).mappings().all()
        except SQLAlchemyError as error:
            raise RuntimeError("raw artifact replay candidate read failed") from error

        return [
            RawArtifactReplayCandidate(
                raw_artifact_id=row["raw_artifact_id"],
                ingestion_run_id=row["ingestion_run_id"],
                report_date_local=row["report_date_local"],
                created_at_utc=row["created_at_utc"],
                open_positions_present=row["open_positions_present"],
            )
            for row in rows
        ]

    def db_raw_newer_open_positions_run(self, account_id: str, raw_artifact_id: UUID) -> UUID | None:
        """Keep the newest dated valuation evidence when recovering an older artifact."""
        sources = db_published_flex_sections_by_date(account_id, ("OpenPositions",)).cte("published_positions")
        statement = text(
            "SELECT DISTINCT position.ingestion_run_id FROM published_positions published "
            "JOIN raw_artifact recovering ON recovering.report_date_local=published.report_date_local "
            "JOIN raw_record position ON position.raw_artifact_id=published.raw_artifact_id "
            "AND position.section_name=published.section_name "
            "WHERE recovering.raw_artifact_id=:raw_artifact_id AND recovering.account_id=:account_id "
            "AND (published.created_at_utc,published.raw_artifact_id) "
            "> (recovering.created_at_utc,recovering.raw_artifact_id)"
        ).columns().add_cte(sources)
        try:
            with db_connection_scope(self._engine) as connection:
                rows = connection.execute(statement, {"raw_artifact_id": raw_artifact_id, "account_id": account_id}).scalars().all()
        except SQLAlchemyError as error:
            raise RuntimeError("newer OpenPositions source lookup failed") from error
        if len(rows) > 1:
            raise RuntimeError("published OpenPositions rows reference multiple ingestion runs")
        return rows[0] if rows else None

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

        if ingestion_run_id is None:
            raise ValueError("ingestion_run_id must not be None")

        return self._db_canonical_read_raw_rows(
            query_template=self._RAW_RECORD_QUERY_BY_RUN_ID,
            parameters={"ingestion_run_id": str(ingestion_run_id)},
        )

    def db_raw_record_list_changed_for_run(self, ingestion_run_id: UUID) -> list[RawRecordForCanonicalMapping]:
        """List changed rows using applied event and same-date position evidence.

        Canonical rows skip mapping only when the last successful application
        establishes unchanged evidence in this query. Positions compare to one
        whole published section for the date, including an explicitly empty one.

        Args:
            ingestion_run_id: Ingestion run identifier.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered changed raw rows.

        Raises:
            ValueError: Raised when input values are invalid.
            RuntimeError: Raised when read operation fails.
        """

        if ingestion_run_id is None:
            raise ValueError("ingestion_run_id must not be None")

        return self._db_canonical_read_raw_rows(
            query_template=self._RAW_RECORD_QUERY_CHANGED_BY_RUN_ID,
            parameters={"ingestion_run_id": str(ingestion_run_id)},
        )

    def db_raw_record_list_for_artifact(
        self,
        raw_artifact_id: UUID,
    ) -> list[RawRecordForCanonicalMapping]:
        """List every raw row persisted for one immutable artifact."""

        if raw_artifact_id is None:
            raise ValueError("raw_artifact_id must not be None")

        return self._db_canonical_read_raw_rows(
            query_template=self._RAW_RECORD_QUERY_BY_ARTIFACT_ID,
            parameters={"raw_artifact_id": str(raw_artifact_id)},
        )

    def db_canonical_mark_valuation_pending(self, account_id: str, ingestion_run_id: str) -> None:
        """Persist valuation-attempt time even when no canonical rows changed."""
        try:
            with db_connection_scope(self._engine, write=True) as connection:
                connection.execute(text(
                    "UPDATE raw_artifact SET valuation_pending_at_utc=clock_timestamp() "
                    "WHERE account_id=:account_id AND raw_artifact_id IN ("
                    "SELECT raw_artifact_id FROM raw_record WHERE account_id=:account_id "
                    "AND ingestion_run_id=CAST(:run_id AS uuid) AND section_name='OpenPositions')"
                ), {"account_id": account_id, "run_id": ingestion_run_id})
        except SQLAlchemyError as error:
            raise RuntimeError("valuation attempt recording failed") from error

    def db_canonical_instrument_upsert_many(
        self,
        requests: list[CanonicalInstrumentUpsertRequest],
    ) -> list[CanonicalInstrumentRecord]:
        """Batch instrument writes and recheck resolutions in the same transaction.

        Args:
            requests: Instrument upsert requests.

        Returns:
            list[CanonicalInstrumentRecord]: Persisted canonical instrument records.

        Raises:
            ValueError: Raised when request values are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

        if requests is None:
            raise ValueError("requests must not be None")
        if len(requests) == 0:
            return []

        normalized_requests = [self._db_canonical_validate_instrument_request(request) for request in requests]
        requests_json = json.dumps(
            [
                {
                    "account_id": request.account_id,
                    "conid": request.conid,
                    "symbol": request.symbol,
                    "local_symbol": request.local_symbol,
                    "isin": request.isin,
                    "cusip": request.cusip,
                    "figi": request.figi,
                    "asset_category": request.asset_category,
                    "currency": request.currency,
                    "description": request.description,
                    "statement_date": request.statement_date.isoformat() if request.statement_date else None,
                }
                for request in normalized_requests
            ]
        )

        try:
            with db_connection_scope(self._engine, write=True) as connection:
                from app.db.corporate_action_accounting import CorporateActionAccountingRevision

                # Instrument metadata is part of the evidence even without new events.
                account_ids = sorted({request.account_id for request in normalized_requests})
                with CorporateActionAccountingRevision(connection).canonical_revision([], account_ids):
                    rows = connection.execute(
                        text(
                            "WITH input AS ("
                            "SELECT * FROM jsonb_to_recordset(CAST(:requests_json AS jsonb)) AS value("
                            "account_id text, conid text, symbol text, local_symbol text, "
                            "isin text, cusip text, figi text, asset_category text, "
                            "currency text, description text, statement_date date"
                            ")"
                            "), newer AS ("
                            "SELECT i.instrument_id, i.account_id, i.conid FROM input "
                            "JOIN instrument i USING (account_id, conid) WHERE EXISTS ("
                            "SELECT 1 FROM pnl_snapshot_daily s WHERE s.account_id=i.account_id "
                            "AND s.instrument_id=i.instrument_id AND s.report_date_local>input.statement_date)"
                            "), upserted AS ("
                            "INSERT INTO instrument ("
                            "account_id, conid, symbol, local_symbol, isin, cusip, figi, "
                            "asset_category, currency, description"
                            ") SELECT account_id, conid, symbol, local_symbol, isin, cusip, figi, "
                            "asset_category, currency, description FROM input "
                            "WHERE NOT EXISTS (SELECT 1 FROM newer n WHERE n.account_id=input.account_id AND n.conid=input.conid) "
                            "ON CONFLICT (account_id, conid) DO UPDATE SET "
                            "symbol = EXCLUDED.symbol, "
                            "local_symbol = COALESCE(EXCLUDED.local_symbol, instrument.local_symbol), "
                            "isin = COALESCE(EXCLUDED.isin, instrument.isin), "
                            "cusip = COALESCE(EXCLUDED.cusip, instrument.cusip), "
                            "figi = COALESCE(EXCLUDED.figi, instrument.figi), "
                            "asset_category = EXCLUDED.asset_category, "
                            "currency = EXCLUDED.currency, "
                            "description = COALESCE(EXCLUDED.description, instrument.description), "
                            "updated_at_utc = now() "
                            "RETURNING instrument_id, account_id, conid"
                            ") SELECT * FROM upserted UNION ALL SELECT * FROM newer ORDER BY conid"
                        ),
                        {"requests_json": requests_json},
                    ).mappings().all()
        except SQLAlchemyError as error:
            raise RuntimeError("canonical instrument batch upsert failed") from error

        return [
            CanonicalInstrumentRecord(
                instrument_id=row["instrument_id"],
                account_id=row["account_id"],
                conid=row["conid"],
            )
            for row in rows
        ]

    def db_canonical_instrument_upsert(self, request: CanonicalInstrumentUpsertRequest) -> CanonicalInstrumentRecord:
        """Persist or reuse one canonical instrument by conid-first identity."""

        try:
            return self.db_canonical_instrument_upsert_many([request])[0]
        except RuntimeError as error:
            raise RuntimeError("canonical instrument upsert failed") from error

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

        self.db_canonical_bulk_upsert(
            trade_requests=[request],
            cashflow_requests=[],
            fx_requests=[],
            corp_action_requests=[],
        )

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

        self.db_canonical_bulk_upsert(
            trade_requests=[],
            cashflow_requests=[request],
            fx_requests=[],
            corp_action_requests=[],
        )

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

        self.db_canonical_bulk_upsert(
            trade_requests=[],
            cashflow_requests=[],
            fx_requests=[request],
            corp_action_requests=[],
        )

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

        self.db_canonical_bulk_upsert(
            trade_requests=[],
            cashflow_requests=[],
            fx_requests=[],
            corp_action_requests=[request],
        )

    def db_canonical_bulk_upsert(
        self,
        trade_requests: list[CanonicalTradeFillUpsertRequest],
        cashflow_requests: list[CanonicalCashflowUpsertRequest],
        fx_requests: list[CanonicalFxUpsertRequest],
        corp_action_requests: list[CanonicalCorpActionUpsertRequest],
    ) -> None:
        """Persist canonical event requests in one shared database transaction.

        Args:
            trade_requests: Canonical trade-fill requests.
            cashflow_requests: Canonical cashflow requests.
            fx_requests: Canonical FX requests.
            corp_action_requests: Canonical corporate-action requests.

        Returns:
            None: Event upserts are persisted as side effects.

        Raises:
            ValueError: Raised when request payloads are invalid.
            RuntimeError: Raised when persistence operation fails.
        """

        normalized_trade_requests = [self._db_canonical_validate_trade_request(request) for request in trade_requests]
        normalized_cashflow_requests = [
            self._db_canonical_validate_cashflow_request(request) for request in cashflow_requests
        ]
        normalized_fx_requests = [self._db_canonical_validate_fx_request(request) for request in fx_requests]
        normalized_corp_action_requests = [
            self._db_canonical_validate_corp_action_request(request) for request in corp_action_requests
        ]

        corp_action_requests_with_action_id = [
            request for request in normalized_corp_action_requests if request["action_id"] is not None
        ]
        corp_action_requests_without_action_id = [
            request for request in normalized_corp_action_requests if request["action_id"] is None
        ]

        try:
            with db_connection_scope(self._engine, write=True) as connection:
                if normalized_trade_requests:
                    connection.execute(
                        text(
                            "INSERT INTO event_trade_fill ("
                            "account_id, instrument_id, ingestion_run_id, source_raw_record_id, metadata_source_raw_record_id, "
                            "ib_exec_id, transaction_id, "
                            "trade_timestamp_utc, report_date_local, side, quantity, price, cost, commission, fees, "
                            "realized_pnl, net_cash, net_cash_in_base, fx_rate_to_base, currency, functional_currency, description"
                            ") VALUES ("
                            ":account_id, CAST(:instrument_id AS uuid), CAST(:ingestion_run_id AS uuid), "
                            "CAST(:source_raw_record_id AS uuid), "
                            "COALESCE(CAST(:metadata_source_raw_record_id AS uuid), CAST(:source_raw_record_id AS uuid)), "
                            ":ib_exec_id, :transaction_id, "
                            "CAST(:trade_timestamp_utc AS timestamptz), CAST(:report_date_local AS date), :side, "
                            "CAST(:quantity AS numeric), CAST(:price AS numeric), CAST(:cost AS numeric), "
                            "CAST(:commission AS numeric), CAST(:fees AS numeric), CAST(:realized_pnl AS numeric), "
                            "CAST(:net_cash AS numeric), CAST(:net_cash_in_base AS numeric), "
                            "CAST(:fx_rate_to_base AS numeric), :currency, :functional_currency, "
                            "(SELECT NULLIF(BTRIM(source_payload->>'description'), '') FROM raw_record "
                            "WHERE raw_record_id=COALESCE(CAST(:metadata_source_raw_record_id AS uuid), "
                            "CAST(:source_raw_record_id AS uuid)))"
                            ") ON CONFLICT ON CONSTRAINT uq_event_trade_fill_account_exec DO UPDATE SET "
                            "price = EXCLUDED.price, "
                            "commission = EXCLUDED.commission, "
                            "realized_pnl = EXCLUDED.realized_pnl, "
                            "net_cash = EXCLUDED.net_cash, "
                            "net_cash_in_base = EXCLUDED.net_cash_in_base, "
                            "fx_rate_to_base = EXCLUDED.fx_rate_to_base, "
                            "cost = EXCLUDED.cost, "
                            # Only consumed metadata changes invalidate existing accounting snapshots.
                            "metadata_source_raw_record_id = CASE WHEN ("
                            "SELECT COUNT(DISTINCT jsonb_build_array("
                            "COALESCE(NULLIF(UPPER(BTRIM(metadata.source_payload->>'ibCommissionCurrency')), ''), "
                            "UPPER(BTRIM(event_trade_fill.currency))), "
                            f"COALESCE(({db_raw_numeric('multiplier', 'metadata')}), 1), "
                            f"{db_raw_numeric('closePrice', 'metadata')}, "
                            f"{db_raw_numeric('fifoPnlRealized', 'metadata')}, "
                            f"{db_raw_numeric('ibCommission', 'metadata')}, {db_raw_numeric('fees', 'metadata')}, "
                            f"{db_raw_numeric('fxRateToBase', 'metadata')}, {db_raw_numeric('netCash', 'metadata')}, "
                            f"{db_raw_numeric('netCashInBase', 'metadata')}, "
                            f"CASE WHEN {db_trade_is_delivery('metadata')} THEN jsonb_build_array("
                            "metadata.source_payload->>'notes', metadata.source_payload->>'conid', "
                            "metadata.source_payload->>'underlyingConid', metadata.source_payload->>'putCall', "
                            f"metadata.source_payload->>'strike', {db_raw_numeric('cost', 'metadata')}) END"
                            ")) > 1 FROM raw_record metadata WHERE metadata.raw_record_id IN ("
                            "COALESCE(event_trade_fill.metadata_source_raw_record_id, event_trade_fill.source_raw_record_id), "
                            "EXCLUDED.metadata_source_raw_record_id)) "
                            "THEN EXCLUDED.metadata_source_raw_record_id ELSE event_trade_fill.metadata_source_raw_record_id END, "
                            "description = COALESCE(EXCLUDED.description, event_trade_fill.description)"
                        ),
                        normalized_trade_requests,
                    )

                if normalized_cashflow_requests:
                    connection.execute(
                        text(
                            "INSERT INTO event_cashflow ("
                            "account_id, instrument_id, ingestion_run_id, source_raw_record_id, transaction_id, cash_action, "
                            "report_date_local, effective_at_utc, amount, amount_in_base, currency, functional_currency, "
                            "withholding_tax, fees, is_correction"
                            ") VALUES ("
                            ":account_id, CAST(:instrument_id AS uuid), CAST(:ingestion_run_id AS uuid), "
                            "CAST(:source_raw_record_id AS uuid), :transaction_id, :cash_action, "
                            "CAST(:report_date_local AS date), CAST(:effective_at_utc AS timestamptz), "
                            "CAST(:amount AS numeric), CAST(:amount_in_base AS numeric), :currency, :functional_currency, "
                            "CAST(:withholding_tax AS numeric), CAST(:fees AS numeric), false"
                            ") ON CONFLICT ON CONSTRAINT uq_event_cashflow_account_txn_action_ccy DO UPDATE SET "
                            "ingestion_run_id = EXCLUDED.ingestion_run_id, "
                            "source_raw_record_id = EXCLUDED.source_raw_record_id, "
                            "instrument_id = COALESCE(EXCLUDED.instrument_id, event_cashflow.instrument_id), "
                            "report_date_local = EXCLUDED.report_date_local, "
                            "effective_at_utc = EXCLUDED.effective_at_utc, "
                            "amount = EXCLUDED.amount, "
                            "amount_in_base = EXCLUDED.amount_in_base, "
                            "withholding_tax = EXCLUDED.withholding_tax, "
                            "fees = EXCLUDED.fees, "
                            # The mutation trigger ignores provenance-only changes. A new
                            # transaction rate can change economics without changing amounts.
                            "updated_at_utc = CASE WHEN EXCLUDED.currency<>EXCLUDED.functional_currency "
                            "AND (EXCLUDED.amount_in_base IS NULL OR COALESCE(EXCLUDED.fees,0)<>0 "
                            "OR COALESCE(EXCLUDED.withholding_tax,0)<>0) AND "
                            f"(SELECT {db_cash_transaction_rate()} FROM raw_record raw "
                            "WHERE raw.raw_record_id=event_cashflow.source_raw_record_id) IS DISTINCT FROM "
                            f"(SELECT {db_cash_transaction_rate()} FROM raw_record raw "
                            "WHERE raw.raw_record_id=EXCLUDED.source_raw_record_id) "
                            "THEN clock_timestamp() ELSE event_cashflow.updated_at_utc END, "
                            "is_correction = event_cashflow.is_correction "
                            "OR event_cashflow.amount IS DISTINCT FROM EXCLUDED.amount "
                            "OR event_cashflow.report_date_local IS DISTINCT FROM EXCLUDED.report_date_local"
                        ),
                        normalized_cashflow_requests,
                    )

                if normalized_fx_requests:
                    # Replace pre-fix ordinal identities only when this date/pair
                    # is being rebuilt. Older provenance can point to another date
                    # because legacy FX UPSERTs preserved the first raw-row id.
                    connection.execute(
                        text(
                            "DELETE FROM event_fx AS legacy USING raw_record AS source "
                            "WHERE legacy.source_raw_record_id = source.raw_record_id "
                            "AND legacy.account_id = :account_id "
                            "AND legacy.report_date_local = CAST(:report_date_local AS date) "
                            "AND legacy.currency = :currency "
                            "AND legacy.functional_currency = :functional_currency "
                            "AND legacy.fx_source = 'conversion_rates' "
                            "AND source.section_name = 'ConversionRates' "
                            "AND NULLIF(BTRIM(source.source_payload->>'transactionID'), '') IS NULL "
                            "AND legacy.transaction_id = source.source_row_ref "
                            "AND legacy.transaction_id <> :transaction_id"
                        ),
                        normalized_fx_requests,
                    )
                    connection.execute(
                        text(
                            "INSERT INTO event_fx ("
                            "account_id, ingestion_run_id, source_raw_record_id, transaction_id, report_date_local, currency, "
                            "functional_currency, fx_rate, fx_source, provisional, diagnostic_code"
                            ") VALUES ("
                            ":account_id, CAST(:ingestion_run_id AS uuid), CAST(:source_raw_record_id AS uuid), :transaction_id, "
                            "CAST(:report_date_local AS date), :currency, :functional_currency, "
                            "CAST(:fx_rate AS numeric), :fx_source, :provisional, :diagnostic_code"
                            ") ON CONFLICT ON CONSTRAINT uq_event_fx_account_txn_ccy_pair DO UPDATE SET "
                            "report_date_local = EXCLUDED.report_date_local, "
                            "fx_rate = EXCLUDED.fx_rate, "
                            "fx_source = EXCLUDED.fx_source, "
                            "provisional = EXCLUDED.provisional, "
                            "diagnostic_code = EXCLUDED.diagnostic_code"
                        ),
                        normalized_fx_requests,
                    )

                if corp_action_requests_without_action_id:
                    connection.execute(
                        text(
                            "INSERT INTO event_corp_action ("
                            "account_id, instrument_id, conid, ingestion_run_id, source_raw_record_id, action_id, "
                            "transaction_id, reorg_code, report_date_local, description, requires_manual, provisional, manual_case_id"
                            ") VALUES ("
                            ":account_id, CAST(:instrument_id AS uuid), :conid, CAST(:ingestion_run_id AS uuid), "
                            "CAST(:source_raw_record_id AS uuid), :action_id, :transaction_id, :reorg_code, "
                            "CAST(:report_date_local AS date), :description, :requires_manual, :provisional, "
                            "CAST(:manual_case_id AS uuid)"
                            ") ON CONFLICT ON CONSTRAINT uq_event_corp_action_fallback DO UPDATE SET "
                            "requires_manual = true, "
                            "provisional = true, "
                            "description = COALESCE(EXCLUDED.description, event_corp_action.description), "
                            "manual_case_id = COALESCE(event_corp_action.manual_case_id, EXCLUDED.manual_case_id)"
                        ),
                        corp_action_requests_without_action_id,
                    )

                from app.db.corporate_action_accounting import CorporateActionAccountingRevision

                changed_accounts = sorted({
                    row['account_id'] for row in normalized_trade_requests + normalized_cashflow_requests
                    + normalized_fx_requests + normalized_corp_action_requests
                })
                with CorporateActionAccountingRevision(connection).canonical_revision(normalized_corp_action_requests, changed_accounts):
                    if corp_action_requests_with_action_id:
                        connection.execute(
                            text(
                                "INSERT INTO event_corp_action ("
                                "account_id, instrument_id, conid, ingestion_run_id, source_raw_record_id, action_id, "
                                "transaction_id, reorg_code, report_date_local, description, requires_manual, provisional, manual_case_id"
                                ") VALUES ("
                                ":account_id, CAST(:instrument_id AS uuid), :conid, CAST(:ingestion_run_id AS uuid), "
                                "CAST(:source_raw_record_id AS uuid), :action_id, :transaction_id, :reorg_code, "
                                "CAST(:report_date_local AS date), :description, :requires_manual, :provisional, "
                                "CAST(:manual_case_id AS uuid)"
                                ") ON CONFLICT ON CONSTRAINT uq_event_corp_action_account_action DO UPDATE SET "
                                "source_raw_record_id = EXCLUDED.source_raw_record_id, "
                                "ingestion_run_id = EXCLUDED.ingestion_run_id, "
                                "conid = EXCLUDED.conid, "
                                "instrument_id = COALESCE(EXCLUDED.instrument_id, event_corp_action.instrument_id), "
                                "transaction_id = COALESCE(EXCLUDED.transaction_id, event_corp_action.transaction_id), "
                                "reorg_code = EXCLUDED.reorg_code, "
                                "report_date_local = EXCLUDED.report_date_local, "
                                "description = COALESCE(EXCLUDED.description, event_corp_action.description), "
                                "requires_manual = EXCLUDED.requires_manual, "
                                "provisional = EXCLUDED.provisional, "
                                "manual_case_id = COALESCE(EXCLUDED.manual_case_id, event_corp_action.manual_case_id) "
                                # Equivalent source copies must not count as an accounting
                                # mutation merely because their raw/run identifiers differ.
                                "WHERE EXCLUDED.reorg_code IN ('IC','SPINOFF') OR (event_corp_action.conid, event_corp_action.instrument_id, "
                                "event_corp_action.transaction_id, event_corp_action.reorg_code, "
                                "event_corp_action.report_date_local, event_corp_action.description, "
                                "event_corp_action.requires_manual, event_corp_action.provisional, event_corp_action.manual_case_id, "
                                "(SELECT source_payload FROM raw_record WHERE raw_record_id=event_corp_action.source_raw_record_id)) "
                                "IS DISTINCT FROM (EXCLUDED.conid, COALESCE(EXCLUDED.instrument_id, event_corp_action.instrument_id), "
                                "COALESCE(EXCLUDED.transaction_id, event_corp_action.transaction_id), EXCLUDED.reorg_code, "
                                "EXCLUDED.report_date_local, COALESCE(EXCLUDED.description, event_corp_action.description), "
                                "EXCLUDED.requires_manual, EXCLUDED.provisional, "
                                "COALESCE(EXCLUDED.manual_case_id, event_corp_action.manual_case_id), "
                                "(SELECT source_payload FROM raw_record WHERE raw_record_id=EXCLUDED.source_raw_record_id))"
                            ),
                            corp_action_requests_with_action_id,
                        )

        except SQLAlchemyError as error:
            raise RuntimeError("canonical bulk upsert failed") from error

    def _db_canonical_validate_instrument_request(self, request: CanonicalInstrumentUpsertRequest) -> CanonicalInstrumentUpsertRequest:
        """Validate canonical instrument upsert request values.

        Args:
            request: Canonical instrument upsert request.

        Returns:
            CanonicalInstrumentUpsertRequest: Normalized request payload.

        Raises:
            ValueError: Raised when request is invalid.
        """

        if request is None:
            raise ValueError("request must not be None")

        return CanonicalInstrumentUpsertRequest(
            account_id=self._db_canonical_validate_non_empty_text(request.account_id, "request.account_id"),
            conid=self._db_canonical_validate_non_empty_text(request.conid, "request.conid"),
            symbol=self._db_canonical_validate_non_empty_text(request.symbol, "request.symbol"),
            local_symbol=self._db_canonical_validate_optional_text(request.local_symbol),
            isin=self._db_canonical_validate_optional_text(request.isin),
            cusip=self._db_canonical_validate_optional_text(request.cusip),
            figi=self._db_canonical_validate_optional_text(request.figi),
            asset_category=self._db_canonical_validate_non_empty_text(request.asset_category, "request.asset_category"),
            currency=self._db_canonical_validate_non_empty_text(request.currency, "request.currency"),
            description=self._db_canonical_validate_optional_text(request.description),
            statement_date=request.statement_date,
        )

    def _db_canonical_read_raw_rows(
        self,
        query_template: str,
        parameters: dict[str, Any],
    ) -> list[RawRecordForCanonicalMapping]:
        """Read raw rows using one deterministic query shape.

        Args:
            query_template: Fixed SQL query template.
            parameters: Bound query parameters.

        Returns:
            list[RawRecordForCanonicalMapping]: Deterministically ordered raw rows.

        Raises:
            RuntimeError: Raised when read operation fails.
        """

        try:
            with db_connection_scope(self._engine) as connection:
                rows = connection.execute(
                    text(query_template),
                    parameters,
                ).mappings().all()
        except SQLAlchemyError as error:
            raise RuntimeError("canonical raw row read failed") from error

        return [
            RawRecordForCanonicalMapping(
                raw_record_id=row["raw_record_id"],
                ingestion_run_id=row["ingestion_run_id"],
                account_id=row["account_id"],
                period_key=row["period_key"],
                flex_query_id=row["flex_query_id"],
                report_date_local=row["report_date_local"],
                section_name=row["section_name"],
                source_row_ref=row["source_row_ref"],
                source_payload=dict(row["source_payload"]),
                was_delivery=bool(row.get("was_delivery")),
            )
            for row in rows
        ]

    def _db_canonical_validate_trade_request(self, request: CanonicalTradeFillUpsertRequest) -> dict[str, Any]:
        """Validate canonical trade upsert request values.

        Args:
            request: Canonical trade upsert request.

        Returns:
            dict[str, Any]: SQL-ready request parameters.

        Raises:
            ValueError: Raised when request is invalid.
        """

        if request is None:
            raise ValueError("request must not be None")

        return {
            "account_id": self._db_canonical_validate_non_empty_text(request.account_id, "request.account_id"),
            "instrument_id": self._db_canonical_validate_uuid_text(request.instrument_id, "request.instrument_id"),
            "ingestion_run_id": self._db_canonical_validate_uuid_text(request.ingestion_run_id, "request.ingestion_run_id"),
            "source_raw_record_id": self._db_canonical_validate_uuid_text(
                request.source_raw_record_id,
                "request.source_raw_record_id",
            ),
            "ib_exec_id": self._db_canonical_validate_non_empty_text(request.ib_exec_id, "request.ib_exec_id"),
            "metadata_source_raw_record_id": self._db_canonical_validate_optional_uuid_text(
                request.metadata_source_raw_record_id,
            ),
            "transaction_id": self._db_canonical_validate_optional_text(request.transaction_id),
            "trade_timestamp_utc": self._db_canonical_validate_non_empty_text(
                request.trade_timestamp_utc,
                "request.trade_timestamp_utc",
            ),
            "report_date_local": self._db_canonical_validate_non_empty_text(
                request.report_date_local,
                "request.report_date_local",
            ),
            "side": self._db_canonical_validate_non_empty_text(request.side, "request.side"),
            "quantity": self._db_canonical_validate_non_empty_text(request.quantity, "request.quantity"),
            "price": self._db_canonical_validate_non_empty_text(request.price, "request.price"),
            "cost": request.cost,
            "commission": request.commission,
            "fees": request.fees,
            "realized_pnl": request.realized_pnl,
            "net_cash": request.net_cash,
            "net_cash_in_base": request.net_cash_in_base,
            "fx_rate_to_base": request.fx_rate_to_base,
            "currency": self._db_canonical_validate_non_empty_text(request.currency, "request.currency"),
            "functional_currency": self._db_canonical_validate_non_empty_text(
                request.functional_currency,
                "request.functional_currency",
            ),
        }

    def _db_canonical_validate_cashflow_request(self, request: CanonicalCashflowUpsertRequest) -> dict[str, Any]:
        """Validate canonical cashflow upsert request values.

        Args:
            request: Canonical cashflow upsert request.

        Returns:
            dict[str, Any]: SQL-ready request parameters.

        Raises:
            ValueError: Raised when request is invalid.
        """

        if request is None:
            raise ValueError("request must not be None")

        return {
            "account_id": self._db_canonical_validate_non_empty_text(request.account_id, "request.account_id"),
            "instrument_id": self._db_canonical_validate_optional_uuid_text(request.instrument_id),
            "ingestion_run_id": self._db_canonical_validate_uuid_text(request.ingestion_run_id, "request.ingestion_run_id"),
            "source_raw_record_id": self._db_canonical_validate_uuid_text(
                request.source_raw_record_id,
                "request.source_raw_record_id",
            ),
            "transaction_id": self._db_canonical_validate_non_empty_text(request.transaction_id, "request.transaction_id"),
            "cash_action": self._db_canonical_validate_non_empty_text(request.cash_action, "request.cash_action"),
            "report_date_local": self._db_canonical_validate_non_empty_text(
                request.report_date_local,
                "request.report_date_local",
            ),
            "effective_at_utc": request.effective_at_utc,
            "amount": self._db_canonical_validate_non_empty_text(request.amount, "request.amount"),
            "amount_in_base": request.amount_in_base,
            "currency": self._db_canonical_validate_non_empty_text(request.currency, "request.currency"),
            "functional_currency": self._db_canonical_validate_non_empty_text(
                request.functional_currency,
                "request.functional_currency",
            ),
            "withholding_tax": request.withholding_tax,
            "fees": request.fees,
        }

    def _db_canonical_validate_fx_request(self, request: CanonicalFxUpsertRequest) -> dict[str, Any]:
        """Validate canonical FX upsert request values.

        Args:
            request: Canonical FX upsert request.

        Returns:
            dict[str, Any]: SQL-ready request parameters.

        Raises:
            ValueError: Raised when request is invalid.
        """

        if request is None:
            raise ValueError("request must not be None")

        return {
            "account_id": self._db_canonical_validate_non_empty_text(request.account_id, "request.account_id"),
            "ingestion_run_id": self._db_canonical_validate_uuid_text(request.ingestion_run_id, "request.ingestion_run_id"),
            "source_raw_record_id": self._db_canonical_validate_uuid_text(
                request.source_raw_record_id,
                "request.source_raw_record_id",
            ),
            "transaction_id": self._db_canonical_validate_non_empty_text(request.transaction_id, "request.transaction_id"),
            "report_date_local": self._db_canonical_validate_non_empty_text(
                request.report_date_local,
                "request.report_date_local",
            ),
            "currency": self._db_canonical_validate_non_empty_text(request.currency, "request.currency"),
            "functional_currency": self._db_canonical_validate_non_empty_text(
                request.functional_currency,
                "request.functional_currency",
            ),
            "fx_rate": request.fx_rate,
            "fx_source": self._db_canonical_validate_non_empty_text(request.fx_source, "request.fx_source"),
            "provisional": request.provisional,
            "diagnostic_code": self._db_canonical_validate_optional_text(request.diagnostic_code),
        }

    def _db_canonical_validate_corp_action_request(self, request: CanonicalCorpActionUpsertRequest) -> dict[str, Any]:
        """Validate canonical corporate-action upsert request values.

        Args:
            request: Canonical corporate-action upsert request.

        Returns:
            dict[str, Any]: SQL-ready request parameters.

        Raises:
            ValueError: Raised when request is invalid.
        """

        if request is None:
            raise ValueError("request must not be None")

        return {
            "account_id": self._db_canonical_validate_non_empty_text(request.account_id, "request.account_id"),
            "instrument_id": self._db_canonical_validate_optional_uuid_text(request.instrument_id),
            "conid": self._db_canonical_validate_non_empty_text(request.conid, "request.conid"),
            "ingestion_run_id": self._db_canonical_validate_uuid_text(request.ingestion_run_id, "request.ingestion_run_id"),
            "source_raw_record_id": self._db_canonical_validate_uuid_text(
                request.source_raw_record_id,
                "request.source_raw_record_id",
            ),
            "action_id": self._db_canonical_validate_optional_text(request.action_id),
            "transaction_id": self._db_canonical_validate_optional_text(request.transaction_id),
            "reorg_code": self._db_canonical_validate_non_empty_text(request.reorg_code, "request.reorg_code"),
            "report_date_local": self._db_canonical_validate_non_empty_text(
                request.report_date_local,
                "request.report_date_local",
            ),
            "description": self._db_canonical_validate_optional_text(request.description),
            "requires_manual": request.requires_manual,
            "provisional": request.provisional,
            "manual_case_id": self._db_canonical_validate_optional_uuid_text(request.manual_case_id),
        }

    def _db_canonical_validate_non_empty_text(self, value: str, field_name: str) -> str:
        """Validate non-empty text values.

        Args:
            value: Input text value.
            field_name: Field name for deterministic error text.

        Returns:
            str: Normalized text value.

        Raises:
            ValueError: Raised when value is invalid.
        """

        if not isinstance(value, str):
            raise ValueError(f"{field_name} must be a string")

        normalized_value = value.strip()
        if not normalized_value:
            raise ValueError(f"{field_name} must not be blank")

        return normalized_value

    def _db_canonical_validate_optional_text(self, value: str | None) -> str | None:
        """Validate optional text values.

        Args:
            value: Optional input text.

        Returns:
            str | None: Normalized text or None.

        Raises:
            ValueError: Raised when text value type is invalid.
        """

        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("optional text value must be a string when provided")

        normalized_value = value.strip()
        if not normalized_value:
            return None

        return normalized_value

    def _db_canonical_validate_uuid_text(self, value: str, field_name: str) -> str:
        """Validate UUID text values.

        Args:
            value: UUID text input.
            field_name: Field name for deterministic error text.

        Returns:
            str: Normalized UUID text.

        Raises:
            ValueError: Raised when UUID text is invalid.
        """

        normalized_value = self._db_canonical_validate_non_empty_text(value, field_name)
        try:
            parsed_uuid = UUID(normalized_value)
        except ValueError as error:
            raise ValueError(f"{field_name} must be a valid UUID string") from error
        return str(parsed_uuid)

    def _db_canonical_validate_optional_uuid_text(self, value: str | None) -> str | None:
        """Validate optional UUID text values.

        Args:
            value: Optional UUID text.

        Returns:
            str | None: Normalized UUID text or None.

        Raises:
            ValueError: Raised when UUID text is invalid.
        """

        normalized_value = self._db_canonical_validate_optional_text(value)
        if normalized_value is None:
            return None
        try:
            parsed_uuid = UUID(normalized_value)
        except ValueError as error:
            raise ValueError("optional UUID value must be a valid UUID string") from error
        return str(parsed_uuid)


__all__ = [
    "CanonicalTradeFillUpsertRequest",
    "CanonicalCashflowUpsertRequest",
    "CanonicalFxUpsertRequest",
    "CanonicalCorpActionUpsertRequest",
    "SQLAlchemyCanonicalPersistenceService",
]
