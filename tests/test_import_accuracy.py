"""End-to-end regressions for corrected and incomplete broker evidence."""

import csv
from decimal import Decimal
import xml.etree.ElementTree as ET

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.api.routers.reports import api_create_reports_router
from app.config import AppSettings
from app.db import SQLAlchemyPortfolioService
from test_end_to_end_seeded import _ALEX_PAYLOAD, _SEEDED_PAYLOAD
from test_ingestion_integrity_regressions import _harness, _replay, database as _database


database = _database


def _report():
    root = ET.fromstring(_SEEDED_PAYLOAD)
    root.find('.//OpenPosition').set('multiplier', '1')
    return root


def _import(harness, root):
    job, adapter, *_ = harness
    adapter.payload_bytes = ET.tostring(root)
    return job.job_execute('ingestion_run').status


def test_signed_commission_adjustments_enter_costs_once(database):
    root = _report()
    row = root.find('.//CashTransaction')
    row.attrib.update(type='Commission Adjustments', amount='-0.15752', amountInBase='-0.15752')
    ET.SubElement(root.find('.//CashTransactions'), 'CashTransaction',
                  transactionID='999', type='Commission Adjustments', currency='USD', amount='0.05')
    assert _import(_harness(database), root) == 'success'
    portfolio = SQLAlchemyPortfolioService(database)
    summary = portfolio.db_report_portfolio_summary('INTEGRITY')
    assert Decimal(summary.total_costs_usd) == Decimal('1.10752')
    assert Decimal(summary.costs_outside_instrument_pnl_usd) == Decimal('-0.05')
    assert Decimal(summary.securities_commission_total_usd) == 1
    item, = portfolio.db_report_latest_pnl_by_instrument('INTEGRITY')
    assert Decimal(item.realized_pnl) == Decimal('-0.15752')


def test_backdated_dividend_correction_repairs_later_pnl(database):
    harness = _harness(database)
    root = _report()
    row = root.find('.//CashTransaction')
    row.attrib.update(type='Dividends', amount='10', amountInBase='10')
    for day, amount in [('20260821', '10'), ('20260822', '10'), ('20260821', '12')]:
        root.find('.//FlexStatement').set('reportDate', day)
        root.find('.//OpenPosition').attrib.update(reportDate=day, markPrice='120' if day == '20260822' else '110')
        row.attrib.update(amount=amount, amountInBase=amount)
        assert _import(harness, root) == 'success'
    portfolio = SQLAlchemyPortfolioService(database)
    item, = portfolio.db_report_latest_pnl_by_instrument('INTEGRITY')
    assert Decimal(item.realized_pnl) == 12
    assert Decimal(item.unrealized_pnl) == 39
    assert not item.provisional
    assert not portfolio.db_report_stock_history('INTEGRITY', item.instrument_id)['stale']


def _option_report(multiplier='100'):
    root = _report()
    trade = root.find('.//Trade')
    trade.attrib.update(assetCategory='OPT', tradePrice='2', quantity='1', multiplier=multiplier, taxes='0',
                        netCash=str(-2 * int(multiplier) - 1))
    root.find('.//OpenPosition').attrib.update(assetCategory='OPT', multiplier=multiplier, position='1',
                                              markPrice='2.2', positionValue=str(Decimal('2.2') * int(multiplier)))
    root.find('.//CashTransactions').clear()
    return root


@pytest.mark.parametrize('omitted', ['ibCommission', 'fees', 'taxes'])
def test_incomplete_option_charges_do_not_reject_valid_fills(database, omitted):
    root = _option_report()
    trade = root.find('.//Trade')
    trade.attrib.pop(omitted)
    if omitted != 'ibCommission':
        trade.set('netCash', '-202')
    harness = _harness(database)
    assert _import(harness, root) == 'success'
    root.find('.//OpenPosition').set('multiplier', '1')
    assert _import(harness, root) == 'failed'


def test_conflicting_option_multiplier_is_atomic(database):
    harness = _harness(database)
    root = _option_report()
    assert _import(harness, root) == 'success'
    root.find('.//Trade').set('multiplier', '1')
    assert _import(harness, root) == 'failed'
    item, = SQLAlchemyPortfolioService(database).db_report_latest_pnl_by_instrument('INTEGRITY')
    assert Decimal(item.cost_basis) == 201
    assert Decimal(item.unrealized_pnl) == 19


def test_adjusted_contract_validated_against_position_and_cash(database):
    harness = _harness(database)
    root = _option_report('10')
    root.find('.//OpenPosition').set('multiplier', '100')
    assert _import(harness, root) == 'failed'
    root.find('.//OpenPositions').clear()
    root.find('.//Trade').set('netCash', '-201')
    assert _import(harness, root) == 'failed'
    assert _import(harness, _option_report('10')) == 'success'


def test_booked_expiration_without_execution_detail(database):
    root = ET.fromstring(_ALEX_PAYLOAD)
    closing = root.findall('.//Trade')[1]
    closing.attrib.pop('levelOfDetail')
    closing.attrib.update(transactionType='BookTrade', ibExecID='', notes='Ep')
    assert _import(_harness(database), root) == 'success'
    items = SQLAlchemyPortfolioService(database).db_report_latest_pnl_by_instrument('INTEGRITY')
    option, = [item for item in items if item.symbol.startswith('ALEX ')]
    assert Decimal(option.realized_pnl) == 120
    assert not option.provisional


@pytest.mark.parametrize('rate,expected', [('1.1', 11), (None, 12)])
def test_cash_conversion_is_consistent(database, rate, expected):
    root = _report()
    row = root.find('.//CashTransaction')
    row.attrib.update(type='Dividends', currency='EUR', amount='10')
    row.attrib.pop('amountInBase')
    if rate:
        row.set('fxRateToBase', rate)
    ET.SubElement(root.find('.//ConversionRates'), 'ConversionRate',
                  fromCurrency='EUR', toCurrency='USD', reportDate='20260821', rate='1.2')
    assert _import(_harness(database), root) == 'success'
    portfolio = SQLAlchemyPortfolioService(database)
    summary = portfolio.db_report_portfolio_summary('INTEGRITY')
    assert Decimal(summary.gross_dividend_payments_usd) == expected
    item, = portfolio.db_report_latest_pnl_by_instrument('INTEGRITY')
    assert Decimal(item.realized_pnl) == expected
    assert not item.provisional


@pytest.mark.parametrize('position,expected_value', [('2', 275), ('3', 400)])
def test_missing_trade_fx_withholds_basis_and_pnl_but_keeps_market_value(database, position, expected_value):
    root = _report()
    trade = root.find('.//Trade')
    trade.set('currency', 'GBP')
    trade.attrib.pop('fxRateToBase')
    broker = root.find('.//OpenPosition')
    broker.attrib.update(currency='GBP', fxRateToBase='1.25', position=position)
    if position == '3':
        broker.attrib.update(costBasisMoney='300', fifoPnlUnrealized='20', positionValue='320')
    assert _import(_harness(database), root) == 'success'
    portfolio = SQLAlchemyPortfolioService(database)
    settings = AppSettings(_env_file=None, account_id='INTEGRITY', ibkr_flex_token='test', ibkr_flex_query_id='test')
    router = api_create_reports_router(settings, portfolio)
    app = FastAPI()
    app.include_router(router)
    record, = portfolio.db_report_latest_pnl_by_instrument('INTEGRITY')
    label = portfolio.db_label_create('FX', None)
    portfolio.db_instrument_label_assign(record.instrument_id, label.label_id)
    with TestClient(app) as client:
        latest = client.get('/reports/pnl/latest').json()
        group, = client.get('/reports/pnl/by-label').json()['items']
        assert group['total_pnl'] is group['unrealized_pnl'] is None
        exported, = csv.DictReader(client.get('/reports/pnl/by-instrument?format=csv').text.splitlines())
        assert exported['cost_basis'] == exported['total_pnl'] == ''
        diffs = client.get('/reports/reconciliation/diff').json()['items']
        unrealized, = [diff for diff in diffs if diff['metric'] == 'unrealized_pnl']
        assert not unrealized['within_tolerance']
        assert unrealized['provisional']
        assert not unrealized['economic_value'] and not unrealized['abs_diff']
    item, = latest['items']
    assert item['provisional']
    assert Decimal(item['last_day_value']) == expected_value
    for key in ('cost_basis', 'average_cost', 'total_cost', 'unrealized_pnl', 'total_pnl'):
        assert item[key] is None
    assert latest['totals_by_currency'][0]['total_pnl'] is None
    history = portfolio.db_report_stock_history('INTEGRITY', record.instrument_id)
    assert history['totals'][0]['total_pnl'] is None
    assert history['lots'][0]['cost_basis_remaining'] is None


def test_history_repair_is_repeatable_and_preserves_broker_evidence(database):
    root = _report()
    accruals = ET.SubElement(root.find('.//FlexStatement'), 'ChangeInDividendAccruals')
    for amount in ('1', '2', '2'):
        ET.SubElement(accruals, 'ChangeInDividendAccrual', transactionID='100', amount=amount)
        ET.SubElement(root.find('.//Trades'), 'Lot', transactionID='200', amount=amount)
    harness = _harness(database)
    assert _import(harness, root) == 'success'
    config = Config('alembic.ini')
    command.downgrade(config, '20261121_20')
    with database.begin() as conn:
        original = conn.scalar(text('SELECT source_payload FROM raw_artifact'))
        period = conn.scalar(text('SELECT period_key FROM raw_artifact'))
        conn.execute(text("UPDATE event_trade_fill SET trade_timestamp_utc='2026-08-21 12:00:00+00'"))
        conn.execute(text("UPDATE position_lot SET opened_at_utc='2026-08-21 12:00:00+00'"))
        conn.execute(text("DELETE FROM raw_record WHERE source_payload->>'amount'='2'"))
        conn.exec_driver_sql("UPDATE raw_record SET source_row_ref=split_part(source_row_ref, ':payload=', 1)")
    for attempt in range(2):
        command.upgrade(config, 'head')
        with database.connect() as conn:
            assert conn.scalar(text('SELECT source_payload FROM raw_artifact')) == original
            assert conn.scalar(text("SELECT count(*) FROM raw_record WHERE source_payload->>'amount'='2'")) == 4
            assert conn.scalar(text("SELECT trade_timestamp_utc FROM event_trade_fill")).isoformat() == '2026-08-21T16:00:00+00:00'
            assert conn.scalar(text('SELECT opened_at_utc FROM position_lot')).isoformat() == '2026-08-21T16:00:00+00:00'
            assert conn.scalar(text('SELECT total_pnl FROM pnl_snapshot_daily')) == 19
        if attempt == 0:
            command.downgrade(config, '20261121_20')
    assert _replay(harness, period).status == 'success'


@pytest.mark.parametrize('use_transaction_rate', [True, False])
def test_backdated_rate_change_revalues_cash_and_keeps_later_mark(database, use_transaction_rate):
    harness = _harness(database)
    root = _report()
    cash = root.find('.//CashTransaction')
    cash.attrib.pop('amountInBase')
    cash.attrib.update(type='Dividends', currency='EUR', amount='10')
    rate = ET.SubElement(root.find('.//ConversionRates'), 'ConversionRate',
                         fromCurrency='EUR', toCurrency='USD', reportDate='20260821', rate='1.1')
    for day, value in [('20260821', '1.1'), ('20260822', '1.1'), ('20260821', '1.3')]:
        root.find('.//FlexStatement').set('reportDate', day)
        root.find('.//OpenPosition').attrib.update(reportDate=day, markPrice='120' if day == '20260822' else '110')
        if use_transaction_rate:
            cash.set('fxRateToBase', value)
        else:
            rate.set('rate', value)
        assert _import(harness, root) == 'success'
    portfolio = SQLAlchemyPortfolioService(database)
    item, = portfolio.db_report_latest_pnl_by_instrument('INTEGRITY')
    assert Decimal(item.realized_pnl) == 13
    assert Decimal(item.unrealized_pnl) == 39
    assert not portfolio.db_report_stock_history('INTEGRITY', item.instrument_id)['stale']
    assert Decimal(portfolio.db_report_portfolio_summary('INTEGRITY').gross_dividend_payments_usd) == 13


def test_option_multiplier_cannot_change_on_overlap_without_cash_or_mark(database):
    harness = _harness(database)
    root = _option_report()
    root.find('.//Trade').attrib.pop('netCash')
    assert _import(harness, root) == 'success'
    root.find('.//OpenPositions').clear()
    root.find('.//Trade').set('multiplier', '1')
    assert _import(harness, root) == 'failed'


def test_late_closed_option_appears_in_later_totals(database):
    harness = _harness(database)
    assert _import(harness, _report()) == 'success'
    assert _import(harness, ET.fromstring(_ALEX_PAYLOAD)) == 'success'
    rows = SQLAlchemyPortfolioService(database).db_report_latest_pnl_by_instrument('INTEGRITY')
    assert {row.symbol: Decimal(row.realized_pnl) for row in rows} == {
        'SEED': 0, 'ALEX': 200, 'ALEX  260821P00010000': 120,
    }
