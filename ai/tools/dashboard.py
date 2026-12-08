"""Read-only cross-module CRM AI tools (strictly permission-gated per module)."""

import re
from typing import Any, Dict, List

from ai.permissions import AIUserContext, get_hidden_fields, sanitize_record, sanitize_records
from ai.tools.finance import get_finance_summary, get_overdue_invoices
from ai.tools.hr import get_hr_overview, get_pending_claims
from ai.tools.projects import get_delayed_projects, get_project_overview
from ai.tools.registry import ToolDefinition, ToolRegistry
from ai.tools.sales import get_at_risk_opportunities, get_sales_overview
from ai.tools.treasury import get_payables_summary, get_treasury_overview


def get_business_overview(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    """Combine high-level summaries across only the modules the user can access."""
    sales = get_sales_overview(db, user_ctx, {}, limit)
    projects = get_project_overview(db, user_ctx, {}, limit)

    overview: Dict[str, Any] = {
        "sales": sales["data"],
        "projects": projects["data"],
    }
    sources = list(sales["sources"]) + list(projects["sources"])
    ui_components: List[Dict[str, Any]] = [
        sales["ui_components"][0],
        sales["ui_components"][1],
        projects["ui_components"][1],
    ]
    excluded_modules: List[str] = []

    if user_ctx.has_finance_access:
        fin = get_finance_summary(db, user_ctx, {}, limit)
        overview["finance"] = fin["data"]
        sources.extend(fin["sources"])
        ui_components.append(fin["ui_components"][0])
    else:
        excluded_modules.append("finance")

    if user_ctx.has_treasury_access:
        trs = get_treasury_overview(db, user_ctx, {}, limit)
        overview["treasury"] = trs["data"]
        sources.extend(trs["sources"])
        ui_components.append(trs["ui_components"][0])
    else:
        excluded_modules.append("treasury")

    if user_ctx.can_view_all_hr:
        hr = get_hr_overview(db, user_ctx, {}, limit)
        overview["hr"] = hr["data"]
        sources.extend(hr["sources"])
    else:
        excluded_modules.append("hr")

    return {
        "module": "cross_module",
        "data": {
            "included_modules": list(overview.keys()),
            "excluded_modules": excluded_modules,
            "overview": overview,
        },
        "sources": sources,
        "ui_components": ui_components,
        "truncated": False,
    }


def get_pending_actions(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    """Gather pending approvals, at-risk deals, delayed projects, and authorized financial actions."""
    uid = user_ctx.user_id
    pending_claim_approvals = db.claim_approvals.count_documents({"linked_user_id": uid, "status": "Pending"})
    pending_payout_approvals = db.stakeholder_payout_approvals.count_documents({"linked_user_id": uid, "status": "Pending"})

    at_risk_opps = get_at_risk_opportunities(db, user_ctx, {"stale_days": 14, "days_ahead": 14}, limit)
    delayed_projs = get_delayed_projects(db, user_ctx, {}, limit)
    claims = get_pending_claims(db, user_ctx, {}, limit)

    actions: Dict[str, Any] = {
        "assigned_approvals": {
            "claim_approvals": pending_claim_approvals,
            "stakeholder_payout_approvals": pending_payout_approvals,
            "total": pending_claim_approvals + pending_payout_approvals,
        },
        "at_risk_opportunities_count": at_risk_opps["data"]["total_at_risk"],
        "delayed_projects_count": delayed_projs["data"]["total_delayed"],
        "open_expense_claims_count": claims["data"]["total_matching"],
    }
    sources = [
        {"module": "sales", "description": "At-risk opportunities", "record_count": at_risk_opps["data"]["total_at_risk"]},
        {"module": "projects", "description": "Delayed projects", "record_count": delayed_projs["data"]["total_delayed"]},
        {"module": "claims", "description": "Open expense claims", "record_count": claims["data"]["total_matching"]},
    ]
    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Assigned Approvals", "value": pending_claim_approvals + pending_payout_approvals, "tone": "blue"},
        {"type": "kpi", "title": "At-Risk Opportunities", "value": at_risk_opps["data"]["total_at_risk"], "tone": "amber"},
        {"type": "kpi", "title": "Delayed Projects", "value": delayed_projs["data"]["total_delayed"], "tone": "red" if delayed_projs["data"]["total_delayed"] else "green"},
    ]

    if user_ctx.has_finance_access:
        overdue = get_overdue_invoices(db, user_ctx, {}, limit)
        actions["overdue_invoices_count"] = overdue["data"]["total_overdue_count"]
        actions["overdue_invoices_by_currency"] = overdue["data"]["outstanding_by_currency"]
        sources.extend(overdue["sources"])
        ui.append({"type": "kpi", "title": "Overdue Invoices", "value": overdue["data"]["total_overdue_count"], "tone": "red" if overdue["data"]["total_overdue_count"] else "green"})

    if user_ctx.has_treasury_access:
        payables = get_payables_summary(db, user_ctx, {}, limit)
        actions["pending_payables_count"] = payables["data"]["pending_count"]
        actions["pending_payables_amount"] = payables["data"]["stats"]["pending_payments"]
        sources.extend(payables["sources"])

    return {
        "module": "cross_module",
        "data": actions,
        "sources": sources,
        "ui_components": ui,
        "truncated": False,
    }


def get_entity_relationships(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    """Retrieve connected CRM records around a customer or project within user permissions."""
    customer_id = args.get("customer_id")
    company_name = args.get("company_name")
    project_id = args.get("project_id")

    customer = None
    if customer_id is not None:
        customer = db.customers.find_one({"id": customer_id}, {"_id": 0})
    elif company_name:
        customer = db.customers.find_one(
            {"company_name": {"$regex": re.escape(company_name), "$options": "i"}}, {"_id": 0}
        )
    elif project_id is not None:
        proj = db.projects.find_one({"id": project_id}, {"_id": 0})
        if proj and proj.get("customer_id") is not None:
            customer = db.customers.find_one({"id": proj["customer_id"]}, {"_id": 0})

    if not customer:
        return {
            "module": "cross_module",
            "data": {"found": False, "relationships": None},
            "sources": [{"module": "sales", "description": "Customer relationship lookup", "record_count": 0}],
            "ui_components": [],
            "truncated": False,
        }

    cid = customer["id"]
    clean_customer = sanitize_record(customer, hidden_fields=get_hidden_fields(db, user_ctx, "customers"))
    opps = sanitize_records(
        db.opportunities.find({"customer_id": cid}, {"_id": 0}).sort("updated_at", -1).limit(limit),
        limit=limit,
        hidden_fields=get_hidden_fields(db, user_ctx, "opportunities"),
    )
    projs = sanitize_records(
        db.projects.find({"customer_id": cid}, {"_id": 0}).sort("updated_at", -1).limit(limit),
        limit=limit,
        hidden_fields=get_hidden_fields(db, user_ctx, "projects"),
    )

    result: Dict[str, Any] = {
        "found": True,
        "customer": clean_customer,
        "opportunities": opps,
        "projects": projs,
    }
    sources = [
        {"module": "sales", "description": f"Customer #{cid}", "record_count": 1},
        {"module": "sales", "description": "Related opportunities", "record_count": len(opps)},
        {"module": "projects", "description": "Related projects", "record_count": len(projs)},
    ]
    links = [
        {"label": clean_customer.get("company_name") or f"Customer #{cid}", "to": f"/customers/{cid}", "subtitle": "Customer"}
    ]
    for o in opps[:3]:
        if o.get("id") is not None:
            links.append({"label": o.get("title") or o.get("opportunity_number") or f"Opp #{o['id']}", "to": f"/opportunities/{o['id']}", "subtitle": f"Opportunity · {o.get('stage', '')}"})
    for p in projs[:3]:
        if p.get("id") is not None:
            links.append({"label": p.get("project_name") or f"Project #{p['id']}", "to": f"/projects/{p['id']}", "subtitle": f"Project · {p.get('status', '')}"})

    if user_ctx.has_finance_access:
        invs = sanitize_records(
            db.invoices.find({"customer_id": cid}, {"_id": 0, "id": 1, "invoice_number": 1, "issue_date": 1, "due_date": 1, "total_amount": 1, "amount_paid": 1, "currency": 1, "status": 1})
            .sort("issue_date", -1)
            .limit(limit),
            limit=limit,
        )
        txns = sanitize_records(
            db.transactions.find({"customer_id": cid, "status": {"$ne": "Reversed"}}, {"_id": 0, "id": 1, "transaction_date": 1, "type": 1, "total_amount": 1, "currency": 1, "description": 1})
            .sort("transaction_date", -1)
            .limit(limit),
            limit=limit,
            hidden_fields=get_hidden_fields(db, user_ctx, "transactions"),
        )
        result["invoices"] = invs
        result["transactions"] = txns
        sources.append({"module": "finance", "description": "Related invoices & transactions", "record_count": len(invs) + len(txns)})

    return {
        "module": "cross_module",
        "data": result,
        "sources": sources,
        "ui_components": [{"type": "links", "title": "Connected Records", "links": links}],
        "truncated": False,
    }


def register_dashboard_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_business_overview",
            description="Get an overall business summary combining Sales, Projects, and (when authorized) Finance, Treasury, and HR metrics.",
            module="cross_module",
            required_permission="cross_module",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_business_overview,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_pending_actions",
            description="Summarize pending approvals, at-risk opportunities, delayed projects, and (when authorized) overdue invoices and pending payables.",
            module="cross_module",
            required_permission="cross_module",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_pending_actions,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_entity_relationships",
            description="Show connected CRM records (opportunities, projects, and authorized invoices/transactions) for a customer or project.",
            module="cross_module",
            required_permission="cross_module",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "minimum": 1},
                    "company_name": {"type": "string", "maxLength": 120},
                    "project_id": {"type": "integer", "minimum": 1},
                },
                "required": [],
            },
            handler=get_entity_relationships,
        )
    )
