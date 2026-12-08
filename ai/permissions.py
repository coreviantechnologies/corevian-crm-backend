"""Central permission and data-sanitization service for Corevian AI."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Set

from bson import ObjectId

ADMIN_ROLES = {"Admin", "System Administrator"}

HR_ALL_PERMISSION_KEYS = {
    "manage_employee_master",
    "manage_contract_employees",
    "manage_interns",
    "create_payroll",
    "edit_payroll",
    "approve_payroll",
    "post_salary_to_ledger",
    "view_hr_reports",
    "manage_hr_settings",
}

ALWAYS_STRIP_FIELDS = {
    "_id",
    "password",
    "password_hash",
    "vault_access_code",
    "vault_access_code_hash",
    "password_encrypted",
    "api_key",
    "secret_key",
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
    "private_key",
    "certificate",
    "token",
    "access_token",
    "refresh_token",
}

HR_SENSITIVE_FIELDS = {
    "pan",
    "id_proof",
    "bank_details",
    "salary_structure",
    "documents",
}

BANK_ACCOUNT_NUMBER_FIELDS = {"account_number"}

MAX_TEXT_FIELD_LENGTH = 500


class PermissionDeniedError(Exception):
    """Raised when a user attempts an action or data access they lack permission for."""

    def __init__(self, module: str, message: Optional[str] = None):
        self.module = module
        self.message = message or (
            f"You do not have permission to access {module} data."
        )
        super().__init__(self.message)


@dataclass(frozen=True)
class AIUserContext:
    user_id: int
    full_name: str
    email: str
    role_id: Optional[int]
    role_name: str
    is_admin: bool
    department: str
    employee_id: str
    employee_record_id: Optional[int]
    has_finance_access: bool
    has_treasury_access: bool
    has_hr_access: bool
    hr_permissions: Dict[str, Any]
    hr_self_service_enabled: bool
    can_view_all_hr: bool
    can_view_payroll: bool
    can_view_own_hr: bool
    accessible_modules: List[str]
    restricted_modules: List[str]

    def has_permission(self, permission: str) -> bool:
        if self.is_admin:
            return True
        if permission in {"sales", "projects", "claims_own", "cross_module"}:
            return True
        if permission == "finance":
            return self.has_finance_access
        if permission == "treasury":
            return self.has_treasury_access
        if permission == "hr_any":
            return self.has_hr_access or self.can_view_all_hr or self.can_view_own_hr
        if permission == "hr_all":
            return self.can_view_all_hr
        if permission == "hr_payroll":
            return self.can_view_payroll or self.can_view_own_hr
        return False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "full_name": self.full_name,
            "role_name": self.role_name,
            "department": self.department,
            "employee_id": self.employee_id,
            "accessible_modules": list(self.accessible_modules),
            "restricted_modules": list(self.restricted_modules),
            "can_view_all_hr": self.can_view_all_hr,
            "can_view_own_hr": self.can_view_own_hr,
        }


def _parse_hr_permissions(user: Dict[str, Any]) -> Dict[str, Any]:
    raw = user.get("hr_permissions") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    if user.get("has_hr_access"):
        raw = {**raw, "view_hr_module": True}
    return raw


def _find_matching_employee(db, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    user_id = str(user.get("id") or "")
    email = (user.get("email") or "").strip().lower()
    emp_code = (user.get("employee_id") or user.get("employee_code") or "").strip()
    clauses = []
    if user_id:
        clauses.append({"user_id": user.get("id")})
        clauses.append({"user_id": user_id})
        clauses.append({"employee_user_id": user.get("id")})
        clauses.append({"employee_user_id": user_id})
    if email:
        clauses.append({"email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}})
    if emp_code:
        clauses.append({"employee_id": emp_code})
    if not clauses:
        return None
    return db.hr_employees.find_one({"$or": clauses}, {"_id": 0})


def user_matches_hr_employee(user_ctx: AIUserContext, employee: Dict[str, Any]) -> bool:
    if not employee:
        return False
    uid = str(user_ctx.user_id or "")
    emp_uid = str(employee.get("user_id") or employee.get("employee_user_id") or "")
    emp_email = str(employee.get("email") or "").strip().lower()
    emp_code = str(employee.get("employee_id") or "").strip().lower()
    emp_name = str(employee.get("full_name") or "").strip().lower()
    return bool(
        (uid and emp_uid == uid)
        or (user_ctx.email and emp_email == user_ctx.email.lower())
        or (user_ctx.employee_id and emp_code == user_ctx.employee_id.lower())
        or (user_ctx.full_name and emp_name == user_ctx.full_name.lower())
    )


def user_matches_hr_payroll(db, user_ctx: AIUserContext, record: Dict[str, Any]) -> bool:
    if not record:
        return False
    emp_rec_id = record.get("employee_record_id")
    emp_code = record.get("employee_id")
    if emp_rec_id or emp_code:
        employee = db.hr_employees.find_one(
            {"$or": [{"id": emp_rec_id}, {"employee_id": emp_code}]}, {"_id": 0}
        )
        if employee and user_matches_hr_employee(user_ctx, employee):
            return True
    rec_email = str(record.get("employee_email") or "").strip().lower()
    rec_code = str(record.get("employee_id") or "").strip().lower()
    rec_name = str(record.get("employee_name") or "").strip().lower()
    return bool(
        (user_ctx.email and rec_email == user_ctx.email.lower())
        or (user_ctx.employee_id and rec_code == user_ctx.employee_id.lower())
        or (user_ctx.full_name and rec_name == user_ctx.full_name.lower())
    )


def build_user_context(db, user: Dict[str, Any]) -> AIUserContext:
    """Build a verified user context solely from server-side session & database."""
    role_doc = (
        db.roles.find_one({"id": user.get("role_id")}, {"_id": 0})
        if user.get("role_id") is not None
        else None
    )
    role_name = (role_doc or {}).get("name") or "Standard"
    is_admin = role_name in ADMIN_ROLES

    has_finance = bool(is_admin or user.get("has_finance_access"))
    has_treasury = bool(is_admin or user.get("has_treasury_access"))
    has_hr = bool(is_admin or user.get("has_hr_access"))
    hr_perms = _parse_hr_permissions(user)

    hr_settings = db.hr_settings.find_one({"setting_key": "module_settings"}, {"_id": 0}) or {}
    self_service_enabled = bool(hr_settings.get("self_access_enabled", False))

    can_view_all_hr = bool(
        is_admin or any(hr_perms.get(k) for k in HR_ALL_PERMISSION_KEYS)
    )
    can_view_payroll = bool(
        can_view_all_hr
        or hr_perms.get("view_salary_slips")
        or hr_perms.get("create_payroll")
        or hr_perms.get("edit_payroll")
        or hr_perms.get("approve_payroll")
    )
    can_view_own_hr = bool(is_admin or has_hr or self_service_enabled)

    linked_emp = _find_matching_employee(db, user)
    department = (
        user.get("department")
        or (linked_emp or {}).get("department")
        or ""
    )
    employee_id = (
        user.get("employee_id")
        or user.get("employee_code")
        or (linked_emp or {}).get("employee_id")
        or ""
    )
    employee_record_id = (linked_emp or {}).get("id")

    accessible = ["sales", "projects", "claims"]
    restricted = ["vault"]
    if has_finance:
        accessible.append("finance")
    else:
        restricted.append("finance")

    if has_treasury:
        accessible.append("treasury")
    else:
        restricted.append("treasury")

    if can_view_all_hr or can_view_own_hr:
        accessible.append("hr" if can_view_all_hr else "hr_self_service")
    else:
        restricted.append("hr")

    return AIUserContext(
        user_id=int(user["id"]),
        full_name=str(user.get("full_name") or user.get("email") or "User"),
        email=str(user.get("email") or ""),
        role_id=user.get("role_id"),
        role_name=role_name,
        is_admin=is_admin,
        department=str(department),
        employee_id=str(employee_id),
        employee_record_id=employee_record_id,
        has_finance_access=has_finance,
        has_treasury_access=has_treasury,
        has_hr_access=has_hr,
        hr_permissions=hr_perms,
        hr_self_service_enabled=self_service_enabled,
        can_view_all_hr=can_view_all_hr,
        can_view_payroll=can_view_payroll,
        can_view_own_hr=can_view_own_hr,
        accessible_modules=accessible,
        restricted_modules=restricted,
    )


def get_hidden_fields(db, user_ctx: AIUserContext, object_api_name: str) -> Set[str]:
    """Resolve field-level security hidden field api_names for the user's role."""
    if user_ctx.is_admin or user_ctx.role_id is None:
        return set()
    custom_obj = db.custom_objects.find_one({"api_name": object_api_name}, {"_id": 0, "id": 1})
    if not custom_obj:
        return set()
    fls_rows = list(
        db.field_level_security.find(
            {"role_id": user_ctx.role_id, "object_id": custom_obj["id"]},
            {"_id": 0, "field_id": 1, "can_view": 1},
        )
    )
    if not fls_rows:
        return set()
    hidden_field_ids = {row["field_id"] for row in fls_rows if not row.get("can_view")}
    if not hidden_field_ids:
        return set()
    fields = list(
        db.custom_fields.find(
            {"object_id": custom_obj["id"], "id": {"$in": list(hidden_field_ids)}},
            {"_id": 0, "api_name": 1},
        )
    )
    return {f["api_name"] for f in fields if f.get("api_name")}


def check_tool_permission(user_ctx: AIUserContext, required_permission: str, module_label: str):
    """Raise PermissionDeniedError if user_ctx lacks required_permission."""
    if not user_ctx.has_permission(required_permission):
        raise PermissionDeniedError(
            module_label,
            f"Access denied: your account ({user_ctx.role_name}) is not authorized to access {module_label} data.",
        )


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, str):
        if len(value) > MAX_TEXT_FIELD_LENGTH:
            return value[:MAX_TEXT_FIELD_LENGTH] + "…"
        return value
    if isinstance(value, list):
        return [_to_json_safe(v) for v in value[:25]]
    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items() if k not in ALWAYS_STRIP_FIELDS}
    return value


def mask_account_number(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 4:
        return "••••"
    return f"••••{raw[-4:]}"


def sanitize_record(
    record: Dict[str, Any],
    hidden_fields: Optional[Iterable[str]] = None,
    extra_strip: Optional[Iterable[str]] = None,
    mask_bank_numbers: bool = True,
) -> Dict[str, Any]:
    """Strip sensitive/hidden fields and convert values to safe JSON primitives."""
    blocked = set(ALWAYS_STRIP_FIELDS)
    if hidden_fields:
        blocked.update(hidden_fields)
    if extra_strip:
        blocked.update(extra_strip)

    cleaned: Dict[str, Any] = {}
    for key, value in (record or {}).items():
        if key in blocked or key.startswith("vault_"):
            continue
        if mask_bank_numbers and key in BANK_ACCOUNT_NUMBER_FIELDS and value:
            cleaned[key] = mask_account_number(value)
            continue
        cleaned[key] = _to_json_safe(value)
    return cleaned


def sanitize_records(
    records: Iterable[Dict[str, Any]],
    limit: int = 25,
    hidden_fields: Optional[Iterable[str]] = None,
    extra_strip: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    capped = list(records)[:limit]
    return [
        sanitize_record(r, hidden_fields=hidden_fields, extra_strip=extra_strip)
        for r in capped
    ]
