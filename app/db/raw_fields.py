"""SQL expressions for fields from persisted Flex rows."""


def db_raw_numeric(field: str, alias: str = "raw") -> str:
    """Read a nullable numeric field from a Flex row using broker null and grouping conventions."""
    return (
        f"CASE WHEN BTRIM(COALESCE({alias}.source_payload->>'{field}', '')) "
        "IN ('', '-', '--', 'N/A') THEN NULL ELSE "
        f"REPLACE(BTRIM({alias}.source_payload->>'{field}'), ',', '')::numeric END"
    )


def db_trade_is_delivery(alias: str) -> str:
    """Identify a physical assignment or exercise reported on a BookTrade row."""
    return (f"({alias}.source_payload->>'transactionType'='BookTrade' AND "
            f"{alias}.source_payload->>'notes' ~ '(^|[;,[:space:]])(A|Ex)($|[;,[:space:]])')")


def db_cash_transaction_rate() -> str:
    """Read the positive FX rate on a CashTransaction, if supplied."""
    rate = "REPLACE(BTRIM(raw.source_payload->>'fxRateToBase'), ',', '')"
    return f"CASE WHEN {rate} ~ '^[+]?[0-9]+([.][0-9]+)?$' THEN NULLIF({rate}::numeric, 0) END"


def db_cash_conversion_rate(base: str) -> str:
    """Match ledger conversion precedence for an event_cashflow and its raw row."""
    return (
        f"CASE WHEN event.currency={base} THEN 1::numeric ELSE COALESCE("
        f"CASE WHEN event.functional_currency={base} THEN {db_cash_transaction_rate()} END, "
        "(SELECT fx.fx_rate FROM event_fx fx WHERE fx.account_id=event.account_id "
        f"AND fx.currency=event.currency AND fx.functional_currency={base} "
        "AND fx.report_date_local<=event.report_date_local AND fx.fx_rate>0 "
        "ORDER BY fx.report_date_local DESC, fx.ingestion_run_id DESC, fx.source_raw_record_id DESC LIMIT 1)) END"
    )
