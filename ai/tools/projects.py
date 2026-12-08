"""Read-only Project Management AI tools."""

from datetime import datetime, timezone
import re
from typing import Any, Dict, List

from ai.permissions import AIUserContext, get_hidden_fields, sanitize_record, sanitize_records
from ai.tools.registry import ToolDefinition, ToolRegistry

ACTIVE_PROJECT_STATUSES = ["Planning", "In Progress", "Blocked"]

PROJECT_PROJECTION = {
    "_id": 0,
    "id": 1,
    "project_name": 1,
    "customer_id": 1,
    "opportunity_id": 1,
    "product_id": 1,
    "product_code": 1,
    "product_name": 1,
    "status": 1,
    "delivery_timeline": 1,
    "product_delivery_status": 1,
    "owner": 1,
    "last_update": 1,
    "budget": 1,
    "currency": 1,
    "notes": 1,
    "created_at": 1,
    "updated_at": 1,
}


def _parse_float(val: Any) -> float:
    try:
        return float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _enrich_projects(db, rows: List[Dict[str, Any]], hidden: set) -> List[Dict[str, Any]]:
    cust_ids = [r.get("customer_id") for r in rows if r.get("customer_id") is not None]
    opp_ids = [r.get("opportunity_id") for r in rows if r.get("opportunity_id") is not None]
    cust_map = (
        {
            c["id"]: c.get("company_name")
            for c in db.customers.find({"id": {"$in": list(set(cust_ids))}}, {"_id": 0, "id": 1, "company_name": 1})
        }
        if cust_ids
        else {}
    )
    opp_map = (
        {
            o["id"]: o.get("title")
            for o in db.opportunities.find({"id": {"$in": list(set(opp_ids))}}, {"_id": 0, "id": 1, "title": 1})
        }
        if opp_ids
        else {}
    )
    results = []
    for row in rows:
        item = sanitize_record(row, hidden_fields=hidden)
        if row.get("customer_id") in cust_map:
            item["company_name"] = cust_map[row["customer_id"]]
        if row.get("opportunity_id") in opp_map:
            item["opportunity_title"] = opp_map[row["opportunity_id"]]
        results.append(item)
    return results


def get_project_overview(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    total_projects = db.projects.count_documents({})
    active_projects = db.projects.count_documents({"status": {"$in": ACTIVE_PROJECT_STATUSES}})

    by_status = list(
        db.projects.aggregate(
            [
                {
                    "$group": {
                        "_id": {"$ifNull": ["$status", "Unspecified"]},
                        "count": {"$sum": 1},
                        "total_budget": {"$sum": {"$ifNull": ["$budget", 0]}},
                    }
                },
                {"$project": {"_id": 0, "status": "$_id", "count": 1, "total_budget": 1}},
                {"$sort": {"count": -1}},
            ]
        )
    )
    by_owner = list(
        db.projects.aggregate(
            [
                {
                    "$group": {
                        "_id": {"$ifNull": ["$owner", "Unassigned"]},
                        "count": {"$sum": 1},
                        "total_budget": {"$sum": {"$ifNull": ["$budget", 0]}},
                    }
                },
                {"$project": {"_id": 0, "owner": "$_id", "count": 1, "total_budget": 1}},
                {"$sort": {"count": -1}},
            ]
        )
    )

    ui = [
        {"type": "kpi", "title": "Total Projects", "value": total_projects, "tone": "blue"},
        {"type": "kpi", "title": "Active Projects", "value": active_projects, "tone": "amber"},
    ]
    if by_status:
        ui.append(
            {
                "type": "chart",
                "chart_type": "donut",
                "title": "Projects by Status",
                "data": [
                    {"label": s["status"], "value": s["count"], "display": f"{s['count']} projects"}
                    for s in by_status
                ],
            }
        )

    return {
        "module": "projects",
        "data": {
            "total_projects": total_projects,
            "active_projects": active_projects,
            "by_status": by_status,
            "by_owner": by_owner[:limit],
        },
        "sources": [{"module": "projects", "description": "CRM projects", "record_count": total_projects}],
        "ui_components": ui,
        "truncated": len(by_owner) > limit,
    }


def search_projects(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("query"):
        pattern = {"$regex": re.escape(args["query"]), "$options": "i"}
        query["$or"] = [
            {"project_name": pattern},
            {"owner": pattern},
            {"product_name": pattern},
            {"notes": pattern},
        ]
    if args.get("status"):
        query["status"] = args["status"]
    if args.get("owner"):
        query["owner"] = {"$regex": re.escape(args["owner"]), "$options": "i"}

    total_matching = db.projects.count_documents(query)
    rows = list(db.projects.find(query, PROJECT_PROJECTION).sort("updated_at", -1).limit(limit))
    hidden = get_hidden_fields(db, user_ctx, "projects")
    projects = _enrich_projects(db, rows, hidden)

    ui = []
    if projects:
        ui.append(
            {
                "type": "table",
                "title": f"Projects ({total_matching} matching)",
                "columns": [
                    {"key": "project_name", "label": "Project"},
                    {"key": "company_name", "label": "Customer"},
                    {"key": "status", "label": "Status"},
                    {"key": "owner", "label": "Owner"},
                    {"key": "delivery_timeline", "label": "Timeline"},
                ],
                "rows": [
                    {
                        "project_name": p.get("project_name", "-"),
                        "company_name": p.get("company_name", "-"),
                        "status": p.get("status", "-"),
                        "owner": p.get("owner", "-"),
                        "delivery_timeline": p.get("delivery_timeline") or "-",
                        "_link": f"/projects/{p['id']}" if p.get("id") is not None else "",
                    }
                    for p in projects
                ],
            }
        )

    return {
        "module": "projects",
        "data": {
            "total_matching": total_matching,
            "returned_count": len(projects),
            "projects": projects,
        },
        "sources": [{"module": "projects", "description": "Matching projects", "record_count": total_matching}],
        "ui_components": ui,
        "truncated": total_matching > len(projects),
    }


def get_delayed_projects(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = list(db.projects.find({"status": {"$ne": "Delivered"}}, PROJECT_PROJECTION).sort("updated_at", -1))
    hidden = get_hidden_fields(db, user_ctx, "projects")

    delayed_raw = []
    reasons_by_id: Dict[int, List[str]] = {}
    for proj in rows:
        reasons = []
        status = proj.get("status") or ""
        if status in {"Blocked", "On Hold"}:
            reasons.append(f"Status is {status}")
        timeline = str(proj.get("delivery_timeline") or "").strip()[:10]
        if timeline and re.match(r"^\d{4}-\d{2}-\d{2}$", timeline) and timeline < today_str:
            reasons.append(f"Delivery timeline {timeline} has passed")
        prod_status = str(proj.get("product_delivery_status") or "").lower()
        if any(word in prod_status for word in ("delay", "blocked", "overdue", "behind")):
            reasons.append(f"Delivery status: {proj.get('product_delivery_status')}")
        if reasons:
            delayed_raw.append(proj)
            if proj.get("id") is not None:
                reasons_by_id[proj["id"]] = reasons

    total_delayed = len(delayed_raw)
    capped_raw = delayed_raw[:limit]
    projects = _enrich_projects(db, capped_raw, hidden)
    for p in projects:
        p["delay_reasons"] = reasons_by_id.get(p.get("id"), [])

    ui = [
        {"type": "kpi", "title": "Delayed / Blocked Projects", "value": total_delayed, "tone": "red" if total_delayed else "green"}
    ]
    if projects:
        ui.append(
            {
                "type": "table",
                "title": f"Delayed Projects ({total_delayed})",
                "columns": [
                    {"key": "project_name", "label": "Project"},
                    {"key": "status", "label": "Status"},
                    {"key": "owner", "label": "Owner"},
                    {"key": "delivery_timeline", "label": "Timeline"},
                    {"key": "reason", "label": "Delay Indicator"},
                ],
                "rows": [
                    {
                        "project_name": p.get("project_name", "-"),
                        "status": p.get("status", "-"),
                        "owner": p.get("owner", "-"),
                        "delivery_timeline": p.get("delivery_timeline") or "-",
                        "reason": "; ".join(p.get("delay_reasons") or []),
                        "_link": f"/projects/{p['id']}" if p.get("id") is not None else "",
                    }
                    for p in projects
                ],
            }
        )

    return {
        "module": "projects",
        "data": {
            "as_of": today_str,
            "total_delayed": total_delayed,
            "returned_count": len(projects),
            "projects": projects,
        },
        "sources": [{"module": "projects", "description": "Delayed or blocked projects", "record_count": total_delayed}],
        "ui_components": ui,
        "truncated": total_delayed > len(projects),
    }


def get_project_details(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    project = None
    if args.get("project_id") is not None:
        project = db.projects.find_one({"id": args["project_id"]}, PROJECT_PROJECTION)
    elif args.get("project_name"):
        matches = list(
            db.projects.find(
                {"project_name": {"$regex": re.escape(args["project_name"]), "$options": "i"}},
                PROJECT_PROJECTION,
            ).limit(5)
        )
        if len(matches) == 1:
            project = matches[0]
        elif len(matches) > 1:
            exact = [m for m in matches if (m.get("project_name") or "").strip().lower() == args["project_name"].lower()]
            if len(exact) == 1:
                project = exact[0]
            else:
                hidden = get_hidden_fields(db, user_ctx, "projects")
                candidates = _enrich_projects(db, matches, hidden)
                return {
                    "module": "projects",
                    "data": {"ambiguous": True, "matches": candidates},
                    "sources": [{"module": "projects", "description": "Project candidates", "record_count": len(candidates)}],
                    "ui_components": [],
                    "truncated": False,
                }

    if not project:
        return {
            "module": "projects",
            "data": {"found": False, "project": None},
            "sources": [{"module": "projects", "description": "Project lookup", "record_count": 0}],
            "ui_components": [],
            "truncated": False,
        }

    hidden = get_hidden_fields(db, user_ctx, "projects")
    enriched = _enrich_projects(db, [project], hidden)[0]
    pid = project["id"]
    return {
        "module": "projects",
        "data": {"found": True, "project": enriched},
        "sources": [{"module": "projects", "description": f"Project #{pid}", "record_count": 1}],
        "ui_components": [
            {
                "type": "links",
                "title": "Project Record",
                "links": [
                    {
                        "label": enriched.get("project_name") or f"Project #{pid}",
                        "to": f"/projects/{pid}",
                        "subtitle": f"{enriched.get('status', '')} · Owner: {enriched.get('owner') or 'Unassigned'}",
                    }
                ],
            }
        ],
        "truncated": False,
    }


def get_project_budget_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    rows = list(db.projects.find({}, {"_id": 0, "id": 1, "project_name": 1, "status": 1, "owner": 1, "budget": 1, "currency": 1}))
    totals_by_currency: Dict[str, float] = {}
    for row in rows:
        cur = row.get("currency") or "INR"
        totals_by_currency[cur] = round(totals_by_currency.get(cur, 0.0) + _parse_float(row.get("budget")), 2)

    over_budget_projects = []
    if user_ctx.has_finance_access:
        expense_by_project: Dict[int, float] = {}
        for tx in db.transactions.find(
            {"project_id": {"$ne": None}, "type": {"$in": ["Debit", "Expense"]}, "status": {"$ne": "Reversed"}},
            {"_id": 0, "project_id": 1, "total_amount": 1, "amount": 1},
        ):
            pid = tx.get("project_id")
            if pid is not None:
                expense_by_project[pid] = expense_by_project.get(pid, 0.0) + _parse_float(
                    tx.get("total_amount") or tx.get("amount")
                )
        for row in rows:
            pid = row.get("id")
            budget = _parse_float(row.get("budget"))
            spent = round(expense_by_project.get(pid, 0.0), 2)
            if budget > 0 and spent > budget:
                over_budget_projects.append(
                    {
                        "id": pid,
                        "project_name": row.get("project_name"),
                        "status": row.get("status"),
                        "owner": row.get("owner"),
                        "currency": row.get("currency") or "INR",
                        "budget": budget,
                        "recorded_spend": spent,
                        "variance": round(spent - budget, 2),
                    }
                )

    sorted_projects = sorted(rows, key=lambda r: _parse_float(r.get("budget")), reverse=True)[:limit]
    hidden = get_hidden_fields(db, user_ctx, "projects")
    clean_projects = sanitize_records(sorted_projects, limit=limit, hidden_fields=hidden)

    data: Dict[str, Any] = {
        "total_projects": len(rows),
        "budget_totals_by_currency": totals_by_currency,
        "top_budgeted_projects": clean_projects,
        "spend_comparison_available": user_ctx.has_finance_access,
    }
    if user_ctx.has_finance_access:
        data["over_budget_projects"] = over_budget_projects[:limit]
    else:
        data["note"] = "Budget vs. actual ledger spend comparison requires finance access; showing project budgets only."

    ui = [
        {"type": "kpi", "title": f"Total Project Budget ({cur})", "value": amt, "currency": cur, "tone": "blue"}
        for cur, amt in list(totals_by_currency.items())[:2]
    ]

    return {
        "module": "projects",
        "data": data,
        "sources": [{"module": "projects", "description": "Project budgets", "record_count": len(rows)}],
        "ui_components": ui,
        "truncated": len(rows) > limit,
    }


def register_project_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_project_overview",
            description="Get project portfolio counts by status and owner, including active projects count.",
            module="projects",
            required_permission="projects",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_project_overview,
        )
    )
    registry.register(
        ToolDefinition(
            name="search_projects",
            description="Search CRM projects by name, owner, product, status, or notes.",
            module="projects",
            required_permission="projects",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 120},
                    "status": {"type": "string", "enum": ["Planning", "In Progress", "Blocked", "Delivered", "On Hold"]},
                    "owner": {"type": "string", "maxLength": 80},
                },
                "required": [],
            },
            handler=search_projects,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_delayed_projects",
            description="List projects that are Blocked, On Hold, past their delivery timeline, or marked delayed.",
            module="projects",
            required_permission="projects",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_delayed_projects,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_project_details",
            description="Get full details of a specific project by project_id or project_name.",
            module="projects",
            required_permission="projects",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "integer", "minimum": 1},
                    "project_name": {"type": "string", "maxLength": 120},
                },
                "required": [],
            },
            handler=get_project_details,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_project_budget_summary",
            description="Summarize project budgets by currency and identify over-budget projects (when finance access is available).",
            module="projects",
            required_permission="projects",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_project_budget_summary,
        )
    )
