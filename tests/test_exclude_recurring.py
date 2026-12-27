"""Exclude transactions linked to recurring payments from stats reports."""

import sys

import pytest

from cli import main
from financial_categorizer.db_handler import DatabaseHandler
from financial_categorizer.stats import Stats


@pytest.fixture
def db(tmp_path):
    db = DatabaseHandler(str(tmp_path / "stats.db"))
    db.add_account("Joint", ownership_ratio=0.5)
    cur = db.get_cursor()
    cur.execute("INSERT INTO categories (name, category_type) VALUES ('Salary', 'income'), ('Food', 'expense')")
    cur.execute("""
        INSERT INTO recurring_payments (name, pattern, interval_type, start_date)
        VALUES ('Salary', 'Salary', 'monthly', '2026-01-01'),
               ('Meal plan', 'Meal plan', 'monthly', '2026-01-01')
    """)
    cur.executemany("""
        INSERT INTO transactions (date, account_id, category_id, description, amount, adjusted_amount, recurring_id)
        VALUES (?, 1, ?, ?, ?, ?, ?)
    """, [
        ("2026-01-25", 1, "Salary", 2000, 1000, 1),
        ("2026-01-26", 2, "Meal plan", -200, -100, 2),
        ("2026-01-27", 2, "Cafe", -30, -15, None),
        ("2026-02-25", 1, "Salary", 3000, 1500, 1),
        ("2026-02-26", 2, "Meal plan", -300, -150, 2),
        ("2026-02-27", 2, "Cafe", -50, -25, None),
    ])
    db.commit()
    yield db
    db.disconnect()


@pytest.mark.parametrize("command", [
    ["stats-summary"], ["stats-compare"], ["stats-top"],
    ["stats-category", "Food", "--month", "2026-02"], ["stats-trend", "Food"], ["stats-cashflow"],
])
def test_exclude_recurring_cli(db, command, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "cli.py", "--db", db.db_file, *command, "--period-type", "calendar",
        "--gross", "--exclude-recurring",
    ])
    main()
    output = capsys.readouterr().out
    assert "-50.00" in output
    assert "-350.00" not in output
    assert "3000.00" not in output


@pytest.mark.parametrize("period_type, month", [("calendar", "2026-02"), ("salary", "2026-03")])
def test_exclude_recurring_before_aggregation(db, period_type, month):
    stats = Stats(db)
    opts = {"period_type": period_type, "exclude_recurring": True}
    assert stats.monthly_summary(month, **opts) == [
        {"month": month, "total_income": 0, "total_expenses": -25, "net": -25}
    ]
    comparison = stats.compare(month, **opts)
    assert comparison["prev_net"] == -15
    assert comparison["net_delta"] == -10
    assert stats.cash_flow_summary(month, **opts)[0]["net"] == -25
    assert stats.category_total(2, month, **opts) == {"category_id": 2, "total": -25, "count": 1}
    assert stats.trend(2, **opts)[-1] == {"month": month, "total": -25, "count": 1}
    assert stats.top_spending(month, **opts) == [
        {"category_id": 2, "category_name": "Food", "month": month, "total": -25, "count": 1}
    ]
    # A subsequent unfiltered query still includes all transactions.
    assert stats.monthly_summary(month, period_type=period_type)[0]["net"] == 1325


def test_recurring_paydays_still_define_salary_periods(db):
    db.set_metadata("salary_period_mode", "salary")
    db.get_cursor().execute("""
        INSERT INTO transactions (date, account_id, category_id, description, amount, adjusted_amount)
        VALUES ('2026-02-01', 1, 2, 'Lunch', -20, -10)
    """)
    db.commit()
    stats = Stats(db)
    rows = stats.monthly_summary(period_type="salary", exclude_recurring=True)
    assert [(r["month"], r["net"]) for r in rows] == [("2026-01", -25), ("2026-02", -25)]


def test_recurring_only_period_and_transfer(db):
    cur = db.get_cursor()
    cur.execute("INSERT INTO categories (name, category_type) VALUES ('Savings', 'transfer')")
    cur.execute("""
        INSERT INTO transactions (date, account_id, category_id, description, amount, adjusted_amount, recurring_id)
        VALUES ('2026-03-02', 1, 3, 'Automatic transfer', -100, -50, 2)
    """)
    db.commit()
    stats = Stats(db)
    assert stats.cash_flow_summary("2026-03", "calendar")[0]["transfers"] == -50
    assert stats.cash_flow_summary("2026-03", "calendar", exclude_recurring=True) == []
    assert stats.monthly_summary("2026-03", exclude_recurring=True) == []
    assert stats.category_total(3, exclude_recurring=True)["count"] == 0
