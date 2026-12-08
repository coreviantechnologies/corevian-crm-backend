"""Read-only Treasury AI tools (strictly non-mutating)."""

from datetime import datetime, timezone
from typing import Any, Dict, List

from ai.permissions import AIUserContext, mask_account_number, sanitize_records
from ai.tools.registry import ToolDefinition, ToolRegistry


def _parse_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _settled_revenue_ids(db) -> List[Any]:
    return [
        doc["id"]
        for doc in db.treasury_revenue.find({"is_settled": True}, {"id": 1, "_id": 0})
        if doc.get("id") is not None
    ]


def _reserve_balance_clause(settled_revenue_ids: List[Any]) -> Dict[str, Any]:
    return {
        "$or": [
            {"revenue_id": {"$exists": False}},
            {"revenue_id": None},
            {"revenue_id": {"$in": settled_revenue_ids}},
        ]
    }


def _aggregate_payout_sum(db, match: Dict[str, Any]) -> float:
    rows = list(
        db.treasury_payouts.aggregate(
            [
                {"$match": match},
                {"$group": {"_id": None, "total": {"$sum": {"$ifNull": ["$amount", 0]}}}},
            ]
        )
    )
    return round(_parse_float(rows[0]["total"]), 2) if rows else 0.0


def _compute_company_fund_available(db) -> Dict[str, float]:
    settled_ids = _settled_revenue_ids(db)
    clause = _reserve_balance_clause(settled_ids)
    reserve_accumulated = _aggregate_payout_sum(db, {"payout_type": "Reserve Fund", **clause})
    reserve_spent = _aggregate_payout_sum(
        db,
        {"payout_type": {"$in": ["Reserve Expense", "Stakeholder Payout", "Channel Partner Payout"]}, **clause},
    )
    return {
        "reserve_accumulated": reserve_accumulated,
        "reserve_spent": reserve_spent,
        "reserve_available": round(reserve_accumulated - reserve_spent, 2),
        "clause": clause,
    }


def _compute_bank_balance_readonly(db, account: Dict[str, Any]) -> float:
    agg = list(
        db.company_bank_transactions.aggregate(
            [
                {"$match": {"bank_account_id": account.get("id")}},
                {"$group": {"_id": None, "inflow": {"$sum": {"$ifNull": ["$inflow", 0]}}, "outflow": {"$sum": {"$ifNull": ["$outflow", 0]}}}},
            ]
        )
    )
    inflow = _parse_float(agg[0].get("inflow")) if agg else 0.0
    outflow = _parse_float(agg[0].get("outflow")) if agg else 0.0
    return round(_parse_float(account.get("opening_balance")) + inflow - outflow, 2)


def get_treasury_overview(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    reserve = _compute_company_fund_available(db)
    clause = reserve["clause"]

    shared_revenue = _aggregate_payout_sum(
        db, {"payout_type": {"$in": ["Stakeholder", "Channel Partner"]}, **clause}
    )
    partner_paid = _aggregate_payout_sum(db, {"payout_type": "Channel Partner", "status": "Paid", **clause})
    partner_pending = _aggregate_payout_sum(db, {"payout_type": "Channel Partner", "status": "Pending", **clause})
    stakeholder_paid = _aggregate_payout_sum(db, {"payout_type": "Stakeholder", "status": "Paid", **clause})
    stakeholder_pending = _aggregate_payout_sum(db, {"payout_type": "Stakeholder", "status": "Pending", **clause})

    pending_payables = list(
        db.payables.find(
            {"status": {"$in": ["Pending", "Partially Paid"]}},
            {"_id": 0, "outstanding_amount": 1},
        )
    )
    pending_payables_amount = round(sum(_parse_float(p.get("outstanding_amount")) for p in pending_payables), 2)

    bank_accounts = list(db.bank_accounts.find({"status": {"$ne": "Inactive"}}, {"_id": 0, "id": 1, "opening_balance": 1}))
    total_bank_balance = round(sum(_compute_bank_balance_readonly(db, acc) for acc in bank_accounts), 2)

    return {
        "module": "treasury",
        "data": {
            "currency": "INR",
            "reserve_accumulated": reserve["reserve_accumulated"],
            "reserve_spent": reserve["reserve_spent"],
            "reserve_available": reserve["reserve_available"],
            "shared_revenue": shared_revenue,
            "stakeholder_paid": stakeholder_paid,
            "stakeholder_pending": stakeholder_pending,
            "partner_paid": partner_paid,
            "partner_pending": partner_pending,
            "pending_payables_count": len(pending_payables),
            "pending_payables_amount": pending_payables_amount,
            "active_bank_accounts": len(bank_accounts),
            "total_bank_balance": total_bank_balance,
        },
        "sources": [
            {"module": "treasury", "description": "Settled treasury payouts & reserve", "record_count": db.treasury_payouts.count_documents({})},
            {"module": "treasury", "description": "Pending payables", "record_count": len(pending_payables)},
            {"module": "treasury", "description": "Active company bank accounts", "record_count": len(bank_accounts)},
        ],
        "ui_components": [
            {"type": "kpi", "title": "Reserve Available", "value": reserve["reserve_available"], "currency": "INR", "tone": "blue"},
            {"type": "kpi", "title": "Bank Balance Total", "value": total_bank_balance, "currency": "INR", "tone": "green"},
            {"type": "kpi", "title": "Pending Payables", "value": pending_payables_amount, "currency": "INR", "subtitle": f"{len(pending_payables)} item(s)", "tone": "amber"},
            {"type": "kpi", "title": "Pending Stakeholder + CP", "value": round(stakeholder_pending + partner_pending, 2), "currency": "INR", "tone": "violet"},
        ],
        "truncated": False,
    }


def get_bank_account_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    accounts = list(
        db.bank_accounts.find(
            {},
            {
                "_id": 0,
                "id": 1,
                "account_name": 1,
                "bank_name": 1,
                "account_number": 1,
                "account_type": 1,
                "currency": 1,
                "opening_balance": 1,
                "status": 1,
            },
        ).sort("account_name", 1)
    )

    items = []
    available_by_currency: Dict[str, float] = {}
    for acc in accounts:
        balance = _compute_bank_balance_readonly(db, acc)
        cur = acc.get("currency") or "INR"
        if acc.get("status") != "Inactive":
            available_by_currency[cur] = round(available_by_currency.get(cur, 0.0) + balance, 2)
        items.append(
            {
                "id": acc.get("id"),
                "account_name": acc.get("account_name"),
                "bank_name": acc.get("bank_name"),
                "account_number": mask_account_number(acc.get("account_number")),
                "account_type": acc.get("account_type"),
                "currency": cur,
                "status": acc.get("status", "Active"),
                "current_balance": balance,
            }
        )

    capped = items[:limit]
    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": f"Bank Liquidity ({cur})", "value": val, "currency": cur, "tone": "green"}
        for cur, val in list(available_by_currency.items())[:2]
    ]
    if capped:
        ui.append(
            {
                "type": "table",
                "title": f"Company Bank Accounts ({len(items)})",
                "columns": [
                    {"key": "account_name", "label": "Account"},
                    {"key": "bank_name", "label": "Bank"},
                    {"key": "account_number", "label": "Number"},
                    {"key": "status", "label": "Status"},
                    {"key": "balance", "label": "Balance"},
                ],
                "rows": [
                    {
                        "account_name": a.get("account_name", "-"),
                        "bank_name": a.get("bank_name", "-"),
                        "account_number": a.get("account_number") or "-",
                        "status": a.get("status", "-"),
                        "balance": f"{a.get('currency', 'INR')} {a['current_balance']:,.2f}",
                    }
                    for a in capped
                ],
            }
        )

    return {
        "module": "treasury",
        "data": {
            "total_accounts": len(items),
            "available_by_currency": available_by_currency,
            "bank_accounts": capped,
        },
        "sources": [{"module": "treasury", "description": "Company bank accounts (read-only)", "record_count": len(items)}],
        "ui_components": ui,
        "truncated": len(items) > len(capped),
    }


def get_payables_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("status"):
        query["status"] = args["status"]

    all_payables = list(
        db.payables.find(
            query,
            {
                "_id": 0,
                "id": 1,
                "payable_number": 1,
                "source_module": 1,
                "source_reference": 1,
                "party_name": 1,
                "transaction_date": 1,
                "due_date": 1,
                "original_amount": 1,
                "paid_amount": 1,
                "outstanding_amount": 1,
                "status": 1,
                "currency": 1,
            },
        ).sort("transaction_date", -1)
    )

    total_payables = round(
        sum(_parse_float(p.get("original_amount")) for p in all_payables if p.get("status") not in {"Cancelled", "Reversed"}),
        2,
    )
    pending_payments = round(
        sum(_parse_float(p.get("outstanding_amount")) for p in all_payables if p.get("status") in {"Pending", "Partially Paid"}),
        2,
    )
    paid_amount = round(sum(_parse_float(p.get("paid_amount")) for p in all_payables), 2)

    pending_items = [p for p in all_payables if p.get("status") in {"Pending", "Partially Paid"}]
    display_items = pending_items if not args.get("status") else all_payables
    clean_items = sanitize_records(display_items[:limit], limit=limit)

    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Pending Payables", "value": pending_payments, "currency": "INR", "subtitle": f"{len(pending_items)} unpaid/partial", "tone": "amber"},
        {"type": "kpi", "title": "Total Payables Paid", "value": paid_amount, "currency": "INR", "tone": "green"},
    ]
    if clean_items:
        ui.append(
            {
                "type": "table",
                "title": f"Payables ({len(display_items)})",
                "columns": [
                    {"key": "payable_number", "label": "Payable #"},
                    {"key": "party_name", "label": "Party"},
                    {"key": "source_module", "label": "Source"},
                    {"key": "status", "label": "Status"},
                    {"key": "outstanding", "label": "Outstanding"},
                ],
                "rows": [
                    {
                        "payable_number": p.get("payable_number", "-"),
                        "party_name": p.get("party_name", "-"),
                        "source_module": p.get("source_module", "-"),
                        "status": p.get("status", "-"),
                        "outstanding": f"{p.get('currency', 'INR')} {_parse_float(p.get('outstanding_amount')):,.2f}",
                    }
                    for p in clean_items
                ],
            }
        )

    return {
        "module": "treasury",
        "data": {
            "total_records": len(all_payables),
            "pending_count": len(pending_items),
            "stats": {
                "total_payables": total_payables,
                "pending_payments": pending_payments,
                "paid_amount": paid_amount,
            },
            "payables": clean_items,
        },
        "sources": [{"module": "treasury", "description": "Treasury payables", "record_count": len(all_payables)}],
        "ui_components": ui,
        "truncated": len(display_items) > len(clean_items),
    }


def get_fund_transfer_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    rows = list(
        db.fund_transfers.find(
            {},
            {
                "_id": 0,
                "id": 1,
                "transfer_number": 1,
                "transfer_date": 1,
                "from_bank_account_name": 1,
                "to_bank_account_name": 1,
                "transfer_amount": 1,
                "transaction_reference": 1,
                "remarks": 1,
            },
        ).sort("transfer_date", -1)
    )
    total_amount = round(sum(_parse_float(r.get("transfer_amount")) for r in rows), 2)
    clean_rows = sanitize_records(rows[:limit], limit=limit)

    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Total Internal Transfers", "value": total_amount, "currency": "INR", "subtitle": f"{len(rows)} transfer(s)", "tone": "blue"}
    ]
    if clean_rows:
        ui.append(
            {
                "type": "table",
                "title": f"Recent Fund Transfers ({len(rows)})",
                "columns": [
                    {"key": "transfer_number", "label": "Ref #"},
                    {"key": "transfer_date", "label": "Date"},
                    {"key": "from_account", "label": "From"},
                    {"key": "to_account", "label": "To"},
                    {"key": "amount", "label": "Amount"},
                ],
                "rows": [
                    {
                        "transfer_number": r.get("transfer_number", "-"),
                        "transfer_date": r.get("transfer_date", "-"),
                        "from_account": r.get("from_bank_account_name", "-"),
                        "to_account": r.get("to_bank_account_name", "-"),
                        "amount": f"INR {_parse_float(r.get('transfer_amount')):,.2f}",
                    }
                    for r in clean_rows
                ],
            }
        )

    return {
        "module": "treasury",
        "data": {
            "total_transfers": len(rows),
            "total_transfer_amount": total_amount,
            "transfers": clean_rows,
        },
        "sources": [{"module": "treasury", "description": "Internal fund transfers", "record_count": len(rows)}],
        "ui_components": ui,
        "truncated": len(rows) > len(clean_rows),
    }


def get_loan_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    loans = list(
        db.loan_accounts.find(
            {},
            {
                "_id": 0,
                "id": 1,
                "loan_account_number": 1,
                "provider_type": 1,
                "provider_name": 1,
                "total_loan_amount": 1,
                "interest_rate": 1,
                "interest_type": 1,
                "tenure": 1,
                "tenure_unit": 1,
                "status": 1,
                "purpose": 1,
            },
        ).sort("created_at", -1)
    )
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    enriched = []
    for loan in loans:
        lid = loan["id"]
        disbursed = sum(
            _parse_float(d.get("amount"))
            for d in db.loan_disbursements.find({"loan_id": lid, "status": "Posted"}, {"_id": 0, "amount": 1})
        )
        principal_repaid = 0.0
        for sched in db.loan_repayment_schedules.find(
            {"loan_id": lid, "status": {"$in": ["Paid", "Partially Paid"]}},
            {"_id": 0, "paid_amount": 1, "total_amount": 1, "principal_amount": 1},
        ):
            paid_amt = _parse_float(sched.get("paid_amount"))
            total_due = _parse_float(sched.get("total_amount"))
            principal = _parse_float(sched.get("principal_amount"))
            if total_due > 0 and paid_amt > 0:
                principal_repaid += min(principal, principal * min(paid_amt / total_due, 1.0))
        loan["total_disbursed_amount"] = round(disbursed, 2)
        loan["total_principal_repaid"] = round(principal_repaid, 2)
        loan["outstanding_balance"] = round(max(0.0, disbursed - principal_repaid), 2)
        enriched.append(loan)

    upcoming = db.loan_repayment_schedules.count_documents({"status": "Unpaid", "due_date": {"$gte": today_str}})
    overdue = db.loan_repayment_schedules.count_documents({"status": {"$in": ["Unpaid", "Partially Paid"]}, "due_date": {"$lt": today_str}})

    stats = {
        "active_loans": sum(1 for l in enriched if l.get("status") == "Active"),
        "total_loan_amount": round(sum(_parse_float(l.get("total_loan_amount")) for l in enriched if l.get("status") != "Cancelled"), 2),
        "total_disbursed_amount": round(sum(l["total_disbursed_amount"] for l in enriched), 2),
        "outstanding_loan_balance": round(sum(l["outstanding_balance"] for l in enriched), 2),
        "upcoming_repayments": upcoming,
        "overdue_repayments": overdue,
    }
    clean_loans = sanitize_records(enriched[:limit], limit=limit)

    return {
        "module": "treasury",
        "data": {"stats": stats, "loans": clean_loans},
        "sources": [{"module": "treasury", "description": "Treasury loan accounts & schedules", "record_count": len(enriched)}],
        "ui_components": [
            {"type": "kpi", "title": "Active Loans", "value": stats["active_loans"], "tone": "blue"},
            {"type": "kpi", "title": "Outstanding Loan Balance", "value": stats["outstanding_loan_balance"], "currency": "INR", "tone": "amber"},
            {"type": "kpi", "title": "Overdue Repayments", "value": overdue, "tone": "red" if overdue else "green"},
        ],
        "truncated": len(enriched) > len(clean_loans),
    }


def get_stakeholder_payout_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("status"):
        query["status"] = args["status"]

    receipts = list(
        db.stakeholder_payout_receipts.find(
            query,
            {
                "_id": 0,
                "id": 1,
                "payout_number": 1,
                "recipient_type": 1,
                "recipient_name": 1,
                "stakeholder_name": 1,
                "partner_name": 1,
                "payout_type": 1,
                "payout_date": 1,
                "amount": 1,
                "paid_amount": 1,
                "outstanding_amount": 1,
                "status": 1,
            },
        ).sort("created_at", -1)
    )
    for r in receipts:
        if not r.get("recipient_name"):
            r["recipient_name"] = r.get("partner_name") or r.get("stakeholder_name") or "Recipient"

    pending_receipts = [
        r for r in receipts
        if str(r.get("status") or "").startswith("Pending") or r.get("status") in {"Approved", "Partially Paid"}
    ]
    total_pending = round(sum(_parse_float(r.get("outstanding_amount") or r.get("amount")) for r in pending_receipts), 2)
    total_paid = round(sum(_parse_float(r.get("paid_amount")) for r in receipts), 2)
    clean_receipts = sanitize_records(receipts[:limit], limit=limit)

    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Pending Stakeholder/CP Payouts", "value": total_pending, "currency": "INR", "subtitle": f"{len(pending_receipts)} pending/partial", "tone": "amber"},
        {"type": "kpi", "title": "Paid Payouts", "value": total_paid, "currency": "INR", "tone": "green"},
    ]
    if clean_receipts:
        ui.append(
            {
                "type": "table",
                "title": f"Stakeholder & Partner Payouts ({len(receipts)})",
                "columns": [
                    {"key": "payout_number", "label": "Payout #"},
                    {"key": "recipient_name", "label": "Recipient"},
                    {"key": "payout_type", "label": "Type"},
                    {"key": "status", "label": "Status"},
                    {"key": "amount", "label": "Amount"},
                ],
                "rows": [
                    {
                        "payout_number": r.get("payout_number", "-"),
                        "recipient_name": r.get("recipient_name", "-"),
                        "payout_type": r.get("payout_type", "-"),
                        "status": r.get("status", "-"),
                        "amount": f"INR {_parse_float(r.get('amount')):,.2f}",
                    }
                    for r in clean_receipts
                ],
            }
        )

    return {
        "module": "treasury",
        "data": {
            "total_payouts": len(receipts),
            "pending_count": len(pending_receipts),
            "total_pending_amount": total_pending,
            "total_paid_amount": total_paid,
            "payouts": clean_receipts,
        },
        "sources": [{"module": "treasury", "description": "Stakeholder and channel partner payout receipts", "record_count": len(receipts)}],
        "ui_components": ui,
        "truncated": len(receipts) > len(clean_receipts),
    }


def get_reserve_fund_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    reserve = _compute_company_fund_available(db)
    clause = reserve["clause"]
    ledger = list(
        db.treasury_payouts.find(
            {"payout_type": {"$in": ["Reserve Fund", "Reserve Expense", "Stakeholder Payout", "Channel Partner Payout"]}, **clause},
            {"_id": 0, "id": 1, "payout_type": 1, "amount": 1, "payout_date": 1, "description": 1, "status": 1, "created_at": 1},
        )
        .sort("created_at", -1)
        .limit(limit)
    )
    clean_ledger = sanitize_records(ledger, limit=limit)
    return {
        "module": "treasury",
        "data": {
            "currency": "INR",
            "reserve_accumulated": reserve["reserve_accumulated"],
            "reserve_spent": reserve["reserve_spent"],
            "reserve_available": reserve["reserve_available"],
            "recent_reserve_entries": clean_ledger,
        },
        "sources": [{"module": "treasury", "description": "Company reserve fund ledger", "record_count": len(clean_ledger)}],
        "ui_components": [
            {"type": "kpi", "title": "Reserve Accumulated", "value": reserve["reserve_accumulated"], "currency": "INR", "tone": "green"},
            {"type": "kpi", "title": "Reserve Spent", "value": reserve["reserve_spent"], "currency": "INR", "tone": "amber"},
            {"type": "kpi", "title": "Reserve Available", "value": reserve["reserve_available"], "currency": "INR", "tone": "blue"},
        ],
        "truncated": False,
    }


def register_treasury_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_treasury_overview",
            description="Get read-only treasury overview: reserve fund, shared revenue, stakeholder/partner payouts, pending payables, and bank liquidity.",
            module="treasury",
            required_permission="treasury",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_treasury_overview,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_bank_account_summary",
            description="Summarize company bank accounts and current balances (account numbers masked).",
            module="treasury",
            required_permission="treasury",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_bank_account_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_payables_summary",
            description="Summarize treasury payables (total, pending, paid) and list outstanding payables.",
            module="treasury",
            required_permission="treasury",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["Pending", "Partially Paid", "Paid", "Cancelled", "Reversed"]},
                },
                "required": [],
            },
            handler=get_payables_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_fund_transfer_summary",
            description="Summarize internal bank-to-bank fund transfers.",
            module="treasury",
            required_permission="treasury",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_fund_transfer_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_loan_summary",
            description="Summarize company loan portfolio, disbursed amounts, outstanding balances, and upcoming/overdue repayment schedules.",
            module="treasury",
            required_permission="treasury",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_loan_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_stakeholder_payout_summary",
            description="Summarize stakeholder and channel partner payout requests, approvals, and payment statuses.",
            module="treasury",
            required_permission="treasury",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "maxLength": 60},
                },
                "required": [],
            },
            handler=get_stakeholder_payout_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_reserve_fund_summary",
            description="Summarize company reserve fund inflows, expenses, available balance, and recent reserve ledger entries.",
            module="treasury",
            required_permission="treasury",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_reserve_fund_summary,
        )
    )
