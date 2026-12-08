"""Read-only CRM AI tools package and default registry builder."""

from ai.tools.registry import ToolRegistry


def build_default_registry() -> ToolRegistry:
    """Create and populate the allowlisted read-only CRM tool registry."""
    from ai.tools.sales import register_sales_tools
    from ai.tools.projects import register_project_tools
    from ai.tools.finance import register_finance_tools
    from ai.tools.treasury import register_treasury_tools
    from ai.tools.hr import register_hr_tools
    from ai.tools.dashboard import register_dashboard_tools

    registry = ToolRegistry()
    register_sales_tools(registry)
    register_project_tools(registry)
    register_finance_tools(registry)
    register_treasury_tools(registry)
    register_hr_tools(registry)
    register_dashboard_tools(registry)
    return registry
