"""Keep known market values independent of incomplete FX costs and repair Flex history."""

from collections import Counter
from datetime import datetime
import hashlib
import json

from alembic import op
import sqlalchemy as sa

revision = "20261211_21"
down_revision = "20261121_20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Flex history repair requires an online migration")
    op.add_column("pnl_snapshot_daily", sa.Column("market_value", sa.Numeric(24, 8)))
    for column in ("realized_pnl", "unrealized_pnl", "total_pnl"):
        op.alter_column("pnl_snapshot_daily", column, nullable=True)

    from app.db.snapshot_repair import repair_changed_snapshots

    connection = op.get_bind()
    _restore_raw_details(connection)
    _correct_trade_times(connection)
    repair_changed_snapshots(connection, legacy_fx=True)


def downgrade() -> None:
    for column in ("realized_pnl", "unrealized_pnl", "total_pnl"):
        op.alter_column("pnl_snapshot_daily", column, nullable=False)
    op.drop_column("pnl_snapshot_daily", "market_value")


def _correct_trade_times(connection: sa.Connection) -> None:
    from app.domain.flex_parsing import domain_flex_parse_timestamp_to_utc_iso, domain_flex_parse_trade_timestamp

    changes = []
    for trade_id, stored, raw in connection.execute(sa.text("""
        SELECT t.event_trade_fill_id, t.trade_timestamp_utc, r.source_payload->>'dateTime'
        FROM event_trade_fill t JOIN raw_record r ON r.raw_record_id=t.source_raw_record_id
        WHERE r.section_name='Trades' AND r.source_payload->>'dateTime' IS NOT NULL
    """)):
        old = domain_flex_parse_timestamp_to_utc_iso(raw)
        corrected = domain_flex_parse_trade_timestamp(raw)
        if old and corrected and old != corrected and stored == datetime.fromisoformat(old):
            changes.append({"id": trade_id, "corrected": datetime.fromisoformat(corrected)})
    if changes:
        connection.execute(sa.text(
            "UPDATE event_trade_fill SET trade_timestamp_utc=:corrected WHERE event_trade_fill_id=:id"
        ), changes)


def _restore_raw_details(connection: sa.Connection) -> None:
    from app.jobs.raw_extraction import job_raw_extract_payload_rows

    prefixes = ("Trades:Lot:", "ChangeInDividendAccruals:ChangeInDividendAccrual:")
    artifacts = connection.execute(sa.text("""
        SELECT DISTINCT a.raw_artifact_id, a.payload_sha256 FROM raw_artifact a
        JOIN ingestion_run run ON run.ingestion_run_id=COALESCE(a.completed_ingestion_run_id, a.ingestion_run_id)
        JOIN raw_record r ON r.raw_artifact_id=a.raw_artifact_id
        WHERE run.status='success' AND (r.source_row_ref LIKE 'Trades:Lot:%'
            OR r.source_row_ref LIKE 'ChangeInDividendAccruals:ChangeInDividendAccrual:%')
    """)).all()
    for artifact_id, digest in artifacts:
        params = {"id": artifact_id}
        payload = bytes(connection.execute(sa.text(
            "SELECT source_payload FROM raw_artifact WHERE raw_artifact_id=:id"
        ), params).scalar_one())
        if hashlib.sha256(payload).hexdigest() != digest:
            raise RuntimeError(f"Flex artifact checksum mismatch: {artifact_id}")
        existing = connection.execute(sa.text("""
            SELECT ingestion_run_id, section_name, source_row_ref, source_payload
            FROM raw_record WHERE raw_artifact_id=:id AND (source_row_ref LIKE 'Trades:Lot:%'
                OR source_row_ref LIKE 'ChangeInDividendAccruals:ChangeInDividendAccrual:%')
        """), params).all()
        owner, = {row.ingestion_run_id for row in existing}
        # Match exact references first. The retained legacy occurrence can have
        # a shorter reference than every occurrence produced by today's extractor.
        retained = {row.source_row_ref: row.source_payload for row in existing}
        unmatched = []
        for row in job_raw_extract_payload_rows(payload).rows:
            if not row.source_row_ref.startswith(prefixes):
                continue
            if retained.get(row.source_row_ref) == row.source_payload:
                del retained[row.source_row_ref]
            else:
                unmatched.append(row)
        counts = Counter((ref.split(':', 1)[0], json.dumps(data, sort_keys=True)) for ref, data in retained.items())
        inserts = []
        for row in unmatched:
            data = json.dumps(row.source_payload, sort_keys=True)
            key = row.section_name, data
            if counts[key]:
                counts[key] -= 1
            else:
                inserts.append({**params, "owner": owner, "section": row.section_name,
                                "ref": row.source_row_ref, "payload": data})
        if any(counts.values()):
            raise RuntimeError(f"Extracted rows disagree with Flex artifact: {artifact_id}")
        if inserts:
            connection.execute(sa.text("""
                INSERT INTO raw_record (raw_artifact_id, ingestion_run_id, account_id, period_key,
                    flex_query_id, payload_sha256, report_date_local, section_name, source_row_ref, source_payload)
                SELECT raw_artifact_id, :owner, account_id, period_key, flex_query_id, payload_sha256,
                       report_date_local, :section, :ref, CAST(:payload AS jsonb)
                FROM raw_artifact WHERE raw_artifact_id=:id
            """), inserts)
