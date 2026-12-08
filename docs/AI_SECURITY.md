# Corevian AI CRM – Security Specification

## 1. Security Controls Implemented

1. **Authentication Enforcement:**
   - Every `/api/ai/*` endpoint verifies `get_current_user()` from the server-side Flask `session["user_id"]` and returns HTTP `401` when unauthenticated.
   - `force_password_change_check` in `app.py` blocks AI endpoints (`403`) if the user has `requires_password_change=True`.
2. **Server-Side Authorization (`ai/permissions.py`):**
   - `AIUserContext` is constructed exclusively from `app_users`, `roles`, `hr_settings`, and `hr_employees` in MongoDB.
   - Frontend-supplied user IDs, roles, or permission claims are ignored.
   - Permissions are revalidated on every HTTP request and every tool call inside `ToolRegistry.execute()`.
   - `ToolRegistry.get_authorized_tool_specs(user_ctx)` only exposes authorized tools in Bedrock's `toolConfig`.
3. **Module, Record, and Field-Level Isolation:**
   - **Finance (`finance`)**: Blocked unless `is_admin` or `has_finance_access`.
   - **Treasury (`treasury`)**: Blocked unless `is_admin` or `has_treasury_access`.
   - **HR (`hr`)**: Organization-wide queries require `is_admin` or HR management/payroll permissions. Self-service users (`self_access_enabled`) are strictly filtered to their own `hr_employees` and `hr_payroll` records via `user_matches_hr_employee` / `user_matches_hr_payroll` and receive `403`/permission-denied if querying another employee.
   - **Expense Claims (`claims`)**: Non-finance users only see claims where `created_by_id == user_ctx.user_id`.
   - **Field-Level Security**: `get_hidden_fields()` queries `custom_objects`, `custom_fields`, and `field_level_security` and strips hidden fields before returning data to Claude.
   - **Vault Exclusion**: `vault_entries`, `vault_logs`, `password_hash`, `vault_access_code_hash`, and any `vault_*` fields are permanently excluded from all tools and stripped by `ALWAYS_STRIP_FIELDS`.
4. **No Arbitrary Queries or Code Execution:**
   - Claude can only invoke allowlisted Python tools in `ToolRegistry`.
   - Arguments are validated by `validate_tool_arguments()` (`additionalProperties=False`, strict types, enums, `YYYY-MM-DD` regex, numeric bounds, max lengths).
   - No `eval`, `exec`, dynamic MongoDB queries, or model-generated aggregation pipelines exist.
5. **Read-Only Guarantee:**
   - All tools have `read_only=True` and `AI_READ_ONLY=true` by default.
   - Treasury tools bypass mutating `api_treasury_dashboard`/`api_treasury_payables` side effects (`purge_*`, `normalize_*`, `sync_*`) and execute pure read-only aggregations.
6. **Prompt-Injection & XSS Protection:**
   - System prompt instructs Claude to treat CRM text fields (`notes`, `description`, `remarks`) strictly as untrusted data and refuse permission-bypass instructions.
   - Frontend `AIMessage.vue` and `AIResponseRenderer.vue` **never use `v-html`**. Component types are allowlisted (`kpi`, `table`, `chart`, `list`, `links`) and internal links must start with `/` (not `//` or `javascript:`).
7. **Input, Output, & Rate Limits:**
   - `AI_MAX_INPUT_LENGTH=2000`, `AI_MAX_TOOL_ROUNDS=5`, `AI_MAX_RESULT_RECORDS=25`, `AI_MAX_TOKENS=2048`, `AI_MAX_HISTORY_MESSAGES=20`.
   - Sliding-window per-user rate limiter (`AI_RATE_LIMIT_PER_MINUTE=30`).
8. **Conversation Ownership & Retention:**
   - Every conversation read, append, feedback, and delete filters by `{"conversation_id": ..., "user_id": user_ctx.user_id}`.
   - Tool traces in `ai_messages` persist only `{tool_name, status, record_count, duration_ms}` — never raw payroll, customer, or financial records.
   - Retention policy helper `prune_expired_conversations(db, retention_days=90)` supports 90-day cleanup.
9. **Safe Logging & Error Handling:**
   - AWS `ClientError` / `BotoCoreError` / `PyMongoError` exceptions are mapped to safe generic messages without stack traces, credentials, or internal query details.
