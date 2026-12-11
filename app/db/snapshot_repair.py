"""Refresh previously published P&L with its original statement valuations."""

from sqlalchemy import Connection, text

from app.db.ledger_snapshot import SQLAlchemyLedgerSnapshotService
from app.ledger import StockLedgerSnapshotService


def repair_changed_snapshots(connection: Connection, *, legacy_fx: bool = False) -> None:
    """Recompute projections invalidated by this publication, including later dates."""
    # The mutation triggers ignore provenance-only updates. A corrected cashflow
    # can move to a different date or instrument, invalidating both old and new values.
    rows = connection.execute(text("""
        WITH changes AS MATERIALIZED (
            SELECT instrument_id, report_date_local AS since, updated_at_utc AS changed
            FROM event_trade_fill WHERE xmin=pg_current_xact_id_if_assigned()::xid
            UNION ALL
            SELECT instrument_id, CASE WHEN is_correction THEN '-infinity'::date ELSE report_date_local END,
                   updated_at_utc FROM event_cashflow WHERE xmin=pg_current_xact_id_if_assigned()::xid
            UNION ALL
            SELECT instrument_id, '-infinity'::date, cashflow_reassigned_at_utc
            FROM instrument WHERE xmin=pg_current_xact_id_if_assigned()::xid
        ), affected AS (
            SELECT p.account_id, p.report_date_local, p.currency, p.ingestion_run_id, p.instrument_id
            FROM pnl_snapshot_daily p WHERE NOT EXISTS (
                SELECT FROM event_corp_action pending WHERE pending.instrument_id=p.instrument_id
                AND pending.requires_manual AND pending.report_date_local<=p.report_date_local
            ) AND (EXISTS (
                SELECT FROM changes c WHERE c.instrument_id=p.instrument_id AND c.since<=p.report_date_local
                AND c.changed>=transaction_timestamp() AND c.changed>p.calculated_at_utc
            ) OR (:legacy_fx AND (p.fx_source LIKE '%FX_RATE_MISSING_ALL_SOURCES%' OR EXISTS (
                SELECT FROM event_cashflow cash WHERE cash.instrument_id=p.instrument_id
                AND cash.currency<>p.currency AND cash.report_date_local<=p.report_date_local
            ))) OR EXISTS (
                SELECT FROM jsonb_array_elements(p.fx_dependencies) d
                WHERE EXISTS (SELECT FROM event_fx f WHERE f.account_id=p.account_id
                    AND f.xmin=pg_current_xact_id_if_assigned()::xid AND f.currency=d->>'currency'
                    AND f.functional_currency=d->>'functional_currency' AND f.report_date_local<=(d->>'date')::date)
                AND (d->>'rate')::numeric IS DISTINCT FROM (
                    SELECT fx_rate FROM event_fx f WHERE f.account_id=p.account_id AND f.currency=d->>'currency'
                    AND f.functional_currency=d->>'functional_currency' AND f.report_date_local<=(d->>'date')::date
                    AND f.fx_rate>0 ORDER BY report_date_local DESC, ingestion_run_id DESC, source_raw_record_id DESC LIMIT 1
                )
            ))
        ), imported AS (
            SELECT p.account_id, p.instrument_id, min(p.report_date_local) AS first_day
            FROM pnl_snapshot_daily p WHERE p.xmin=pg_current_xact_id_if_assigned()::xid
            AND p.created_at_utc>=transaction_timestamp()
            AND EXISTS (SELECT FROM changes c WHERE c.instrument_id=p.instrument_id AND c.since<=p.report_date_local
                        AND c.changed>=transaction_timestamp())
            GROUP BY p.account_id, p.instrument_id
        ), published_days AS (
            SELECT DISTINCT ON (account_id, report_date_local)
                account_id, report_date_local, currency, ingestion_run_id
            FROM pnl_snapshot_daily WHERE account_id IN (SELECT account_id FROM imported)
            ORDER BY account_id, report_date_local, calculated_at_utc DESC NULLS LAST, ingestion_run_id DESC
        ), targets AS (
            SELECT * FROM affected
            UNION ALL
            -- A late first execution may have no row at all on a later statement.
            SELECT d.*, i.instrument_id FROM imported i JOIN published_days d USING (account_id)
            WHERE d.report_date_local>i.first_day AND NOT EXISTS (
                SELECT FROM pnl_snapshot_daily s WHERE s.instrument_id=i.instrument_id
                AND s.report_date_local=d.report_date_local
            )
        )
        SELECT p.account_id, p.report_date_local, p.currency, p.ingestion_run_id,
               array_agg(i.conid) AS conids, array_agg(i.instrument_id::text) AS ids
        FROM targets p JOIN instrument i USING (instrument_id)
        GROUP BY p.account_id, p.report_date_local, p.currency, p.ingestion_run_id
        ORDER BY p.report_date_local
    """), {"legacy_fx": legacy_fx}).mappings().all()
    ledger = StockLedgerSnapshotService(SQLAlchemyLedgerSnapshotService(connection.engine, connection=connection))
    for row in rows:
        ledger.ledger_snapshot_build_and_persist(
            account_id=row["account_id"], report_date_local=str(row["report_date_local"]),
            functional_currency=row["currency"],
            ingestion_run_id=str(row["ingestion_run_id"]) if row["ingestion_run_id"] else None,
            affected_conids=frozenset(row["conids"]), affected_currencies=frozenset(),
            snapshot_instrument_ids=frozenset(row["ids"]),
        )
