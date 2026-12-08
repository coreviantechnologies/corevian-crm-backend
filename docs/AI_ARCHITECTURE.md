# Corevian AI CRM – Architecture

## 1. High-Level Request Flow

```text
Vue 3 CRM UI (AIChatLauncher / AIChat / AIResponseRenderer)
  │  (Session cookie, JSON over /api/ai/* via src/api/client.js)
  ▼
Flask Blueprint (ai/routes.py: /api/ai/*)
  │  1. Authenticate session via get_current_user()
  │  2. Build verified AIUserContext from app_users, roles, hr_settings
  │  3. Check AI_ENABLED feature flag & per-user rate limit
  ▼
AI Orchestrator (ai/orchestrator.py)
  │  4. Load bounded conversation history (ai_conversations, ai_messages)
  │  5. Build controlled system prompt (ai/prompts.py)
  │  6. Filter toolConfig to user's authorized read-only tools
  ▼
BedrockService (ai/bedrock_client.py) ──► Amazon Bedrock Converse API (ap-south-1)
  ▲                                            │
  │  9. Return sanitized toolResult JSON       │ 7. Model emits toolUse blocks
  └────────────────────────────────────────────▼
ToolRegistry (ai/tools/registry.py)
  │  8a. Verify tool name in allowlist
  │  8b. Re-validate user permission for tool's module
  │  8c. Validate arguments against strict JSON schema (ai/schemas.py)
  │  8d. Execute developer-controlled read-only PyMongo query
  │  8e. Apply FLS (field_level_security), redact secrets, cap to AI_MAX_RESULT_RECORDS
  ▼
Existing MongoDB Collections (read-only) + ai_conversations / ai_messages
  ▼
Response Formatter (ai/response_formatter.py)
  │  Produces final text + schema-validated UI components (kpi, table, chart, list, links)
  ▼
Vue 3 AIResponseRenderer (zero v-html, strict component allowlist)
```

---

## 2. Backend Module Layout (`ai/`)

- `ai/config.py`: Loads `AIConfig` from environment variables (`AI_ENABLED=false` default, `AWS_REGION=ap-south-1`, `BEDROCK_MODEL_ID=in.anthropic.claude-sonnet-5`, timeouts, limits).
- `ai/bedrock_client.py`: Caches a reusable `boto3.client("bedrock-runtime")` with `Config(connect_timeout=5, read_timeout=90, retries={"max_attempts": 3, "mode": "standard"})` and maps AWS SDK errors into safe `BedrockError` objects.
- `ai/permissions.py`: Builds `AIUserContext`, enforces module/record/HR-self-service permissions, resolves `field_level_security`, masks bank account numbers, and strips secret/PII fields.
- `ai/schemas.py`: Enforces strict argument schemas (`additionalProperties=False`) and validates UI component structures (`kpi`, `table`, `chart`, `list`, `links`).
- `ai/prompts.py`: Generates the read-only, anti-injection, grounded system prompt.
- `ai/conversation_store.py`: Manages `ai_conversations`, `ai_messages`, and `ai_feedback` scoped strictly by `user_id`, with MongoDB indexes and 90-day retention pruning (`prune_expired_conversations`).
- `ai/response_formatter.py`: Assembles the `/api/ai/chat` response payload with verified `sources` and `ui_components`.
- `ai/orchestrator.py`: Executes the bounded Converse API tool-use loop (max `AI_MAX_TOOL_ROUNDS=5`), per-user sliding-window rate limiting, and telemetry logging.
- `ai/routes.py`: Exposes `/api/ai/context`, `/api/ai/chat`, `/api/ai/conversations`, `/api/ai/conversations/<id>`, `/api/ai/feedback`.
- `ai/tools/`:
  - `sales.py`: `get_sales_overview`, `search_customers`, `get_customer_details`, `get_opportunities`, `get_pipeline_by_stage`, `get_at_risk_opportunities`
  - `projects.py`: `get_project_overview`, `search_projects`, `get_delayed_projects`, `get_project_details`, `get_project_budget_summary`
  - `finance.py`: `get_finance_summary`, `get_invoice_summary`, `get_overdue_invoices`, `get_transaction_summary`, `get_expense_summary`, `get_vendor_summary`, `get_general_ledger_summary`
  - `treasury.py`: `get_treasury_overview`, `get_bank_account_summary`, `get_payables_summary`, `get_fund_transfer_summary`, `get_loan_summary`, `get_stakeholder_payout_summary`, `get_reserve_fund_summary` (strictly non-mutating)
  - `hr.py`: `get_hr_overview`, `get_employee_summary`, `get_payroll_summary`, `get_employee_details`, `get_pending_claims`
  - `dashboard.py`: `get_business_overview`, `get_pending_actions`, `get_entity_relationships`

---

## 3. Frontend Module Layout (`corevian-crm-frontend/src/`)

- `src/api/ai.js`: Thin API wrappers reusing `src/api/client.js` (`credentials: 'include'`).
- `src/composables/useAIChat.js`: Reactive state for launcher visibility, conversations, messages, loading/typing state, error classification, and retry.
- `src/components/ai/`:
  - `AIChatLauncher.vue`: Floating launcher mounted inside `AppLayout.vue` (hidden when `AI_ENABLED=false` or on `/login`).
  - `AIChat.vue`: Responsive drawer with history sidebar, welcome state, error/unavailable banners, and controls.
  - `AIMessage.vue`: Renders user/assistant bubbles with safe inline token parsing (zero `v-html`), copy button, sources, and feedback buttons.
  - `AIMessageInput.vue`: Enter-to-send input with character limit (`2000`).
  - `AISuggestions.vue`: Permission-filtered suggested prompts.
  - `AIResponseRenderer.vue`, `AIKpiCard.vue`, `AIChart.vue`, `AIDataTable.vue`: Safe, allowlisted visualization components with internal `<RouterLink>` navigation.
