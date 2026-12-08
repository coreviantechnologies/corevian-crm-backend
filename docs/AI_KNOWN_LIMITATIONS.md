# Corevian AI CRM – Known Limitations

1. **Read-Only Scope:** Corevian AI v1 supports read-only natural-language analytics and lookups only. Creating, editing, approving, or deleting CRM, finance, treasury, or HR records must be performed in the standard CRM UI.
2. **Non-Streaming Responses:** Bedrock responses are returned synchronously via `converse()` (not `converse_stream()`). Complex multi-tool queries may take several seconds; serverless deployments with strict gateway timeouts (e.g., 10s on Vercel Hobby) should configure `AI_BEDROCK_READ_TIMEOUT` accordingly or deploy on a runtime supporting 30–90s requests.
3. **Result Cap (`AI_MAX_RESULT_RECORDS=25`):** List and search tools cap returned rows at 25 (configurable up to 50) to protect latency and token budgets. Aggregate KPI tools (`get_finance_summary`, `get_pipeline_by_stage`, `get_treasury_overview`) compute totals across all matching records before summarizing.
4. **No Document OCR / Attachment Parsing:** Uploaded Cloudinary PDFs/images on invoices, claims, and loans are not downloaded or parsed by the AI assistant.
5. **Vault Permanently Excluded:** `vault_entries` and `vault_logs` are never accessible to Corevian AI by design.
6. **In-Memory Rate Limiter:** The per-user sliding-window rate limiter (`AI_RATE_LIMIT_PER_MINUTE`) operates per worker process; multi-instance deployments share load without a centralized Redis counter unless added later.
7. **Live AWS Verification Pending in Local Dev:** `in.anthropic.claude-sonnet-5` availability in `ap-south-1` could not be verified from this workstation because AWS CLI / AWS credentials and staging MongoDB `.env` are not configured locally.
