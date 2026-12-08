"""Read-only Sales CRM tools (customers and opportunities)."""

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Dict, List

from ai.permissions import AIUserContext, get_hidden_fields, sanitize_record, sanitize_records
from ai.tools.registry import ToolDefinition, ToolRegistry

CLOSED_OPPORTUNITY_STAGES = [
    "DA Signed",
    "Lost to competitor",
    "Rejected by SC",
    "Lost",
]

CUSTOMER_PROJECTION = {
    "_id": 0,
    "id": 1,
    "company_name": 1,
    "contact_name": 1,
    "email": 1,
    "phone": 1,
    "industry": 1,
    "status": 1,
    "city": 1,
    "state": 1,
    "country": 1,
    "payment_terms": 1,
    "payment_mode": 1,
    "notes": 1,
    "created_at": 1,
    "updated_at": 1,
    "created_by_id": 1,
    "created_by_name": 1,
}

OPPORTUNITY_PROJECTION = {
    "_id": 0,
    "id": 1,
    "title": 1,
    "customer_id": 1,
    "country": 1,
    "opportunity_number": 1,
    "value": 1,
    "currency": 1,
    "stage": 1,
    "expected_close": 1,
    "next_action": 1,
    "notes": 1,
    "created_at": 1,
    "updated_at": 1,
    "created_by_id": 1,
    "created_by_name": 1,
}


def _customer_name_map(db, customer_ids: List[int]) -> Dict[int, str]:
    ids = [cid for cid in set(customer_ids) if cid is not None]
    if not ids:
        return {}
    rows = db.customers.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "company_name": 1})
    return {row["id"]: row.get("company_name") or f"Customer #{row['id']}" for row in rows}


def _parse_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def get_sales_overview(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    total_customers = db.customers.count_documents({})
    cust_by_status = list(
        db.customers.aggregate(
            [
                {"$group": {"_id": {"$ifNull": ["$status", "Unspecified"]}, "count": {"$sum": 1}}},
                {"$project": {"_id": 0, "status": "$_id", "count": 1}},
            ]
        )
    )
    open_match = {"stage": {"$nin": CLOSED_OPPORTUNITY_STAGES}}
    open_opps_count = db.opportunities.count_documents(open_match)
    total_opps_count = db.opportunities.count_documents({})

    pipeline_by_currency = list(
        db.opportunities.aggregate(
            [
                {"$match": open_match},
                {
                    "$group": {
                        "_id": {"$ifNull": ["$currency", "INR"]},
                        "total_value": {"$sum": {"$ifNull": ["$value", 0]}},
                        "count": {"$sum": 1},
                    }
                },
                {"$project": {"_id": 0, "currency": "$_id", "total_value": 1, "count": 1}},
                {"$sort": {"total_value": -1}},
            ]
        )
    )

    stage_breakdown = list(
        db.opportunities.aggregate(
            [
                {
                    "$group": {
                        "_id": {"$ifNull": ["$stage", "Unspecified"]},
                        "count": {"$sum": 1},
                        "total_value": {"$sum": {"$ifNull": ["$value", 0]}},
                    }
                },
                {"$project": {"_id": 0, "stage": "$_id", "count": 1, "total_value": 1}},
                {"$sort": {"count": -1}},
            ]
        )
    )

    primary_pipeline = pipeline_by_currency[0] if pipeline_by_currency else {"currency": "INR", "total_value": 0.0}
    kpis = [
        {"type": "kpi", "title": "Total Customers", "value": total_customers, "tone": "blue"},
        {"type": "kpi", "title": "Open Opportunities", "value": open_opps_count, "tone": "green"},
        {
            "type": "kpi",
            "title": "Primary Open Pipeline",
            "value": round(_parse_float(primary_pipeline.get("total_value")), 2),
            "currency": primary_pipeline.get("currency", "INR"),
            "subtitle": f"Across {len(pipeline_by_currency)} currency group(s)" if pipeline_by_currency else "No open deals",
            "tone": "violet",
        },
    ]
    chart = {
        "type": "chart",
        "chart_type": "bar",
        "title": "Opportunities by Stage",
        "data": [
            {"label": row["stage"], "value": round(_parse_float(row["total_value"]), 2), "display": f"{row['count']} deals"}
            for row in stage_breakdown
        ],
    }

    return {
        "module": "sales",
        "data": {
            "total_customers": total_customers,
            "customers_by_status": cust_by_status,
            "total_opportunities": total_opps_count,
            "open_opportunities": open_opps_count,
            "open_pipeline_by_currency": pipeline_by_currency,
            "stage_breakdown": stage_breakdown,
        },
        "sources": [
            {"module": "sales", "description": "CRM customers", "record_count": total_customers},
            {"module": "sales", "description": "CRM opportunities", "record_count": total_opps_count},
        ],
        "ui_components": kpis + ([chart] if stage_breakdown else []),
        "truncated": False,
    }


def search_customers(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    search_term = args.get("query", "")
    if search_term:
        pattern = {"$regex": re.escape(search_term), "$options": "i"}
        query["$or"] = [
            {"company_name": pattern},
            {"contact_name": pattern},
            {"email": pattern},
            {"industry": pattern},
            {"city": pattern},
            {"country": pattern},
        ]
    if args.get("status"):
        query["status"] = args["status"]

    total_matching = db.customers.count_documents(query)
    rows = list(db.customers.find(query, CUSTOMER_PROJECTION).sort("updated_at", -1).limit(limit))
    hidden = get_hidden_fields(db, user_ctx, "customers")
    customers = sanitize_records(rows, limit=limit, hidden_fields=hidden)

    links = [
        {
            "label": c.get("company_name") or f"Customer #{c.get('id')}",
            "to": f"/customers/{c['id']}",
            "subtitle": " · ".join(p for p in [c.get("status"), c.get("contact_name"), c.get("country")] if p),
        }
        for c in customers[:8]
        if c.get("id") is not None
    ]
    table_rows = [
        {
            "company_name": c.get("company_name", "-"),
            "contact_name": c.get("contact_name", "-"),
            "status": c.get("status", "-"),
            "country": c.get("country", "-"),
            "_link": f"/customers/{c['id']}" if c.get("id") is not None else "",
        }
        for c in customers
    ]

    ui = []
    if table_rows:
        ui.append(
            {
                "type": "table",
                "title": f"Matching Customers ({total_matching})",
                "columns": [
                    {"key": "company_name", "label": "Company"},
                    {"key": "contact_name", "label": "Contact"},
                    {"key": "status", "label": "Status"},
                    {"key": "country", "label": "Country"},
                ],
                "rows": table_rows,
            }
        )
    if links:
        ui.append({"type": "links", "title": "Customer Records", "links": links})

    return {
        "module": "sales",
        "data": {
            "total_matching": total_matching,
            "returned_count": len(customers),
            "customers": customers,
        },
        "sources": [{"module": "sales", "description": "Matching customers", "record_count": total_matching}],
        "ui_components": ui,
        "truncated": total_matching > len(customers),
    }


def get_customer_details(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    customer_id = args.get("customer_id")
    company_name = args.get("company_name", "")

    customer = None
    if customer_id is not None:
        customer = db.customers.find_one({"id": customer_id}, CUSTOMER_PROJECTION)
    elif company_name:
        matches = list(
            db.customers.find(
                {"company_name": {"$regex": re.escape(company_name), "$options": "i"}},
                CUSTOMER_PROJECTION,
            ).limit(5)
        )
        if len(matches) > 1:
            exact = [m for m in matches if (m.get("company_name") or "").strip().lower() == company_name.lower()]
            if len(exact) == 1:
                customer = exact[0]
            else:
                hidden = get_hidden_fields(db, user_ctx, "customers")
                candidates = sanitize_records(matches, limit=5, hidden_fields=hidden)
                return {
                    "module": "sales",
                    "data": {"ambiguous": True, "matches": candidates},
                    "sources": [{"module": "sales", "description": "Customer search candidates", "record_count": len(candidates)}],
                    "ui_components": [
                        {
                            "type": "links",
                            "title": "Matching Customers",
                            "links": [
                                {"label": c.get("company_name", ""), "to": f"/customers/{c['id']}", "subtitle": c.get("status", "")}
                                for c in candidates
                                if c.get("id") is not None
                            ],
                        }
                    ],
                    "truncated": False,
                }
        elif matches:
            customer = matches[0]

    if not customer:
        return {
            "module": "sales",
            "data": {"found": False, "customer": None},
            "sources": [{"module": "sales", "description": "Customers lookup", "record_count": 0}],
            "ui_components": [],
            "truncated": False,
        }

    cust_hidden = get_hidden_fields(db, user_ctx, "customers")
    opp_hidden = get_hidden_fields(db, user_ctx, "opportunities")
    proj_hidden = get_hidden_fields(db, user_ctx, "projects")

    cid = customer["id"]
    opps = list(db.opportunities.find({"customer_id": cid}, OPPORTUNITY_PROJECTION).sort("updated_at", -1).limit(limit))
    projs = list(
        db.projects.find(
            {"customer_id": cid},
            {"_id": 0, "id": 1, "project_name": 1, "status": 1, "delivery_timeline": 1, "owner": 1, "budget": 1, "currency": 1},
        )
        .sort("updated_at", -1)
        .limit(limit)
    )

    clean_customer = sanitize_record(customer, hidden_fields=cust_hidden)
    clean_opps = sanitize_records(opps, limit=limit, hidden_fields=opp_hidden)
    clean_projs = sanitize_records(projs, limit=limit, hidden_fields=proj_hidden)

    return {
        "module": "sales",
        "data": {
            "found": True,
            "customer": clean_customer,
            "opportunities": clean_opps,
            "projects": clean_projs,
        },
        "sources": [
            {"module": "sales", "description": f"Customer #{cid}", "record_count": 1},
            {"module": "sales", "description": "Linked opportunities", "record_count": len(clean_opps)},
            {"module": "projects", "description": "Linked projects", "record_count": len(clean_projs)},
        ],
        "ui_components": [
            {
                "type": "links",
                "title": "Customer Record",
                "links": [
                    {
                        "label": clean_customer.get("company_name") or f"Customer #{cid}",
                        "to": f"/customers/{cid}",
                        "subtitle": clean_customer.get("status", ""),
                    }
                ],
            }
        ],
        "truncated": False,
    }


def get_opportunities(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("stage"):
        query["stage"] = args["stage"]
    elif args.get("open_only", True):
        query["stage"] = {"$nin": CLOSED_OPPORTUNITY_STAGES}
    if args.get("customer_id") is not None:
        query["customer_id"] = args["customer_id"]
    if args.get("currency"):
        query["currency"] = args["currency"]
    if args.get("mine_only"):
        query["created_by_id"] = user_ctx.user_id
    if args.get("search"):
        pattern = {"$regex": re.escape(args["search"]), "$options": "i"}
        query["$or"] = [{"title": pattern}, {"opportunity_number": pattern}, {"next_action": pattern}]

    total_matching = db.opportunities.count_documents(query)
    rows = list(db.opportunities.find(query, OPPORTUNITY_PROJECTION).sort("updated_at", -1).limit(limit))
    name_map = _customer_name_map(db, [r.get("customer_id") for r in rows])
    hidden = get_hidden_fields(db, user_ctx, "opportunities")

    opportunities = []
    for row in rows:
        item = sanitize_record(row, hidden_fields=hidden)
        if row.get("customer_id") in name_map:
            item["company_name"] = name_map[row["customer_id"]]
        opportunities.append(item)

    table_rows = [
        {
            "opportunity_number": o.get("opportunity_number") or f"#{o.get('id')}",
            "title": o.get("title", "-"),
            "company_name": o.get("company_name", "-"),
            "stage": o.get("stage", "-"),
            "value": f"{o.get('currency', 'INR')} {round(_parse_float(o.get('value')), 2):,.2f}",
            "_link": f"/opportunities/{o['id']}" if o.get("id") is not None else "",
        }
        for o in opportunities
    ]

    ui = []
    if table_rows:
        ui.append(
            {
                "type": "table",
                "title": f"Opportunities ({total_matching} matching)",
                "columns": [
                    {"key": "opportunity_number", "label": "Ref #"},
                    {"key": "title", "label": "Title"},
                    {"key": "company_name", "label": "Customer"},
                    {"key": "stage", "label": "Stage"},
                    {"key": "value", "label": "Value"},
                ],
                "rows": table_rows,
            }
        )

    return {
        "module": "sales",
        "data": {
            "total_matching": total_matching,
            "returned_count": len(opportunities),
            "opportunities": opportunities,
        },
        "sources": [{"module": "sales", "description": "Opportunities", "record_count": total_matching}],
        "ui_components": ui,
        "truncated": total_matching > len(opportunities),
    }


def get_pipeline_by_stage(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    open_only = args.get("open_only", True)
    match: Dict[str, Any] = {}
    if open_only:
        match["stage"] = {"$nin": CLOSED_OPPORTUNITY_STAGES}
    if args.get("currency"):
        match["currency"] = args["currency"]

    pipeline = [
        {"$match": match} if match else {"$match": {}},
        {
            "$group": {
                "_id": {"stage": {"$ifNull": ["$stage", "Unspecified"]}, "currency": {"$ifNull": ["$currency", "INR"]}},
                "count": {"$sum": 1},
                "total_value": {"$sum": {"$ifNull": ["$value", 0]}},
            }
        },
        {
            "$project": {
                "_id": 0,
                "stage": "$_id.stage",
                "currency": "$_id.currency",
                "count": 1,
                "total_value": 1,
            }
        },
        {"$sort": {"total_value": -1}},
    ]
    rows = list(db.opportunities.aggregate(pipeline))
    total_count = sum(int(r.get("count") or 0) for r in rows)

    by_currency: Dict[str, float] = {}
    for r in rows:
        cur = r.get("currency") or "INR"
        by_currency[cur] = round(by_currency.get(cur, 0.0) + _parse_float(r.get("total_value")), 2)

    kpis = [
        {
            "type": "kpi",
            "title": f"Pipeline ({cur})",
            "value": val,
            "currency": cur,
            "subtitle": f"{'Open deals' if open_only else 'All deals'}",
            "tone": "blue",
        }
        for cur, val in list(by_currency.items())[:3]
    ]
    chart = {
        "type": "chart",
        "chart_type": "bar",
        "title": "Sales Pipeline by Stage",
        "data": [
            {
                "label": f"{r['stage']} ({r['currency']})",
                "value": round(_parse_float(r["total_value"]), 2),
                "display": f"{r['currency']} {round(_parse_float(r['total_value']), 2):,.0f} · {r['count']} deals",
            }
            for r in rows[:12]
        ],
    }

    return {
        "module": "sales",
        "data": {
            "open_only": open_only,
            "total_opportunities": total_count,
            "totals_by_currency": by_currency,
            "stages": rows,
        },
        "sources": [{"module": "sales", "description": "Sales pipeline by stage", "record_count": total_count}],
        "ui_components": kpis + ([chart] if rows else []),
        "truncated": False,
    }


def get_at_risk_opportunities(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    stale_days = args.get("stale_days", 14)
    days_ahead = args.get("days_ahead", 14)
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")
    cutoff_close = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
    stale_cutoff = now - timedelta(days=stale_days)

    open_opps = list(
        db.opportunities.find(
            {"stage": {"$nin": CLOSED_OPPORTUNITY_STAGES}},
            OPPORTUNITY_PROJECTION,
        )
    )
    name_map = _customer_name_map(db, [o.get("customer_id") for o in open_opps])
    hidden = get_hidden_fields(db, user_ctx, "opportunities")

    at_risk = []
    for opp in open_opps:
        reasons = []
        exp_close = str(opp.get("expected_close") or "").strip()[:10]
        if exp_close and re.match(r"^\d{4}-\d{2}-\d{2}$", exp_close):
            if exp_close < today_str:
                reasons.append("Expected close date passed")
            elif exp_close <= cutoff_close:
                reasons.append(f"Closing within {days_ahead} days")

        updated_at = opp.get("updated_at")
        if isinstance(updated_at, datetime):
            upd_aware = updated_at if updated_at.tzinfo else updated_at.replace(tzinfo=timezone.utc)
            if upd_aware < stale_cutoff:
                reasons.append(f"No update in >{stale_days} days")

        if reasons:
            clean = sanitize_record(opp, hidden_fields=hidden)
            clean["risk_reasons"] = reasons
            if opp.get("customer_id") in name_map:
                clean["company_name"] = name_map[opp["customer_id"]]
            at_risk.append(clean)

    total_at_risk = len(at_risk)
    capped = at_risk[:limit]
    table_rows = [
        {
            "opportunity_number": o.get("opportunity_number") or f"#{o.get('id')}",
            "title": o.get("title", "-"),
            "company_name": o.get("company_name", "-"),
            "stage": o.get("stage", "-"),
            "expected_close": o.get("expected_close") or "-",
            "risk": "; ".join(o.get("risk_reasons") or []),
            "_link": f"/opportunities/{o['id']}" if o.get("id") is not None else "",
        }
        for o in capped
    ]
    ui = []
    if table_rows:
        ui.append(
            {
                "type": "table",
                "title": f"At-Risk Opportunities ({total_at_risk})",
                "columns": [
                    {"key": "opportunity_number", "label": "Ref #"},
                    {"key": "title", "label": "Title"},
                    {"key": "company_name", "label": "Customer"},
                    {"key": "expected_close", "label": "Expected Close"},
                    {"key": "risk", "label": "Risk Reason"},
                ],
                "rows": table_rows,
            }
        )

    return {
        "module": "sales",
        "data": {
            "total_at_risk": total_at_risk,
            "returned_count": len(capped),
            "stale_days": stale_days,
            "days_ahead": days_ahead,
            "opportunities": capped,
        },
        "sources": [{"module": "sales", "description": "At-risk open opportunities", "record_count": total_at_risk}],
        "ui_components": ui,
        "truncated": total_at_risk > len(capped),
    }


def register_sales_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_sales_overview",
            description="Get overall CRM sales metrics: customer counts, open opportunities, pipeline value by currency, and stage breakdown.",
            module="sales",
            required_permission="sales",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_sales_overview,
        )
    )
    registry.register(
        ToolDefinition(
            name="search_customers",
            description="Search CRM customers by company name, contact name, email, industry, city, country, or status.",
            module="sales",
            required_permission="sales",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 120},
                    "status": {"type": "string", "enum": ["Lead", "Active", "Inactive"]},
                },
                "required": [],
            },
            handler=search_customers,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_customer_details",
            description="Get details for a specific customer by customer_id or company_name, including linked opportunities and projects.",
            module="sales",
            required_permission="sales",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "minimum": 1},
                    "company_name": {"type": "string", "maxLength": 120},
                },
                "required": [],
            },
            handler=get_customer_details,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_opportunities",
            description="List and filter sales opportunities by stage, customer_id, currency, owner (mine_only), or text search.",
            module="sales",
            required_permission="sales",
            input_schema={
                "type": "object",
                "properties": {
                    "stage": {"type": "string", "maxLength": 60},
                    "open_only": {"type": "boolean", "default": True},
                    "customer_id": {"type": "integer", "minimum": 1},
                    "currency": {"type": "string", "maxLength": 10},
                    "mine_only": {"type": "boolean", "default": False},
                    "search": {"type": "string", "maxLength": 120},
                },
                "required": [],
            },
            handler=get_opportunities,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_pipeline_by_stage",
            description="Aggregate sales pipeline deal counts and values grouped by stage and currency.",
            module="sales",
            required_permission="sales",
            input_schema={
                "type": "object",
                "properties": {
                    "open_only": {"type": "boolean", "default": True},
                    "currency": {"type": "string", "maxLength": 10},
                },
                "required": [],
            },
            handler=get_pipeline_by_stage,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_at_risk_opportunities",
            description="Find open opportunities that are stale (not updated recently) or have expected close dates past due or approaching.",
            module="sales",
            required_permission="sales",
            input_schema={
                "type": "object",
                "properties": {
                    "stale_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 14},
                    "days_ahead": {"type": "integer", "minimum": 1, "maximum": 180, "default": 14},
                },
                "required": [],
            },
            handler=get_at_risk_opportunities,
        )
    )
