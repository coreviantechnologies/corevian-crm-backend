# Corevian AI CRM – Test Report

**Report Date:** 2026-12-08  
**Backend Branch:** `feature/corevian-ai-crm-bedrock`  
**Frontend Branch:** `feature/corevian-ai-crm-bedrock`

---

## 1. Execution Summary

| Suite | Scope | Environment / Mocks | Result |
|---|---|---|---|
| Backend `pytest` (`tests/`) | 25 unit, permission, security & integration tests | `mongomock` in-memory DB + mocked `boto3` Bedrock client | **25 passed, 0 failed** |
| Frontend `vitest` (`tests/ai.test.js`) | 6 Vue 3 component, composable & XSS/permission tests | `jsdom` + mocked `src/api/ai.js` | **6 passed, 0 failed** |
| Frontend `vite build` | Production SPA bundle check | Node v22.14.0 / Vite 5.4.21 | **Passed (`138 modules transformed`, built in 32.08s)** |
| Live AWS Bedrock connectivity | Real `bedrock.converse()` against `in.anthropic.claude-sonnet-5` in `ap-south-1` | Live AWS credentials required | **Not yet performed** (no AWS CLI/credentials in local environment) |
| Live CRM staging demo | End-to-end interactive demo against staging MongoDB | Staging `.env` / `MONGO_DB_URI` required | **Not yet performed** (no `.env` / `MONGO_DB_URI` in local workspace) |

---

## 2. Backend Test Coverage (`d:\Project\corevian-crm-backend\tests`)

- `tests/test_bedrock_client.py` (10 tests):
  - Singleton client caching, `ap-south-1` region, `connect_timeout=5`, `read_timeout=90`, standard retry config.
  - `modelId`, `maxTokens`, `temperature`, `toolConfig` forwarding to `converse()`.
  - Safe mapping of `NoCredentialsError`, `ReadTimeoutError`, `ConnectTimeoutError`, `EndpointConnectionError`, `AccessDeniedException`, `ThrottlingException`, `ValidationException`, `ResourceNotFoundException`, and malformed responses.
- `tests/test_permissions_and_tools.py` (8 tests):
  - Unknown tool rejection (`UnknownToolError`) and strict JSON schema validation (`SchemaValidationError`).
  - Module-level denials for Sales and Finance users on unauthorized modules.
  - HR self-service isolation (`EMP-0001` can only read her own profile/payroll; blocked from querying `EMP-0002`) and PII stripping (`pan`, `id_proof`, `bank_details`).
  - Field-level security (`field_level_security` hiding `customers.notes` for Sales role).
  - Treasury read-only verification (exact reserve, bank balance with masked account number, payables, and loan balance with zero mutations to `treasury_revenue` / `treasury_payouts`).
  - Finance & General Ledger calculation parity with `api_finance_dashboard()` and `api_gl_report()`.
  - `AI_MAX_RESULT_RECORDS` truncation and empty results handling.
  - Cross-module `get_business_overview` module filtering.
- `tests/test_ai_api_and_security.py` (6 tests):
  - `401` enforcement across all `/api/ai/*` endpoints when unauthenticated.
  - `AI_ENABLED=false` safe fallback (`503` on `/api/ai/chat`, existing `/api/health`, `/api/customers`, `/api/dashboard` unaffected).
  - Bedrock unavailable (`NoCredentialsError`, `ReadTimeoutError`) safe error handling with existing CRM unaffected.
  - Multi-round `toolUse` -> `toolResult` -> final answer loop, conversation persistence, feedback, and cross-user conversation ownership isolation (`404`).
  - Prompt-injection defense (restricted tools omitted from `toolConfig` and rejected if emitted).
  - Tool-round limit synthesis, input length/empty validation (`400`), and `PyMongoError` handling.

---

## 3. Frontend Test Coverage (`d:\Project\corevian-crm-frontend\tests\ai.test.js`)

- Launcher visibility controlled by `ai_enabled` feature flag, plus drawer open/close.
- Message sending, loading/typing indicator, Bedrock-unavailable error banner, and Retry flow.
- Conversation history loading, selection, and deletion.
- Rich response rendering (`AIKpiCard`, `AIDataTable`, `AIChart`) and rejection of unsupported (`type: 'html'`) or unsafe (`javascript:`) links.
- XSS protection in `AIMessage.vue` (raw HTML tags rendered safely as text, zero `v-html`).
- Permission-filtered suggested prompts in `AISuggestions.vue`.
