"""Read-only Finance AI tools aligned with existing Finance Dashboard & GL logic."""

from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from ai.permissions import AIUserContext, get_hidden_fields, sanitize_records
from ai.tools.registry import ToolDefinition, ToolRegistry


def _parse_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _load_exchange_rate_config(db) -> Tuple[float, Optional[Dict[str, Any]]]:
    """Load exchange_rates from system_settings matching api_finance_dashboard()."""
    inr_rate = 95.0
    setting = db.system_settings.find_one({"key_name": "exchange_rates"}, {"_id": 0})
    if setting and setting.get("value"):
        try:
            rates_data = json.loads(setting["value"])
            inr_rate = float(rates_data.get("INR", {}).get("default", 95.0))
        except Exception:
            pass
    return inr_rate, setting


def _rate_for_date(date_str: Optional[str], inr_rate: float, setting: Optional[Dict[str, Any]]) -> float:
    month = date_str[:7] if date_str and len(date_str) >= 7 else ""
    current_rate = inr_rate
    if month and setting and setting.get("value"):
        try:
            rates_data = json.loads(setting["value"])
            monthly_rates = rates_data.get("INR", {}).get("monthly", {})
            if month in monthly_rates:
                current_rate = float(monthly_rates[month])
        except Exception:
            pass
    return current_rate


def _convert_amount_pair(
    amount: float,
    currency: str,
    date_str: Optional[str],
    inr_rate: float,
    setting: Optional[Dict[str, Any]],
) -> Tuple[float, float]:
    """Exact match to api_finance_dashboard() USD/INR normalization."""
    rate = _rate_for_date(date_str, inr_rate, setting)
    cur = currency or "USD"
    if cur == "USD":
        return amount, amount * rate
    if cur == "INR":
        return (amount / rate if rate else 0.0), amount
    return amount, amount * rate


def _convert_to_usd_gl(
    amount: float,
    currency: str,
    date_str: Optional[str],
    inr_rate: float,
    setting: Optional[Dict[str, Any]],
) -> float:
    """Exact match to convert_to_usd() in api_gl_report()."""
    if not currency or currency == "USD":
        return amount
    rate = _rate_for_date(date_str, inr_rate, setting)
    return amount / rate if rate else 0.0


def _date_filter_query(start_date: Optional[str], end_date: Optional[str], field: str = "date") -> Dict[str, Any]:
    if start_date and end_date:
        return {field: {"$gte": start_date, "$lte": end_date}}
    if start_date:
        return {field: {"$gte": start_date}}
    if end_date:
        return {field: {"$lte": end_date}}
    return {}


def get_finance_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    inr_rate, setting = _load_exchange_rate_config(db)
    start_date = args.get("start_date")
    end_date = args.get("end_date")

    tx_query: Dict[str, Any] = {"status": {"$ne": "Reversed"}}
    if start_date or end_date:
        date_clause = _date_filter_query(start_date, end_date, "transaction_date")
        alt_clause = _date_filter_query(start_date, end_date, "date")
        tx_query["$or"] = [date_clause, alt_clause]

    transactions = list(
        db.transactions.find(
            tx_query,
            {"_id": 0, "type": 1, "amount": 1, "total_amount": 1, "currency": 1, "transaction_date": 1, "date": 1},
        )
    )

    total_revenue_usd = 0.0
    total_revenue_inr = 0.0
    total_expenses_usd = 0.0
    total_expenses_inr = 0.0

    for tx in transactions:
        amount = _parse_float(tx.get("total_amount") or tx.get("amount"))
        currency = tx.get("currency", "USD")
        tx_date = tx.get("transaction_date") or tx.get("date")
        amt_usd, amt_inr = _convert_amount_pair(amount, currency, str(tx_date or ""), inr_rate, setting)
        tx_type = tx.get("type")
        if tx_type in ("Credit", "Income"):
            total_revenue_usd += amt_usd
            total_revenue_inr += amt_inr
        elif tx_type in ("Debit", "Expense"):
            total_expenses_usd += amt_usd
            total_expenses_inr += amt_inr

    unpaid_invoices_count = db.invoices.count_documents({"status": {"$in": ["Draft", "Sent", "Partially Paid"]}})
    net_profit_usd = total_revenue_usd - total_expenses_usd
    net_profit_inr = total_revenue_inr - total_expenses_inr

    period_label = (
        f"{start_date or 'Beginning'} to {end_date or 'Present'}"
        if (start_date or end_date)
        else "All recorded non-reversed transactions"
    )

    return {
        "module": "finance",
        "data": {
            "period": period_label,
            "exchange_rate_inr_per_usd": inr_rate,
            "transaction_count": len(transactions),
            "metrics": {
                "total_revenue_usd": round(total_revenue_usd, 2),
                "total_expenses_usd": round(total_expenses_usd, 2),
                "net_profit_usd": round(net_profit_usd, 2),
                "total_revenue_inr": round(total_revenue_inr, 2),
                "total_expenses_inr": round(total_expenses_inr, 2),
                "net_profit_inr": round(net_profit_inr, 2),
                "unpaid_invoices": unpaid_invoices_count,
            },
        },
        "sources": [
            {"module": "finance", "description": "Non-reversed finance transactions", "record_count": len(transactions)},
            {"module": "finance", "description": "Unpaid invoices", "record_count": unpaid_invoices_count},
        ],
        "ui_components": [
            {"type": "kpi", "title": "Total Revenue (INR)", "value": round(total_revenue_inr, 2), "currency": "INR", "subtitle": period_label, "tone": "green"},
            {"type": "kpi", "title": "Total Expenses (INR)", "value": round(total_expenses_inr, 2), "currency": "INR", "subtitle": period_label, "tone": "amber"},
            {"type": "kpi", "title": "Net Profit (INR)", "value": round(net_profit_inr, 2), "currency": "INR", "subtitle": f"USD {net_profit_usd:,.2f}", "tone": "blue"},
            {"type": "kpi", "title": "Unpaid Invoices", "value": unpaid_invoices_count, "tone": "violet"},
        ],
        "truncated": False,
    }


def get_invoice_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("status"):
        query["status"] = args["status"]
    if args.get("customer_id") is not None:
        query["customer_id"] = args["customer_id"]

    invoices = list(
        db.invoices.find(
            query,
            {"_id": 0, "id": 1, "invoice_number": 1, "customer_id": 1, "status": 1, "currency": 1, "total_amount": 1, "amount_paid": 1, "issue_date": 1, "due_date": 1},
        )
    )

    by_currency: Dict[str, Dict[str, float]] = {}
    by_status: Dict[str, int] = {}
    for inv in invoices:
        status = inv.get("status") or "Draft"
        by_status[status] = by_status.get(status, 0) + 1
        if status == "Cancelled":
            continue
        cur = inv.get("currency") or "USD"
        bucket = by_currency.setdefault(cur, {"total_invoiced": 0.0, "total_collected": 0.0, "outstanding": 0.0, "count": 0})
        total = _parse_float(inv.get("total_amount"))
        paid = total if status == "Paid" else _parse_float(inv.get("amount_paid"))
        outstanding = max(0.0, total - paid)
        bucket["total_invoiced"] = round(bucket["total_invoiced"] + total, 2)
        bucket["total_collected"] = round(bucket["total_collected"] + paid, 2)
        bucket["outstanding"] = round(bucket["outstanding"] + outstanding, 2)
        bucket["count"] += 1

    kpis = []
    for cur, vals in list(by_currency.items())[:2]:
        kpis.append(
            {
                "type": "kpi",
                "title": f"Outstanding Invoices ({cur})",
                "value": vals["outstanding"],
                "currency": cur,
                "subtitle": f"Collected {vals['total_collected']:,.2f} of {vals['total_invoiced']:,.2f}",
                "tone": "amber",
            }
        )

    return {
        "module": "finance",
        "data": {
            "total_invoices": len(invoices),
            "counts_by_status": by_status,
            "totals_by_currency": by_currency,
        },
        "sources": [{"module": "finance", "description": "Sales invoices", "record_count": len(invoices)}],
        "ui_components": kpis,
        "truncated": False,
    }


def get_overdue_invoices(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    candidates = list(
        db.invoices.find(
            {
                "status": {"$nin": ["Paid", "Cancelled"]},
                "due_date": {"$ne": None, "$lt": today_str},
            },
            {
                "_id": 0,
                "id": 1,
                "invoice_number": 1,
                "customer_id": 1,
                "issue_date": 1,
                "due_date": 1,
                "total_amount": 1,
                "amount_paid": 1,
                "currency": 1,
                "status": 1,
            },
        ).sort("due_date", 1)
    )

    overdue = []
    outstanding_by_currency: Dict[str, float] = {}
    for inv in candidates:
        due_str = str(inv.get("due_date") or "").strip()[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", due_str) or due_str >= today_str:
            continue
        total = _parse_float(inv.get("total_amount"))
        paid = _parse_float(inv.get("amount_paid"))
        balance = round(max(0.0, total - paid), 2)
        if balance <= 0.01:
            continue
        cur = inv.get("currency") or "USD"
        outstanding_by_currency[cur] = round(outstanding_by_currency.get(cur, 0.0) + balance, 2)
        inv["outstanding_amount"] = balance
        overdue.append(inv)

    total_overdue = len(overdue)
    capped = overdue[:limit]
    cust_ids = [inv.get("customer_id") for inv in capped if inv.get("customer_id") is not None]
    cust_map = (
        {c["id"]: c.get("company_name") for c in db.customers.find({"id": {"$in": list(set(cust_ids))}}, {"_id": 0, "id": 1, "company_name": 1})}
        if cust_ids
        else {}
    )
    for inv in capped:
        if inv.get("customer_id") in cust_map:
            inv["customer_name"] = cust_map[inv["customer_id"]]

    clean_overdue = sanitize_records(capped, limit=limit)
    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Overdue Invoices", "value": total_overdue, "subtitle": f"As of {today_str}", "tone": "red" if total_overdue else "green"}
    ]
    for cur, amt in list(outstanding_by_currency.items())[:2]:
        ui.append({"type": "kpi", "title": f"Overdue Balance ({cur})", "value": amt, "currency": cur, "subtitle": f"As of {today_str}", "tone": "amber"})
    if clean_overdue:
        ui.append(
            {
                "type": "table",
                "title": f"Overdue Invoices ({total_overdue})",
                "columns": [
                    {"key": "invoice_number", "label": "Invoice #"},
                    {"key": "customer_name", "label": "Customer"},
                    {"key": "due_date", "label": "Due Date"},
                    {"key": "status", "label": "Status"},
                    {"key": "outstanding", "label": "Outstanding"},
                ],
                "rows": [
                    {
                        "invoice_number": i.get("invoice_number", "-"),
                        "customer_name": i.get("customer_name", "-"),
                        "due_date": i.get("due_date", "-"),
                        "status": i.get("status", "-"),
                        "outstanding": f"{i.get('currency', 'USD')} {_parse_float(i.get('outstanding_amount')):,.2f}",
                        "_link": f"/finance/invoices/{i['id']}" if i.get("id") is not None else "",
                    }
                    for i in clean_overdue
                ],
            }
        )

    return {
        "module": "finance",
        "data": {
            "as_of": today_str,
            "total_overdue_count": total_overdue,
            "returned_count": len(clean_overdue),
            "outstanding_by_currency": outstanding_by_currency,
            "invoices": clean_overdue,
        },
        "sources": [{"module": "finance", "description": "Overdue unpaid invoices", "record_count": total_overdue}],
        "ui_components": ui,
        "truncated": total_overdue > len(clean_overdue),
    }


def get_transaction_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {"status": {"$ne": "Reversed"}}
    if args.get("type") in {"Income", "Expense"}:
        if args["type"] == "Income":
            query["type"] = {"$in": ["Income", "Credit"]}
        else:
            query["type"] = {"$in": ["Expense", "Debit"]}
    start_date = args.get("start_date")
    end_date = args.get("end_date")
    if start_date or end_date:
        query["$or"] = [
            _date_filter_query(start_date, end_date, "transaction_date"),
            _date_filter_query(start_date, end_date, "date"),
        ]

    total_matching = db.transactions.count_documents(query)
    rows = list(
        db.transactions.find(
            query,
            {
                "_id": 0,
                "id": 1,
                "transaction_date": 1,
                "date": 1,
                "type": 1,
                "category": 1,
                "description": 1,
                "amount": 1,
                "total_amount": 1,
                "currency": 1,
                "status": 1,
                "reference": 1,
            },
        )
        .sort("transaction_date", -1)
        .limit(limit)
    )
    hidden = get_hidden_fields(db, user_ctx, "transactions")
    clean_rows = sanitize_records(rows, limit=limit, hidden_fields=hidden)

    agg = list(
        db.transactions.aggregate(
            [
                {"$match": query},
                {
                    "$group": {
                        "_id": {"type": "$type", "currency": {"$ifNull": ["$currency", "INR"]}},
                        "count": {"$sum": 1},
                        "total": {"$sum": {"$ifNull": ["$total_amount", {"$ifNull": ["$amount", 0]}]}},
                    }
                },
                {"$project": {"_id": 0, "type": "$_id.type", "currency": "$_id.currency", "count": 1, "total": 1}},
            ]
        )
    )

    return {
        "module": "finance",
        "data": {
            "total_matching": total_matching,
            "returned_count": len(clean_rows),
            "summary_by_type_currency": agg,
            "recent_transactions": clean_rows,
        },
        "sources": [{"module": "finance", "description": "Finance transactions", "record_count": total_matching}],
        "ui_components": [],
        "truncated": total_matching > len(clean_rows),
    }


def get_expense_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    start_date = args.get("start_date")
    end_date = args.get("end_date")
    if args.get("this_month") and not start_date and not end_date:
        now = datetime.now(timezone.utc)
        start_date = now.strftime("%Y-%m-01")
        end_date = now.strftime("%Y-%m-%d")

    query: Dict[str, Any] = {
        "status": {"$ne": "Reversed"},
        "type": {"$in": ["Debit", "Expense"]},
    }
    if start_date or end_date:
        query["$or"] = [
            _date_filter_query(start_date, end_date, "transaction_date"),
            _date_filter_query(start_date, end_date, "date"),
        ]

    expenses = list(
        db.transactions.find(
            query,
            {"_id": 0, "id": 1, "category": 1, "currency": 1, "amount": 1, "total_amount": 1, "transaction_date": 1, "date": 1},
        )
    )
    inr_rate, setting = _load_exchange_rate_config(db)
    total_usd = 0.0
    total_inr = 0.0
    by_category: Dict[str, float] = {}

    for tx in expenses:
        amt = _parse_float(tx.get("total_amount") or tx.get("amount"))
        cur = tx.get("currency", "USD")
        tx_date = tx.get("transaction_date") or tx.get("date")
        u, i = _convert_amount_pair(amt, cur, str(tx_date or ""), inr_rate, setting)
        total_usd += u
        total_inr += i
        cat = tx.get("category") or "Uncategorized"
        by_category[cat] = round(by_category.get(cat, 0.0) + i, 2)

    sorted_cats = sorted(by_category.items(), key=lambda x: x[1], reverse=True)[:10]
    period_label = f"{start_date or 'Beginning'} to {end_date or 'Present'}" if (start_date or end_date) else "All periods"

    ui = [
        {"type": "kpi", "title": "Total Expenses (INR)", "value": round(total_inr, 2), "currency": "INR", "subtitle": period_label, "tone": "amber"},
        {"type": "kpi", "title": "Total Expenses (USD)", "value": round(total_usd, 2), "currency": "USD", "subtitle": period_label, "tone": "blue"},
    ]
    if sorted_cats:
        ui.append(
            {
                "type": "chart",
                "chart_type": "bar",
                "title": "Expenses by Category (INR)",
                "currency": "INR",
                "data": [{"label": c, "value": v, "display": f"INR {v:,.2f}"} for c, v in sorted_cats],
            }
        )

    return {
        "module": "finance",
        "data": {
            "period": period_label,
            "expense_count": len(expenses),
            "total_expenses_inr": round(total_inr, 2),
            "total_expenses_usd": round(total_usd, 2),
            "by_category_inr": [{"category": c, "amount_inr": v} for c, v in sorted_cats],
        },
        "sources": [{"module": "finance", "description": "Expense transactions", "record_count": len(expenses)}],
        "ui_components": ui,
        "truncated": False,
    }


def get_vendor_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    vendors = list(
        db.vendors.find(
            {},
            {"_id": 0, "id": 1, "name": 1, "contact_person": 1, "category": 1, "supplier_category": 1, "payment_terms": 1},
        )
    )
    hidden = get_hidden_fields(db, user_ctx, "vendors")

    spend_by_vendor: Dict[int, float] = {}
    for tx in db.transactions.find(
        {"vendor_id": {"$ne": None}, "status": {"$ne": "Reversed"}, "type": {"$in": ["Debit", "Expense"]}},
        {"_id": 0, "vendor_id": 1, "total_amount": 1, "amount": 1},
    ):
        vid = tx.get("vendor_id")
        if vid is not None:
            spend_by_vendor[vid] = spend_by_vendor.get(vid, 0.0) + _parse_float(tx.get("total_amount") or tx.get("amount"))

    outstanding_by_name: Dict[str, float] = {}
    for p in db.payables.find(
        {"status": {"$in": ["Pending", "Partially Paid"]}},
        {"_id": 0, "party_name": 1, "outstanding_amount": 1},
    ):
        pname = (p.get("party_name") or "").strip().lower()
        if pname:
            outstanding_by_name[pname] = outstanding_by_name.get(pname, 0.0) + _parse_float(p.get("outstanding_amount"))

    enriched = []
    for v in vendors:
        vid = v.get("id")
        vname = (v.get("name") or "").strip()
        v["recorded_spend"] = round(spend_by_vendor.get(vid, 0.0), 2)
        v["outstanding_payable"] = round(outstanding_by_name.get(vname.lower(), 0.0), 2)
        enriched.append(v)

    enriched.sort(key=lambda item: (item["outstanding_payable"], item["recorded_spend"]), reverse=True)
    clean_vendors = sanitize_records(enriched[:limit], limit=limit, hidden_fields=hidden)

    ui = []
    if clean_vendors:
        ui.append(
            {
                "type": "table",
                "title": f"Vendors Summary ({len(vendors)} total)",
                "columns": [
                    {"key": "name", "label": "Vendor"},
                    {"key": "category", "label": "Category"},
                    {"key": "recorded_spend", "label": "Recorded Spend"},
                    {"key": "outstanding_payable", "label": "Outstanding Payable"},
                ],
                "rows": [
                    {
                        "name": v.get("name", "-"),
                        "category": v.get("category", "-"),
                        "recorded_spend": f"{_parse_float(v.get('recorded_spend')):,.2f}",
                        "outstanding_payable": f"{_parse_float(v.get('outstanding_payable')):,.2f}",
                        "_link": f"/finance/vendors/{v['id']}" if v.get("id") is not None else "",
                    }
                    for v in clean_vendors
                ],
            }
        )

    return {
        "module": "finance",
        "data": {
            "total_vendors": len(vendors),
            "returned_count": len(clean_vendors),
            "vendors": clean_vendors,
        },
        "sources": [{"module": "finance", "description": "Vendors & linked spend/payables", "record_count": len(vendors)}],
        "ui_components": ui,
        "truncated": len(vendors) > len(clean_vendors),
    }


def get_general_ledger_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    inr_rate, setting = _load_exchange_rate_config(db)
    start_date = args.get("start_date")
    end_date = args.get("end_date")
    account_id = args.get("account_id")

    opening_balance = 0.0
    if start_date:
        open_q: Dict[str, Any] = {"date": {"$lt": start_date}, "status": {"$ne": "Reversed"}}
        if account_id is not None:
            open_q["account_id"] = account_id
        for t in db.transactions.find(open_q, {"_id": 0, "type": 1, "amount": 1, "total_amount": 1, "currency": 1, "transaction_date": 1, "date": 1}):
            amt = _parse_float(t.get("total_amount") or t.get("amount"))
            amt_usd = _convert_to_usd_gl(amt, t.get("currency", "USD"), str(t.get("transaction_date") or t.get("date") or ""), inr_rate, setting)
            if t.get("type") == "Income":
                opening_balance += amt_usd
            else:
                opening_balance -= amt_usd

    period_q: Dict[str, Any] = {"status": {"$ne": "Reversed"}}
    if account_id is not None:
        period_q["account_id"] = account_id
    if start_date or end_date:
        period_q.update(_date_filter_query(start_date, end_date, "date"))

    period_txns = list(
        db.transactions.find(
            period_q,
            {"_id": 0, "type": 1, "amount": 1, "total_amount": 1, "currency": 1, "transaction_date": 1, "date": 1},
        )
    )

    salary_q = _date_filter_query(start_date, end_date, "transaction_date") if (start_date or end_date) else {}
    salary_txns = list(
        db.hr_salary_transactions.find(
            salary_q,
            {"_id": 0, "account_id": 1, "amount": 1, "total_amount": 1, "currency": 1, "transaction_date": 1, "created_at": 1},
        )
    )

    total_credits = 0.0
    total_debits = 0.0
    running_balance = opening_balance
    entry_count = 0

    for t in period_txns:
        amt = _parse_float(t.get("total_amount") or t.get("amount"))
        amt_usd = _convert_to_usd_gl(amt, t.get("currency", "USD"), str(t.get("transaction_date") or t.get("date") or ""), inr_rate, setting)
        if t.get("type") == "Income":
            total_credits += amt_usd
            running_balance += amt_usd
        else:
            total_debits += amt_usd
            running_balance -= amt_usd
        entry_count += 1

    for st in salary_txns:
        if account_id is not None and st.get("account_id") != account_id:
            continue
        amt = _parse_float(st.get("total_amount") or st.get("amount"))
        txn_date = st.get("transaction_date") or str(st.get("created_at", ""))[:10]
        amt_usd = _convert_to_usd_gl(amt, st.get("currency") or "INR", str(txn_date), inr_rate, setting)
        total_debits += amt_usd
        running_balance -= amt_usd
        entry_count += 1

    accounts_count = db.accounts.count_documents({"is_active": {"$ne": 0}})

    return {
        "module": "finance",
        "data": {
            "currency": "USD (normalized per General Ledger report)",
            "period": f"{start_date or 'Beginning'} to {end_date or 'Present'}",
            "active_gl_accounts": accounts_count,
            "entry_count": entry_count,
            "opening_balance_usd": round(opening_balance, 2),
            "total_credits_usd": round(total_credits, 2),
            "total_debits_usd": round(total_debits, 2),
            "closing_balance_usd": round(running_balance, 2),
        },
        "sources": [{"module": "finance", "description": "General Ledger entries (transactions + salary postings)", "record_count": entry_count}],
        "ui_components": [
            {"type": "kpi", "title": "GL Total Credits", "value": round(total_credits, 2), "currency": "USD", "tone": "green"},
            {"type": "kpi", "title": "GL Total Debits", "value": round(total_debits, 2), "currency": "USD", "tone": "amber"},
            {"type": "kpi", "title": "GL Closing Balance", "value": round(running_balance, 2), "currency": "USD", "tone": "blue"},
        ],
        "truncated": False,
    }


def register_finance_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_finance_summary",
            description="Get financial dashboard summary (revenue, expenses, net profit in USD and INR, unpaid invoices count).",
            module="finance",
            required_permission="finance",
            input_schema={
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "format": "date"},
                    "end_date": {"type": "string", "format": "date"},
                },
                "required": [],
            },
            handler=get_finance_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_invoice_summary",
            description="Summarize sales invoices by status and currency, including invoiced, collected, and outstanding totals.",
            module="finance",
            required_permission="finance",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "maxLength": 40},
                    "customer_id": {"type": "integer", "minimum": 1},
                },
                "required": [],
            },
            handler=get_invoice_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_overdue_invoices",
            description="List overdue unpaid/partially-paid invoices with total outstanding balance by currency.",
            module="finance",
            required_permission="finance",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_overdue_invoices,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_transaction_summary",
            description="Summarize finance ledger transactions with optional date range and Income/Expense filter.",
            module="finance",
            required_permission="finance",
            input_schema={
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["Income", "Expense"]},
                    "start_date": {"type": "string", "format": "date"},
                    "end_date": {"type": "string", "format": "date"},
                },
                "required": [],
            },
            handler=get_transaction_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_expense_summary",
            description="Summarize expenses in INR and USD by category for a date range or current month.",
            module="finance",
            required_permission="finance",
            input_schema={
                "type": "object",
                "properties": {
                    "this_month": {"type": "boolean", "default": False},
                    "start_date": {"type": "string", "format": "date"},
                    "end_date": {"type": "string", "format": "date"},
                },
                "required": [],
            },
            handler=get_expense_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_vendor_summary",
            description="Summarize vendors with recorded expense spend and outstanding payables.",
            module="finance",
            required_permission="finance",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_vendor_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_general_ledger_summary",
            description="Get General Ledger report summary (opening balance, credits, debits, closing balance in USD) for an optional date range and GL account.",
            module="finance",
            required_permission="finance",
            input_schema={
                "type": "object",
                "properties": {
                    "account_id": {"type": "integer", "minimum": 1},
                    "start_date": {"type": "string", "format": "date"},
                    "end_date": {"type": "string", "format": "date"},
                },
                "required": [],
            },
            handler=get_general_ledger_summary,
        )
    )
