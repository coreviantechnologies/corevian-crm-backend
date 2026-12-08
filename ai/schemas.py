"""Strict JSON schema validator for AI tool arguments and UI response components."""

import re
from typing import Any, Dict, List, Optional, Tuple

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ALLOWED_COMPONENT_TYPES = {"kpi", "table", "chart", "list", "links"}


class SchemaValidationError(ValueError):
    """Raised when tool arguments fail strict schema validation."""


def validate_tool_arguments(schema: Dict[str, Any], arguments: Any) -> Dict[str, Any]:
    """Validate and normalize tool arguments against a JSON Schema dict.

    Rejects unknown keys (additionalProperties=False), enforces types,
    enums, min/max bounds, string lengths, and date formats.
    """
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise SchemaValidationError("Tool arguments must be a JSON object.")

    properties = schema.get("properties") or {}
    required = schema.get("required") or []

    for req_key in required:
        if req_key not in arguments or arguments[req_key] in (None, ""):
            raise SchemaValidationError(f"Missing required argument: '{req_key}'.")

    unknown_keys = [k for k in arguments.keys() if k not in properties]
    if unknown_keys:
        raise SchemaValidationError(
            f"Unsupported argument(s): {', '.join(sorted(unknown_keys))}."
        )

    validated: Dict[str, Any] = {}
    for key, prop in properties.items():
        if key not in arguments or arguments[key] is None:
            if "default" in prop:
                validated[key] = prop["default"]
            continue

        val = arguments[key]
        expected_type = prop.get("type")

        if expected_type == "string":
            if not isinstance(val, str):
                raise SchemaValidationError(f"Argument '{key}' must be a string.")
            val = val.strip()
            max_len = prop.get("maxLength", 200)
            if len(val) > max_len:
                raise SchemaValidationError(
                    f"Argument '{key}' exceeds maximum length of {max_len}."
                )
            min_len = prop.get("minLength", 0)
            if len(val) < min_len:
                raise SchemaValidationError(
                    f"Argument '{key}' must be at least {min_len} characters."
                )
            if prop.get("format") == "date" and val:
                if not DATE_RE.match(val):
                    raise SchemaValidationError(
                        f"Argument '{key}' must be in YYYY-MM-DD format."
                    )
            if "enum" in prop and val and val not in prop["enum"]:
                raise SchemaValidationError(
                    f"Argument '{key}' must be one of {prop['enum']}."
                )
            validated[key] = val

        elif expected_type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise SchemaValidationError(f"Argument '{key}' must be an integer.")
            if "minimum" in prop and val < prop["minimum"]:
                raise SchemaValidationError(
                    f"Argument '{key}' must be >= {prop['minimum']}."
                )
            if "maximum" in prop and val > prop["maximum"]:
                raise SchemaValidationError(
                    f"Argument '{key}' must be <= {prop['maximum']}."
                )
            validated[key] = val

        elif expected_type == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise SchemaValidationError(f"Argument '{key}' must be a number.")
            val = float(val)
            if "minimum" in prop and val < prop["minimum"]:
                raise SchemaValidationError(
                    f"Argument '{key}' must be >= {prop['minimum']}."
                )
            if "maximum" in prop and val > prop["maximum"]:
                raise SchemaValidationError(
                    f"Argument '{key}' must be <= {prop['maximum']}."
                )
            validated[key] = val

        elif expected_type == "boolean":
            if not isinstance(val, bool):
                raise SchemaValidationError(f"Argument '{key}' must be a boolean.")
            validated[key] = val

        else:
            raise SchemaValidationError(f"Unsupported schema type for '{key}'.")

    return validated


def validate_ui_component(component: Any) -> Optional[Dict[str, Any]]:
    """Validate and sanitize a structured UI component for the Vue renderer."""
    if not isinstance(component, dict):
        return None
    ctype = component.get("type")
    if ctype not in ALLOWED_COMPONENT_TYPES:
        return None

    if ctype == "kpi":
        title = str(component.get("title") or "").strip()[:120]
        if not title:
            return None
        item: Dict[str, Any] = {
            "type": "kpi",
            "title": title,
            "value": component.get("value", 0),
        }
        if component.get("currency"):
            item["currency"] = str(component["currency"])[:10]
        if component.get("subtitle"):
            item["subtitle"] = str(component["subtitle"])[:160]
        if component.get("tone") in {"blue", "green", "amber", "violet", "red"}:
            item["tone"] = component["tone"]
        return item

    if ctype == "table":
        columns = component.get("columns")
        rows = component.get("rows")
        if not isinstance(columns, list) or not isinstance(rows, list):
            return None
        safe_cols = [
            {"key": str(c["key"])[:64], "label": str(c.get("label") or c["key"])[:80]}
            for c in columns[:12]
            if isinstance(c, dict) and c.get("key")
        ]
        if not safe_cols:
            return None
        safe_rows = []
        for row in rows[:25]:
            if isinstance(row, dict):
                safe_row = {col["key"]: row.get(col["key"], "") for col in safe_cols}
                if isinstance(row.get("_link"), str) and row["_link"].startswith("/"):
                    safe_row["_link"] = row["_link"][:160]
                safe_rows.append(safe_row)
        return {
            "type": "table",
            "title": str(component.get("title") or "Results")[:120],
            "columns": safe_cols,
            "rows": safe_rows,
        }

    if ctype == "chart":
        chart_type = component.get("chart_type", "bar")
        if chart_type not in {"bar", "donut"}:
            chart_type = "bar"
        series = component.get("data")
        if not isinstance(series, list) or not series:
            return None
        safe_series = []
        for pt in series[:15]:
            if isinstance(pt, dict) and pt.get("label") is not None:
                try:
                    val = float(pt.get("value", 0))
                except (TypeError, ValueError):
                    val = 0.0
                safe_series.append(
                    {
                        "label": str(pt["label"])[:60],
                        "value": round(val, 2),
                        "display": str(pt.get("display") or "")[:60],
                    }
                )
        if not safe_series:
            return None
        out = {
            "type": "chart",
            "chart_type": chart_type,
            "title": str(component.get("title") or "Breakdown")[:120],
            "data": safe_series,
        }
        if component.get("currency"):
            out["currency"] = str(component["currency"])[:10]
        return out

    if ctype == "list":
        items = component.get("items")
        if not isinstance(items, list):
            return None
        safe_items = []
        for entry in items[:25]:
            if isinstance(entry, dict) and entry.get("label"):
                safe_entry = {
                    "label": str(entry["label"])[:120],
                    "value": str(entry.get("value") or "")[:120],
                    "meta": str(entry.get("meta") or "")[:120],
                }
                if isinstance(entry.get("to"), str) and entry["to"].startswith("/"):
                    safe_entry["to"] = entry["to"][:160]
                safe_items.append(safe_entry)
        return {
            "type": "list",
            "title": str(component.get("title") or "Summary")[:120],
            "items": safe_items,
        }

    if ctype == "links":
        links = component.get("links")
        if not isinstance(links, list):
            return None
        safe_links = [
            {
                "label": str(lnk.get("label") or "Open Record")[:100],
                "to": str(lnk["to"])[:160],
                "subtitle": str(lnk.get("subtitle") or "")[:120],
            }
            for lnk in links[:10]
            if isinstance(lnk, dict)
            and isinstance(lnk.get("to"), str)
            and lnk["to"].startswith("/")
        ]
        if not safe_links:
            return None
        return {
            "type": "links",
            "title": str(component.get("title") or "Related CRM Records")[:120],
            "links": safe_links,
        }

    return None


def validate_ui_components(components: List[Any]) -> List[Dict[str, Any]]:
    validated = []
    for comp in components or []:
        item = validate_ui_component(comp)
        if item is not None:
            validated.append(item)
    return validated[:12]
