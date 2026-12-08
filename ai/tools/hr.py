"""Read-only HR and Expense Claims AI tools with strict self-service isolation."""

import re
from typing import Any, Dict, List

from ai.permissions import (
    AIUserContext,
    HR_SENSITIVE_FIELDS,
    PermissionDeniedError,
    sanitize_record,
    sanitize_records,
    user_matches_hr_employee,
    user_matches_hr_payroll,
)
from ai.tools.registry import ToolDefinition, ToolRegistry

EMPLOYEE_SAFE_PROJECTION = {
    "_id": 0,
    "id": 1,
    "employee_id": 1,
    "full_name": 1,
    "email": 1,
    "employment_type": 1,
    "department": 1,
    "designation": 1,
    "date_of_joining": 1,
    "reporting_manager": 1,
    "work_location": 1,
    "status": 1,
    "user_id": 1,
    "employee_user_id": 1,
}

PAYROLL_SAFE_PROJECTION = {
    "_id": 0,
    "id": 1,
    "employee_record_id": 1,
    "employee_id": 1,
    "employee_name": 1,
    "employee_email": 1,
    "employment_type": 1,
    "department": 1,
    "designation": 1,
    "salary_month": 1,
    "salary_year": 1,
    "basic_salary": 1,
    "hra": 1,
    "allowances": 1,
    "bonus": 1,
    "reimbursement": 1,
    "deductions": 1,
    "tds": 1,
    "advance_adjustment": 1,
    "net_payable_salary": 1,
    "payment_status": 1,
    "payment_date": 1,
    "status": 1,
}


def _parse_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def get_hr_overview(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    total_employees = db.hr_employees.count_documents({})
    active_employees = db.hr_employees.count_documents({"status": "Active"})

    by_dept = list(
        db.hr_employees.aggregate(
            [
                {"$group": {"_id": {"$ifNull": ["$department", "Unassigned"]}, "count": {"$sum": 1}}},
                {"$project": {"_id": 0, "department": "$_id", "count": 1}},
                {"$sort": {"count": -1}},
            ]
        )
    )
    by_type = list(
        db.hr_employees.aggregate(
            [
                {"$group": {"_id": {"$ifNull": ["$employment_type", "Permanent Employee"]}, "count": {"$sum": 1}}},
                {"$project": {"_id": 0, "employment_type": "$_id", "count": 1}},
            ]
        )
    )

    payroll_count = db.hr_payroll.count_documents({})
    total_payroll_net = 0.0
    if user_ctx.can_view_payroll:
        agg = list(
            db.hr_payroll.aggregate(
                [{"$group": {"_id": None, "total_net": {"$sum": {"$ifNull": ["$net_payable_salary", 0]}}}}]
            )
        )
        total_payroll_net = round(_parse_float(agg[0]["total_net"]), 2) if agg else 0.0

    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Total Employees", "value": total_employees, "tone": "blue"},
        {"type": "kpi", "title": "Active Employees", "value": active_employees, "tone": "green"},
    ]
    if by_dept:
        ui.append(
            {
                "type": "chart",
                "chart_type": "bar",
                "title": "Employees by Department",
                "data": [{"label": d["department"], "value": d["count"], "display": f"{d['count']}"} for d in by_dept[:10]],
            }
        )

    return {
        "module": "hr",
        "data": {
            "total_employees": total_employees,
            "active_employees": active_employees,
            "by_department": by_dept,
            "by_employment_type": by_type,
            "payroll_records_count": payroll_count,
            "total_payroll_net_inr": total_payroll_net if user_ctx.can_view_payroll else None,
        },
        "sources": [{"module": "hr", "description": "HR employee & payroll summary", "record_count": total_employees}],
        "ui_components": ui,
        "truncated": False,
    }


def get_employee_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if args.get("department"):
        query["department"] = {"$regex": re.escape(args["department"]), "$options": "i"}
    if args.get("status"):
        query["status"] = args["status"]
    if args.get("employment_type"):
        query["employment_type"] = args["employment_type"]

    total_matching = db.hr_employees.count_documents(query)
    rows = list(db.hr_employees.find(query, EMPLOYEE_SAFE_PROJECTION).sort("full_name", 1).limit(limit))
    employees = sanitize_records(rows, limit=limit, extra_strip=HR_SENSITIVE_FIELDS)

    by_dept = list(
        db.hr_employees.aggregate(
            [
                {"$match": query} if query else {"$match": {}},
                {"$group": {"_id": {"$ifNull": ["$department", "Unassigned"]}, "count": {"$sum": 1}}},
                {"$project": {"_id": 0, "department": "$_id", "count": 1}},
                {"$sort": {"count": -1}},
            ]
        )
    )

    ui = []
    if employees:
        ui.append(
            {
                "type": "table",
                "title": f"Employees ({total_matching})",
                "columns": [
                    {"key": "employee_id", "label": "Emp ID"},
                    {"key": "full_name", "label": "Name"},
                    {"key": "department", "label": "Department"},
                    {"key": "designation", "label": "Designation"},
                    {"key": "status", "label": "Status"},
                ],
                "rows": [
                    {
                        "employee_id": e.get("employee_id", "-"),
                        "full_name": e.get("full_name", "-"),
                        "department": e.get("department", "-"),
                        "designation": e.get("designation", "-"),
                        "status": e.get("status", "-"),
                    }
                    for e in employees
                ],
            }
        )

    return {
        "module": "hr",
        "data": {
            "total_matching": total_matching,
            "returned_count": len(employees),
            "by_department": by_dept,
            "employees": employees,
        },
        "sources": [{"module": "hr", "description": "HR employees", "record_count": total_matching}],
        "ui_components": ui,
        "truncated": total_matching > len(employees),
    }


def get_payroll_summary(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    if not user_ctx.can_view_all_hr and not user_ctx.can_view_own_hr:
        raise PermissionDeniedError("hr", "You do not have permission to view payroll information.")

    query: Dict[str, Any] = {}
    if args.get("salary_month"):
        query["salary_month"] = args["salary_month"]
    if args.get("salary_year") is not None:
        query["salary_year"] = args["salary_year"]
    if args.get("payment_status"):
        query["payment_status"] = args["payment_status"]

    all_records = list(
        db.hr_payroll.find(query, PAYROLL_SAFE_PROJECTION).sort([("salary_year", -1), ("salary_month", -1)])
    )

    # Strict self-service isolation: non-HR-admin users ONLY see their own payroll rows.
    if not user_ctx.can_view_all_hr:
        records = [r for r in all_records if user_matches_hr_payroll(db, user_ctx, r)]
        scope = "self_only"
    else:
        records = all_records
        scope = "organization"

    total_net = round(sum(_parse_float(r.get("net_payable_salary")) for r in records), 2)
    paid_net = round(sum(_parse_float(r.get("net_payable_salary")) for r in records if r.get("payment_status") == "Paid"), 2)
    pending_net = round(sum(_parse_float(r.get("net_payable_salary")) for r in records if r.get("payment_status") != "Paid"), 2)

    clean_records = sanitize_records(records[:limit], limit=limit, extra_strip=HR_SENSITIVE_FIELDS)

    ui: List[Dict[str, Any]] = [
        {
            "type": "kpi",
            "title": "Your Net Payroll" if scope == "self_only" else "Total Net Payroll",
            "value": total_net,
            "currency": "INR",
            "subtitle": f"{len(records)} payroll record(s)",
            "tone": "blue",
        },
        {"type": "kpi", "title": "Paid Payroll", "value": paid_net, "currency": "INR", "tone": "green"},
    ]
    if clean_records:
        ui.append(
            {
                "type": "table",
                "title": "Payroll Records" if scope == "organization" else "Your Payroll History",
                "columns": [
                    {"key": "employee_name", "label": "Employee"},
                    {"key": "period", "label": "Period"},
                    {"key": "net_payable_salary", "label": "Net Salary"},
                    {"key": "payment_status", "label": "Payment"},
                    {"key": "status", "label": "Status"},
                ],
                "rows": [
                    {
                        "employee_name": r.get("employee_name", "-"),
                        "period": f"{r.get('salary_month', '')} {r.get('salary_year', '')}".strip(),
                        "net_payable_salary": f"INR {_parse_float(r.get('net_payable_salary')):,.2f}",
                        "payment_status": r.get("payment_status", "-"),
                        "status": r.get("status", "-"),
                    }
                    for r in clean_records
                ],
            }
        )

    return {
        "module": "hr",
        "data": {
            "scope": scope,
            "currency": "INR",
            "total_records": len(records),
            "total_net_payable": total_net,
            "paid_amount": paid_net,
            "pending_amount": pending_net,
            "records": clean_records,
        },
        "sources": [{"module": "hr", "description": "Your payroll records" if scope == "self_only" else "HR payroll records", "record_count": len(records)}],
        "ui_components": ui,
        "truncated": len(records) > len(clean_records),
    }


def get_employee_details(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    requested_emp_id = args.get("employee_id")
    requested_name = args.get("name")

    if not user_ctx.can_view_all_hr:
        if not user_ctx.can_view_own_hr:
            raise PermissionDeniedError("hr", "You do not have permission to access employee records.")
        # Self-service user: find only their own record.
        all_emps = list(db.hr_employees.find({}, EMPLOYEE_SAFE_PROJECTION))
        own_emp = next((e for e in all_emps if user_matches_hr_employee(user_ctx, e)), None)
        if not own_emp:
            return {
                "module": "hr",
                "data": {"found": False, "scope": "self_only", "employee": None},
                "sources": [{"module": "hr", "description": "Self-service employee profile", "record_count": 0}],
                "ui_components": [],
                "truncated": False,
            }
        # Reject if the user explicitly asked for a different employee.
        if requested_emp_id and requested_emp_id.lower() != str(own_emp.get("employee_id") or "").lower():
            raise PermissionDeniedError("hr", "Access denied: you can only view your own employee information.")
        if requested_name and requested_name.lower() not in str(own_emp.get("full_name") or "").lower():
            raise PermissionDeniedError("hr", "Access denied: you can only view your own employee information.")
        clean_emp = sanitize_record(own_emp, extra_strip=HR_SENSITIVE_FIELDS)
        return {
            "module": "hr",
            "data": {"found": True, "scope": "self_only", "employee": clean_emp},
            "sources": [{"module": "hr", "description": "Your employee profile", "record_count": 1}],
            "ui_components": [],
            "truncated": False,
        }

    # HR Admin / Manager lookup
    query: Dict[str, Any] = {}
    if requested_emp_id:
        query["employee_id"] = {"$regex": f"^{re.escape(requested_emp_id)}$", "$options": "i"}
    elif requested_name:
        query["full_name"] = {"$regex": re.escape(requested_name), "$options": "i"}
    else:
        all_emps = list(db.hr_employees.find({}, EMPLOYEE_SAFE_PROJECTION))
        own_emp = next((e for e in all_emps if user_matches_hr_employee(user_ctx, e)), None)
        if not own_emp:
            return {
                "module": "hr",
                "data": {"found": False, "employee": None},
                "sources": [{"module": "hr", "description": "Employee profile lookup", "record_count": 0}],
                "ui_components": [],
                "truncated": False,
            }
        return {
            "module": "hr",
            "data": {"found": True, "employee": sanitize_record(own_emp, extra_strip=HR_SENSITIVE_FIELDS)},
            "sources": [{"module": "hr", "description": "Employee profile", "record_count": 1}],
            "ui_components": [],
            "truncated": False,
        }

    matches = list(db.hr_employees.find(query, EMPLOYEE_SAFE_PROJECTION).limit(5))
    if not matches:
        return {
            "module": "hr",
            "data": {"found": False, "employee": None},
            "sources": [{"module": "hr", "description": "Employee lookup", "record_count": 0}],
            "ui_components": [],
            "truncated": False,
        }
    clean = sanitize_records(matches, limit=5, extra_strip=HR_SENSITIVE_FIELDS)
    if len(clean) == 1:
        return {
            "module": "hr",
            "data": {"found": True, "employee": clean[0]},
            "sources": [{"module": "hr", "description": "Employee profile", "record_count": 1}],
            "ui_components": [],
            "truncated": False,
        }
    return {
        "module": "hr",
        "data": {"ambiguous": True, "matches": clean},
        "sources": [{"module": "hr", "description": "Employee matches", "record_count": len(clean)}],
        "ui_components": [],
        "truncated": False,
    }


def get_pending_claims(db, user_ctx: AIUserContext, args: Dict[str, Any], limit: int) -> Dict[str, Any]:
    can_view_all = user_ctx.is_admin or user_ctx.has_finance_access
    query: Dict[str, Any] = {
        "status": {"$nin": ["Settled", "Cancelled", "Rejected"]}
    }
    if not can_view_all:
        query["created_by_id"] = user_ctx.user_id

    claims = list(
        db.expense_claims.find(
            query,
            {
                "_id": 0,
                "id": 1,
                "claim_number": 1,
                "employee_name": 1,
                "department": 1,
                "claim_date": 1,
                "expense_category": 1,
                "expense_description": 1,
                "total_claim_amount": 1,
                "amount": 1,
                "status": 1,
                "created_by_id": 1,
            },
        )
        .sort("claim_date", -1)
        .limit(limit)
    )

    pending_approvals_for_user = db.claim_approvals.count_documents(
        {"linked_user_id": user_ctx.user_id, "status": "Pending"}
    )
    total_matching = db.expense_claims.count_documents(query)
    total_amount = round(
        sum(_parse_float(c.get("total_claim_amount") or c.get("amount")) for c in claims), 2
    )
    clean_claims = sanitize_records(claims, limit=limit)

    ui: List[Dict[str, Any]] = [
        {"type": "kpi", "title": "Open Expense Claims", "value": total_matching, "subtitle": f"INR {total_amount:,.2f} shown", "tone": "amber"},
        {"type": "kpi", "title": "Awaiting Your Approval", "value": pending_approvals_for_user, "tone": "blue"},
    ]
    if clean_claims:
        ui.append(
            {
                "type": "table",
                "title": f"Pending Expense Claims ({total_matching})",
                "columns": [
                    {"key": "claim_number", "label": "Claim #"},
                    {"key": "employee_name", "label": "Employee"},
                    {"key": "expense_category", "label": "Category"},
                    {"key": "status", "label": "Status"},
                    {"key": "amount", "label": "Amount"},
                ],
                "rows": [
                    {
                        "claim_number": c.get("claim_number", "-"),
                        "employee_name": c.get("employee_name", "-"),
                        "expense_category": c.get("expense_category", "-"),
                        "status": c.get("status", "-"),
                        "amount": f"INR {_parse_float(c.get('total_claim_amount') or c.get('amount')):,.2f}",
                    }
                    for c in clean_claims
                ],
            }
        )

    return {
        "module": "hr",
        "data": {
            "scope": "organization" if can_view_all else "own_claims_only",
            "total_matching": total_matching,
            "awaiting_your_approval": pending_approvals_for_user,
            "total_amount_inr": total_amount,
            "claims": clean_claims,
        },
        "sources": [{"module": "claims", "description": "Open expense claims", "record_count": total_matching}],
        "ui_components": ui,
        "truncated": total_matching > len(clean_claims),
    }


def register_hr_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="get_hr_overview",
            description="Get organization-wide HR employee headcount by department, employment type, and payroll totals (requires HR management permissions).",
            module="hr",
            required_permission="hr_all",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_hr_overview,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_employee_summary",
            description="List and summarize HR employees by department, employment type, or status (requires HR management permissions).",
            module="hr",
            required_permission="hr_all",
            input_schema={
                "type": "object",
                "properties": {
                    "department": {"type": "string", "maxLength": 80},
                    "status": {"type": "string", "maxLength": 40},
                    "employment_type": {"type": "string", "maxLength": 60},
                },
                "required": [],
            },
            handler=get_employee_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_payroll_summary",
            description="Get payroll summary. HR-authorized users see organization payroll; self-service employees see only their own payroll records.",
            module="hr",
            required_permission="hr_payroll",
            input_schema={
                "type": "object",
                "properties": {
                    "salary_month": {"type": "string", "maxLength": 20},
                    "salary_year": {"type": "integer", "minimum": 2000, "maximum": 2100},
                    "payment_status": {"type": "string", "maxLength": 40},
                },
                "required": [],
            },
            handler=get_payroll_summary,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_employee_details",
            description="Get employee profile information. Self-service users can only query their own employee record.",
            module="hr",
            required_permission="hr_any",
            input_schema={
                "type": "object",
                "properties": {
                    "employee_id": {"type": "string", "maxLength": 40},
                    "name": {"type": "string", "maxLength": 100},
                },
                "required": [],
            },
            handler=get_employee_details,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_pending_claims",
            description="Get pending/open expense claims. Finance/Admin users see all claims; standard users see only their own claims and assigned approvals.",
            module="hr",
            required_permission="claims_own",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=get_pending_claims,
        )
    )
