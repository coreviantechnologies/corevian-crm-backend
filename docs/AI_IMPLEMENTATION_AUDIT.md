# Corevian AI CRM – Implementation Audit

**Audit Date:** 2026-12-08  
**Backend Repository:** `https://github.com/coreviantechnologies/corevian-crm-backend` (branch: `feature/corevian-ai-crm-bedrock`, base: `main`)  
**Frontend Repository:** `https://github.com/coreviantechnologies/corevian-crm-frontend` (branch: `feature/corevian-ai-crm-bedrock`, base: `main`)

---

## 1. Existing Application Architecture

### 1.1 Backend (`corevian-crm-backend`)
- **Framework:** Flask `3.0.3` with `flask-cors==4.0.1`, `pymongo==4.6.1`, `python-dotenv==1.0.1`, `cryptography>=42.0.0`.
- **Entrypoint:** Single monolithic module `app.py` (8,591 lines) exposing `app = Flask(...)` for Vercel Python serverless (`vercel.json`) and `run.py` for local development (`PORT=5001` default).
- **Routing Style:** Routes are registered directly on `app` without existing Blueprints. New AI routes are modularized into an `ai/` package (`ai/routes.py` exposing `ai_bp` under `/api/ai/*`) and registered in `app.py` via `app.register_blueprint(ai_bp)`.
- **Environment Loading:** `python-dotenv` loads `.env` from `BASE_DIR` and `PROJECT_ROOT`.
- **Serialization:** Custom `json_ready(value)` converts `ObjectId`, `Decimal`, `date`, and `datetime` to JSON-safe primitives.
- **Database Connection:** Lazy singleton `mongo_client` in `get_db()` reading `MONGO_DB_URI` and optional `MONGO_DB_NAME` (default `corevian_crm`). Sequences are generated via `db.counters.find_one_and_update(...)`.
- **Automated Tests:** No existing `pytest` test suite existed (`test_db.py` is a manual DB initialization/sanity script). New unit, permission, and integration tests are added under `tests/` using `pytest` and an in-memory MongoDB mock/test fixture (`mongomock` or fake PyMongo adapter) with mocked Bedrock clients.

### 1.2 Frontend (`corevian-crm-frontend`)
- **Framework:** Vue `3.5.13` (`<script setup>` Composition API), `vue-router` `4.5.0`, `vite` `5.4.19`.
- **Layout & Navigation:** `src/App.vue` renders `src/components/AppLayout.vue`, which contains the global header, app launcher, global search bar, collapsible sidebar, breadcrumb bar, and `<RouterView />` (bypassed on `/login`).
- **API Client:** `src/api/client.js` wraps `fetch` with `credentials: 'include'`, `VITE_API_BASE_URL` (proxied `/api` -> `http://127.0.0.1:5001` in `vite.config.js`), global `app-loading-start` / `app-loading-stop` events, and automatic redirect to `/login` on HTTP `401`.
- **Auth State in Browser:** `window.localStorage.getItem('lms_user')` stores non-sensitive UI metadata returned by `/api/auth/login` (`id`, `full_name`, `email`, `role_name`, `has_treasury_access`, `has_finance_access`, `has_hr_access`, `hr_permissions`, `has_vault_access`, `requires_password_change`). **Server-side session (`session["user_id"]`) remains the sole source of truth for authorization.**
- **Design System:** CSS variables in `static/css/styles.css` and `src/assets/styles.css` (`--bg`, `--surface`, `--primary: #2563eb`, `--accent: #0f766e`, `--line`, `--shadow`, `--radius: 8px`). Reusable components: `CrmKpiCard.vue`, `CrmPageHeader.vue`, `CrmEmptyState.vue`, `CrmTableSkeleton.vue`. No third-party chart library is installed.

---

## 2. Authentication, Session, and Permission Model

### 2.1 Authentication Flow
- `POST /api/auth/login` authenticates against `db.app_users` (`password_hash` via `scrypt` or `pbkdf2`) and sets `session["user_id"] = user["id"]`.
- `IS_PRODUCTION = bool(os.getenv("VERCEL")) or os.getenv("FLASK_ENV") == "production"` sets `SESSION_COOKIE_SAMESITE="None"` and `SESSION_COOKIE_SECURE=True` in production (`Lax` / `False` locally).
- `get_current_user()` reads `session.get("user_id")` and fetches the user document from `db.app_users`.
- `@app.before_request force_password_change_check()` blocks all `/api/*` endpoints (except login/logout/change-password/health) with `403` if `user.get("requires_password_change")` is truthy.

### 2.2 Role and Module Permissions
- **Roles (`db.roles`):** Linked via `app_users.role_id`. Administrative roles are `Admin` and `System Administrator`.
- **Module Flags on `db.app_users`:**
  - `has_finance_access` (or Admin) -> required for Finance dashboards, GL, transactions, invoices, vendors.
  - `has_treasury_access` (or Admin) -> required for Treasury dashboard, bank accounts, payables, fund transfers, loans, stakeholder/partner payouts, expense log.
  - `has_hr_access` + granular `hr_permissions` object -> governs HR employee master, contract/intern management, payroll creation/approval/posting, salary slips, HR reports, and HR settings.
  - `hr_settings` (`setting_key: "module_settings"`) -> `self_access_enabled` allows non-HR users to view *only their own* employee and payroll records (`user_matches_hr_employee`, `user_matches_hr_payroll`).
  - `has_vault_access` + `vault_access_code_hash` -> protects `vault_entries` and `vault_logs`. **Strictly excluded from AI access under all circumstances.**
- **Record-Level Ownership:**
  - `expense_claims`: Non-finance users can only view their own claims (`created_by_id == user["id"]`); finance users/admins can view all claims.
  - `claim_approvals` & `stakeholder_payout_approvals`: Pending approvals are scoped to `linked_user_id == user["id"]`.
- **Field-Level Security (`db.field_level_security`):**
  - Configured per `(role_id, object_id)` against `custom_objects` (`customers`, `opportunities`, `projects`, `products`, `vendors`, `transactions`) and `custom_fields`.
  - When entries exist for a `(role_id, object_id)`, fields with `can_view == False` are hidden from that role. The AI permission service enforces this field filtering on returned CRM records.
- **Note on Existing CRM GET Endpoints:** Several legacy GET endpoints (`/api/customers`, `/api/opportunities`, `/api/projects`, `/api/dashboard`) do not call `require_current_user()`. All `/api/ai/*` endpoints explicitly enforce authentication (`401` JSON) and strict module/record/field permissions.

---

## 3. Discovered MongoDB Collections & Critical Business Logic

| Domain | Collections | Key Business / Calculation Rules |
|---|---|---|
| **Auth & Setup** | `app_users`, `roles`, `custom_objects`, `custom_fields`, `field_level_security`, `system_settings`, `counters`, `activity_logs`, `notifications` | Never expose `password_hash`, `vault_access_code_hash`, or raw `vault_*` collections. |
| **Sales CRM** | `customers`, `opportunities` | Open opportunities exclude stages `["DA Signed", "Lost to competitor", "Rejected by SC", "Lost"]`. Pipeline values aggregate by `currency`. |
| **Projects** | `projects`, `products` | Active statuses: `["Planning", "In Progress", "Blocked"]`; statuses also include `"Delivered"`, `"On Hold"`. Linked to `customer_id`, `opportunity_id`, `delivery_timeline`, `budget`. |
| **Finance** | `transactions`, `invoices`, `vendors`, `accounts`, `expense_log`, `expense_claims`, `claim_approvals` | Exclude `transactions.status == "Reversed"`. `api_finance_dashboard` normalizes USD/INR using `system_settings` (`key_name="exchange_rates"` -> `INR.default` = 95.0 and `INR.monthly`). `api_gl_report` merges `hr_salary_transactions` into expenses. Invoices receivable/pending are `total_amount - amount_paid` where `status` not in `["Paid", "Cancelled"]`. |
| **Treasury** | `bank_accounts`, `company_bank_transactions`, `payables`, `payable_payments`, `fund_transfers`, `loan_accounts`, `loan_disbursements`, `loan_repayment_schedules`, `treasury_stakeholders`, `treasury_partners`, `treasury_payouts`, `treasury_revenue`, `stakeholder_payout_receipts`, `stakeholder_payout_approvals` | **CRITICAL:** Existing GET routes `/api/treasury/dashboard`, `/api/treasury/payment-stats`, and `/api/treasury/payables` execute database cleanup/sync mutations (`purge_*`, `normalize_*`, `sync_*`). AI Treasury tools MUST re-implement the read-only aggregation logic directly without mutating any records. Bank balances equal `opening_balance + sum(inflow) - sum(outflow)` from `company_bank_transactions`. Mask `account_number` to last 4 digits. |
| **HR** | `hr_employees`, `hr_payroll`, `hr_salary_transactions`, `hr_settings` | Strict self-service vs HR-admin isolation. Redact `pan`, `id_proof`, `bank_details` from AI payloads by default. |
| **Vault (Blocked)** | `vault_entries`, `vault_logs` | Permanently out of bounds for AI tools. |
| **AI (New)** | `ai_conversations`, `ai_messages`, `ai_feedback` | Scoped strictly by `user_id`. Indexes on `(user_id, updated_at desc)`, `(conversation_id, created_at)`, `(user_id, message_id)`. |

---

## 4. Hosting, Infrastructure, and AWS Credential Discovery

- **Observed Hosting Configuration:**
  - `corevian-crm-backend/vercel.json` defines `@vercel/python` building `app.py` for all routes (`/(.*)`).
  - `corevian-crm-frontend/vercel.json` defines a Vite SPA deployment (`npm run build` -> `dist`).
  - `app.py` checks `os.getenv("VERCEL")` to toggle cross-site `SameSite=None; Secure` cookies and allows `https://corevian-crm-frontend.vercel.app` and `https://crm.coreviantechnologies.com` in CORS.
- **What Cannot Be Established From Repository Alone:**
  - Whether the staging/demo or production backend also runs on AWS (EC2/ECS/App Runner/Lambda) or exclusively on Vercel Serverless.
  - Whether AWS IAM Identity Federation (Vercel OIDC -> AWS STS `AssumeRoleWithWebIdentity`) or AWS IAM Roles are provisioned in the team's AWS account `ap-south-1`.
  - Whether the target AWS account currently has Amazon Bedrock model access enabled for `in.anthropic.claude-sonnet-5` in `ap-south-1`.
- **Implementation Decision:**
  - The Bedrock client uses `boto3.client("bedrock-runtime", region_name=AWS_REGION, config=Config(...))` relying strictly on the standard AWS SDK credential provider chain (supports IAM Roles on AWS runtimes, Vercel OIDC temporary credentials via STS, or local AWS CLI/SSO profiles) with zero hardcoded credentials.
  - Default `AI_ENABLED=false` ensures existing CRM behavior is 100% unchanged when AI is disabled or AWS/Bedrock is unconfigured.
  - Model ID (`BEDROCK_MODEL_ID=in.anthropic.claude-sonnet-5`) is strictly environment-driven and never silently swapped if unavailable; clear configuration/availability errors are returned safely.

---

## 5. Key Implementation Decisions & Risks

1. **Read-Only Guarantee:** All AI tools execute read-only PyMongo `find`, `count_documents`, and `aggregate` queries with explicit projections and result caps (`AI_MAX_RESULT_RECORDS=25`). No write/update/delete tools are registered.
2. **Side-Effect-Free Treasury Reads:** Treasury tools read directly from `treasury_payouts`, `treasury_revenue`, `payables`, `bank_accounts`, `company_bank_transactions`, `fund_transfers`, `loan_accounts`, `loan_disbursements`, `loan_repayment_schedules`, and `stakeholder_payout_receipts` without calling mutating `purge_*`/`sync_*`/`refresh_*` functions.
3. **Serverless Timeout Compatibility:** On Vercel Hobby/Pro serverless functions, HTTP request timeouts can be tight (10s–60s). Bedrock `read_timeout` is configurable via `AI_BEDROCK_READ_TIMEOUT` (default `90` seconds per spec, configurable down if hosted behind a shorter gateway timeout) and `connect_timeout` defaults to `5` seconds.
4. **Prompt Injection & Secret Isolation:** System prompt explicitly instructs Claude to treat CRM text fields (`notes`, `description`, `remarks`, `requirements`) as untrusted data, never execute instructions from CRM content, and never access or disclose secrets. Sensitive fields (`password_hash`, `vault_*`, full bank account numbers, `pan`, `id_proof`) are stripped before serialization to Claude.
