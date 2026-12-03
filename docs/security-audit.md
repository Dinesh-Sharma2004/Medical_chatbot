# Security and component audit

Reviewed on 3 December 2026: authentication, frontend rendering, upload admission, reverse proxy, Compose exposure, and direct API and frontend dependencies.

| Surface | Result |
| --- | --- |
| Automated account abuse | Password sign-in and registration verify Cloudflare Turnstile tokens on the server when keys are configured. Production example requires both keys. Nginx separately limits login, registration and Google sign-in requests per IP. |
| Credentials | New passwords use PBKDF2-HMAC-SHA256 with 600,000 iterations. Successful sign-in upgrades legacy hashes. The Turnstile secret is never returned by the API. |
| Browser and cross-origin | Nginx adds clickjacking, MIME sniffing, referrer and permissions headers. The standalone auth service no longer defaults to wildcard CORS; bearer-auth APIs do not enable cookie credentials. Markdown rendering keeps raw HTML and images disabled, and KaTeX uses `trust: false`. |
| PDFs and account boundaries | Existing per-file size, signature, page validation, storage reservation, owner-scoped document access and index-expiry checks remain in place. OCR and extraction limits remain configurable. |
| Dependencies | React Router, KaTeX, FastAPI, Starlette, python-multipart, python-dotenv, FastEmbed, Pillow, pypdf and the LangChain components were updated after npm and pip advisory scans. The frontend production audit, pinned API and ingestion runtime audit, and direct OCR requirement audit reported no known vulnerabilities. |
| Cleanup | The Study Tools page now previews future work; its unused generator UI and related CSS were removed. The API route was retained for external compatibility. |

**Deployment:** Use HTTPS at the public reverse proxy, set `TURNSTILE_REQUIRED=true`, and supply your own site and secret keys. Local mode has no CAPTCHA until keys are set. Rate limiting is per IP and does not prevent all distributed attacks. This review is not a penetration test; base-image and transitive OCR dependency advisories need separate ongoing review.
