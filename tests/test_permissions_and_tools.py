"""Tests for tool registry, permission enforcement, FLS, and read-only CRM queries."""

import pytest

import app as crm_app
from ai.config import get_ai_config
from ai.permissions import PermissionDeniedError, build_user_context
from ai.schemas import SchemaValidationError
from ai.tools import build_default_registry
from ai.tools.registry import UnknownToolError


def _ctx(mock_db, user_id):
    user = mock_db.app_users.find_one({"id": user_id})
    return build_user_context(mock_db, user)


def test_unknown_tool_and_invalid_arguments_rejected(mock_db):
    registry = build_default_registry()
    admin_ctx = _ctx(mock_db, 1)

    with pytest.raises(UnknownToolError):
        registry.execute(tool_name="drop_database", arguments={}, db=mock_db, user_ctx=admin_ctx)

    with pytest.raises(SchemaValidationError):
        registry.execute(
            tool_name="search_customers",
            arguments={"unexpected_arg": "test"},
            db=mock_db,
            user_ctx=admin_ctx,
        )

    with pytest.raises(SchemaValidationError):
        registry.execute(
            tool_name="get_finance_summary",
            arguments={"start_date": "12/08/2026"},
            db=mock_db,
            user_ctx=admin_ctx,
        )

    with pytest.raises(SchemaValidationError):
        registry.execute(
            tool_name="get_at_risk_opportunities",
            arguments={"stale_days": 9999},
            db=mock_db,
            user_ctx=admin_ctx,
        )


def test_module_permission_restrictions(mock_db):
    registry = build_default_registry()
    sales_ctx = _ctx(mock_db, 2)
    finance_ctx = _ctx(mock_db, 3)

    # Sales user cannot query finance, treasury, or org-wide HR
    with pytest.raises(PermissionDeniedError):
        registry.execute(tool_name="get_finance_summary", arguments={}, db=mock_db, user_ctx=sales_ctx)
    with pytest.raises(PermissionDeniedError):
        registry.execute(tool_name="get_treasury_overview", arguments={}, db=mock_db, user_ctx=sales_ctx)
    with pytest.raises(PermissionDeniedError):
        registry.execute(tool_name="get_hr_overview", arguments={}, db=mock_db, user_ctx=sales_ctx)

    # Finance user can query finance, but NOT treasury or org HR
    res = registry.execute(tool_name="get_finance_summary", arguments={}, db=mock_db, user_ctx=finance_ctx)
    assert res["module"] == "finance"
    with pytest.raises(PermissionDeniedError):
        registry.execute(tool_name="get_payables_summary", arguments={}, db=mock_db, user_ctx=finance_ctx)
    with pytest.raises(PermissionDeniedError):
        registry.execute(tool_name="get_employee_summary", arguments={}, db=mock_db, user_ctx=finance_ctx)


def test_hr_self_service_isolation_and_pii_redaction(mock_db):
    registry = build_default_registry()
    emp_ctx = _ctx(mock_db, 4)  # Priya Sharma (EMP-0001)
    admin_ctx = _ctx(mock_db, 1)

    # Self-service employee can read ONLY her own details and payroll
    own_emp = registry.execute(tool_name="get_employee_details", arguments={}, db=mock_db, user_ctx=emp_ctx)
    assert own_emp["data"]["found"] is True
    assert own_emp["data"]["employee"]["employee_id"] == "EMP-0001"
    assert "pan" not in own_emp["data"]["employee"]
    assert "id_proof" not in own_emp["data"]["employee"]
    assert "bank_details" not in own_emp["data"]["employee"]

    own_payroll = registry.execute(tool_name="get_payroll_summary", arguments={}, db=mock_db, user_ctx=emp_ctx)
    assert own_payroll["data"]["scope"] == "self_only"
    assert own_payroll["data"]["total_records"] == 1
    assert own_payroll["data"]["records"][0]["employee_id"] == "EMP-0001"

    # Self-service employee CANNOT query another employee
    with pytest.raises(PermissionDeniedError):
        registry.execute(
            tool_name="get_employee_details",
            arguments={"employee_id": "EMP-0002"},
            db=mock_db,
            user_ctx=emp_ctx,
        )
    with pytest.raises(PermissionDeniedError):
        registry.execute(
            tool_name="get_employee_details",
            arguments={"name": "Vikram"},
            db=mock_db,
            user_ctx=emp_ctx,
        )

    # Admin gets org-wide HR, still with sensitive PII stripped
    all_emps = registry.execute(tool_name="get_employee_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)
    assert all_emps["data"]["total_matching"] == 2
    for emp in all_emps["data"]["employees"]:
        assert "pan" not in emp
        assert "id_proof" not in emp
        assert "bank_details" not in emp


def test_field_level_security_hides_restricted_customer_fields(mock_db):
    registry = build_default_registry()
    sales_ctx = _ctx(mock_db, 2)
    admin_ctx = _ctx(mock_db, 1)

    sales_res = registry.execute(
        tool_name="search_customers",
        arguments={"query": "Acme"},
        db=mock_db,
        user_ctx=sales_ctx,
    )
    assert "notes" not in sales_res["data"]["customers"][0]

    admin_res = registry.execute(
        tool_name="search_customers",
        arguments={"query": "Acme"},
        db=mock_db,
        user_ctx=admin_ctx,
    )
    assert "notes" in admin_res["data"]["customers"][0]


def test_treasury_tools_are_read_only_and_reconciled(mock_db):
    registry = build_default_registry()
    admin_ctx = _ctx(mock_db, 1)

    before_rev_count = mock_db.treasury_revenue.count_documents({})
    before_payout_count = mock_db.treasury_payouts.count_documents({})

    overview = registry.execute(tool_name="get_treasury_overview", arguments={}, db=mock_db, user_ctx=admin_ctx)
    banks = registry.execute(tool_name="get_bank_account_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)
    payables = registry.execute(tool_name="get_payables_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)
    loans = registry.execute(tool_name="get_loan_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)

    # Must NOT have deleted or modified unsettled revenue/payouts
    assert mock_db.treasury_revenue.count_documents({}) == before_rev_count
    assert mock_db.treasury_payouts.count_documents({}) == before_payout_count

    # Reserve only counts settled revenue (id=1: 40000), ignoring unsettled revenue (id=2: 50000)
    assert overview["data"]["reserve_available"] == 40000.0
    assert overview["data"]["stakeholder_pending"] == 30000.0
    assert overview["data"]["pending_payables_amount"] == 45000.0

    # Bank account number must be masked & balance = 100000 + 80000 - 30000 = 150000
    acc = banks["data"]["bank_accounts"][0]
    assert acc["account_number"] == "••••9876"
    assert acc["current_balance"] == 150000.0

    assert payables["data"]["stats"]["pending_payments"] == 45000.0
    assert loans["data"]["stats"]["outstanding_loan_balance"] == 450000.0


def test_finance_calculations_match_existing_dashboard_and_gl(mock_db, monkeypatch):
    registry = build_default_registry()
    admin_ctx = _ctx(mock_db, 1)
    monkeypatch.setattr(crm_app, "get_db", lambda: mock_db)
    monkeypatch.setattr(crm_app, "get_current_user", lambda: mock_db.app_users.find_one({"id": 1}))

    fin_ai = registry.execute(tool_name="get_finance_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)
    gl_ai = registry.execute(tool_name="get_general_ledger_summary", arguments={}, db=mock_db, user_ctx=admin_ctx)

    with crm_app.app.test_request_context("/api/finance"):
        # Mock session user_id for require_finance_access
        from flask import session
        session["user_id"] = 1
        dash_resp = crm_app.api_finance_dashboard().get_json()
        gl_resp = crm_app.api_gl_report().get_json()

    assert fin_ai["data"]["metrics"]["total_revenue_inr"] == round(dash_resp["metrics"]["total_revenue_inr"], 2)
    assert fin_ai["data"]["metrics"]["total_expenses_inr"] == round(dash_resp["metrics"]["total_expenses_inr"], 2)
    assert fin_ai["data"]["metrics"]["net_profit_inr"] == round(dash_resp["metrics"]["net_profit_inr"], 2)
    assert gl_ai["data"]["total_credits_usd"] == round(gl_resp["total_credits"], 2)
    assert gl_ai["data"]["total_debits_usd"] == round(gl_resp["total_debits"], 2)
    assert gl_ai["data"]["closing_balance_usd"] == round(gl_resp["closing_balance"], 2)


def test_result_limit_and_empty_results(mock_db, monkeypatch):
    monkeypatch.setenv("AI_MAX_RESULT_RECORDS", "2")
    for idx in range(10, 16):
        mock_db.customers.insert_one({"id": idx, "company_name": f"TestCorp {idx}", "status": "Active"})

    registry = build_default_registry()
    admin_ctx = _ctx(mock_db, 1)
    res = registry.execute(
        tool_name="search_customers",
        arguments={"query": "TestCorp"},
        db=mock_db,
        user_ctx=admin_ctx,
        config=get_ai_config(),
    )
    assert res["data"]["returned_count"] == 2
    assert res["data"]["total_matching"] == 6
    assert res["truncated"] is True

    empty = registry.execute(
        tool_name="search_customers",
        arguments={"query": "NoSuchCustomerXYZ"},
        db=mock_db,
        user_ctx=admin_ctx,
    )
    assert empty["data"]["total_matching"] == 0
    assert empty["data"]["customers"] == []


def test_cross_module_business_overview_respects_permissions(mock_db):
    registry = build_default_registry()
    sales_ctx = _ctx(mock_db, 2)
    admin_ctx = _ctx(mock_db, 1)

    sales_ov = registry.execute(tool_name="get_business_overview", arguments={}, db=mock_db, user_ctx=sales_ctx)
    assert set(sales_ov["data"]["included_modules"]) == {"sales", "projects"}
    assert set(sales_ov["data"]["excluded_modules"]) == {"finance", "treasury", "hr"}

    admin_ov = registry.execute(tool_name="get_business_overview", arguments={}, db=mock_db, user_ctx=admin_ctx)
    assert set(admin_ov["data"]["included_modules"]) == {"sales", "projects", "finance", "treasury", "hr"}
