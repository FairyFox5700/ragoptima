# Security

Scope: what the platform layer protects, how, what it deliberately does **not** do, and what an
operator must configure. Everything here is implemented and tested in this repository unless it
is marked *not built*. See [API.md](API.md) for the endpoints and
[CONFIGURATION_GUIDE.md](CONFIGURATION_GUIDE.md) for the variables.

## 1. Threat model (summary)

| Asset | Threats considered | Main controls |
|---|---|---|
| Experiment data (studies, per-case answers, holdout) | cross-tenant reads, holdout contamination, tampering | API-key auth, RBAC, tenant isolation (404 on foreign ids), ORM immutability guards, single audited holdout access |
| Connection secrets (RAG API keys) | DB dump leak, log/audit leak, over-broad reads | Fernet encryption at rest + rotation, secrets never returned/logged/audited, `manage`-only access |
| API keys | DB leak, brute force, replay of revoked keys | only HMAC-SHA256(server secret) stored, high-entropy keys, expiry + revocation, per-credential rate limit |
| Availability | request floods, runaway jobs, queue flooding | rate limiting (local or Redis-shared), bounded concurrency, queue-depth cap, hard budgets, job leases |
| Audit evidence | silent edits/removals | append-only ORM guard + per-tenant hash chain + verification endpoint |
| Supply chain | vulnerable deps, secrets in git, image CVEs | pinned lockfiles, pip-audit, bandit, gitleaks, Trivy, CodeQL, Dependabot |

Out of scope / *not built*: SSO/OIDC, MFA, network-level egress filtering (the connector SSRF
guard is application level - see [CONNECTORS.md](CONNECTORS.md)), field-level encryption of
experiment data, WAF/DDoS protection, secret manager integration, formal compliance (SOC2/GDPR)
tooling.

> **Merged-domain note.** The black-box HTTP connector (outbound requests) is built and guarded by
> a server-level egress policy (private/loopback/link-local/metadata addresses blocked by default,
> https only by default, no redirects, size/time limits). Catalog records (applications, datasets,
> configurations, search spaces, custom parameters/constraints, baselines, catalog audit) are
> tenant-scoped (section 4); connector credentials come from the tenant's own encrypted
> connection settings or an allow-listed environment variable (section 6).

```mermaid
flowchart LR
    C[Client] -->|TLS terminated by proxy| M[Middleware<br/>request-id · metrics · audit of denials/mutations]
    M --> RL[Rate limiter<br/>per credential / IP]
    RL --> A
    subgraph GUARD[Guard dependency]
      direction TB
      A[Authenticate<br/>X-API-Key / Bearer] --> R[RBAC<br/>route → permission]
      R --> T[Tenant check<br/>path ids → owner]
    end
    GUARD --> H[Handler]
    H --> DB[(Database)]
    H --> Q[Job queue]
    DB --- AU[(audit_events<br/>hash chain)]
```

## 2. Authentication

- Credentials: `X-API-Key: <key>` or `Authorization: Bearer <key>`.
- Keys look like `rgo_<8 hex>_<43 url-safe chars>` (256 bits of randomness). Only
  `HMAC-SHA256(RAGOPTIMA_KEY_HASH_SECRET, key)` is stored, plus the 8-char prefix for support.
  The plaintext is returned once at creation. Keys may expire (`ttl_days`) and be revoked.
  `last_used_at` is updated at most once a minute.
- **Bootstrap key** (`RAGOPTIMA_BOOTSTRAP_ADMIN_KEY`, or the legacy `--api-key`): a platform
  admin of the `default` tenant, compared in constant time. Use it to mint real keys, then
  remove it or keep it in a secret store. `ragoptima keys create` bootstraps the first DB key
  without any existing credential (requires shell + database access).
- `RAGOPTIMA_AUTH_MODE=disabled` (default) gives every caller platform-admin rights. It exists
  for local use only; **never bind it to a non-loopback interface** (the compose `api` service
  publishes on `127.0.0.1` for this reason). With `auth_mode=api_key` the process refuses to
  start while `KEY_HASH_SECRET`/bootstrap/encryption values are defaults or `CHANGE_ME`.
- Seam for OIDC/JWT: `security.auth.Authenticator.authenticate(headers) -> Principal`; return a
  `Principal(id, tenant_id, role, method)` from a verified token. *Not built.*
- Failures are uniform (`401 unauthorized`, no hint whether a key exists) and audited.

## 3. Authorization (RBAC)

| Role | Permissions |
|---|---|
| `viewer` | `read` |
| `operator` | + `run` (start/control jobs, baseline, validate configs) |
| `approver` | + `approve` (export a validated configuration) |
| `admin` | + `manage` (API keys, connection settings, audit log, same tenant only) |

`security/rbac.py` is a single route table. Unlisted `GET/HEAD/OPTIONS` need `read`; any other
unlisted method needs at least `run` - so routes added later (datasets, connectors, analytics)
are protected by default. `platform_admin` (bootstrap key / disabled-auth mode) additionally
may read across tenants, mint keys for other tenants, run recovery and retention.
Separation of duties: an `operator` can run experiments but cannot export; export needs
`approver`, a holdout evaluation **and** an explicit `approved_by`; the export applies nothing.

## 4. Tenant isolation

- Platform resources (`jobs`, `api_keys`, `audit_events`, `connection_settings`) carry
  `tenant_id`; every query filters on the caller's tenant. The tenant is derived from the key,
  never from a client-supplied header.
- Legacy resources (studies, evaluations) are mapped through `resource_owners`; a missing row
  means the `default` tenant. Jobs register their study as the job tenant's the moment it is
  created; the synchronous endpoints register theirs after the call.
- The guard resolves `study_id`, `evaluation_id`, `job_id` from the URL and the `study_id`
  query parameter; a foreign resource answers **404 not found** (existence is not disclosed).
  `GET /api/evaluations` is filtered to the caller's tenant.
- Verified by `tests/test_platform_api.py` (jobs, studies, reports, evaluations, keys,
  connection settings, audit) and `tests/test_security.py`.

### Catalog tenancy

Applications, datasets (and their cases), configurations, search spaces, custom
parameters/constraints, baselines and the catalog audit trail carry the owning tenant
(`tenant_id`; migration `0004`). Rules, all enforced in `CatalogRepository` (a tenant-bound
repository - there is no unscoped access path from the API or the workers):

- **Read** = the tenant's own rows plus the *built-in* demo records (reserved tenant `_builtin`).
  **Write** = the tenant's own rows only. A foreign record is indistinguishable from a missing
  one: 404 for read, update, delete, versions, export, duplicate, test-connection, preview,
  capabilities, derive, diff and as a *reference* (a search space or configuration naming another
  tenant's application, a study naming another tenant's dataset, a baseline using another tenant's
  configuration). Listings never contain foreign rows; `in use` checks and their `details` only
  count and name the tenant's own studies.
- Names are unique **per tenant** (two tenants may both have `my-dataset`); custom parameters and
  constraints are per tenant, so one tenant can neither add parameters to another's registry nor
  make another tenant's configurations invalid.
- Configuration snapshots are immutable, content-like rows; they are reachable only through their
  owner: the catalog metadata row, else the study or evaluation they were created for (winner and
  baseline snapshots belong to the study's tenant). Dataset content is shared by hash across
  tenants but is only reachable through an owned dataset record.
- Baseline evaluations are owned through `resource_owners`, the same table the request guard
  reads, so `GET /api/baselines/{id}` is checked twice (guard and service).
- Study ownership is registered when the study is created (also for sync studies that later
  fail); studies/jobs resolve their target ids through the tenant's catalog view - in the API
  *and* in workers - so a forged job spec cannot name another tenant's records (verified).
- The holdout-reveal audit (`catalog_audit_events`) and `GET /api/audit` are per tenant.
- Existing rows (pre-`0004`) belong to the `default` tenant; the built-in demo records move to
  `_builtin`. A platform admin has no cross-tenant catalog access (it does see all studies in
  `GET /api/optimization`, like it already did for evaluations).

Limits: reference endpoints that are not tenant-specific (the built-in parameter registry,
capabilities of the demo, the demo dataset statistics) are shared; the simulated application is
one shared instance. Application connection tests and studies make outbound requests under the
server's single egress policy (no per-tenant allow-list - see section 6 for credentials). Analysis
(`/api/analyses/{id}`) and comparison (`/api/comparisons/{id}`) ids are resolved to their study /
baseline evaluation and checked like study ids, and comparison requests naming another tenant's
evaluations answer 404. A DB-level row-security policy is *not built* - isolation is enforced in
the application layer. `tests/test_catalog_tenancy.py`, `tests/test_registered_targets.py` and
`tests/test_integration_all_domains.py` pin the RBAC and tenancy behaviour above (a mutation check
that disables the tenant filters makes 8 of them fail).

## 5. Rate limiting

Per credential (hash of the key, so rotating keys resets the bucket) or per client IP when
unauthenticated. Local token bucket (burst + per-minute refill, bounded memory) or, when
`RAGOPTIMA_REDIS_URL` is set, a Redis fixed-window counter shared by all API replicas. A Redis
failure **fails open to the local limiter** (logged) rather than failing requests. Rejections:
`429`, `Retry-After`, standard error body, audit event `outcome=denied`, metric
`ragoptima.http.rate_limited`. Behind a proxy set `RAGOPTIMA_TRUST_PROXY_HEADERS=true` only if the
proxy overwrites `X-Forwarded-For`; otherwise clients can spoof it.

## 6. Secrets at rest

`ConnectionSettingsStore` splits a connection into clear `config` and one Fernet-encrypted
`secrets` blob.

**Connector credentials.** A connector definition never holds a secret value, only a reference in
`auth.secret_ref`: `conn:NAME#KEY` resolves field `KEY` of the encrypted connection settings
`NAME` **of the tenant that owns the application** (resolver bound to that tenant; another
tenant's settings of the same name are unreachable, and the error does not say whether they
exist); `env:NAME` reads the server environment. Environment references can never name the
platform's own `RAGOPTIMA_*` variables (encryption keys, hash secret, bootstrap key, database
URL), and `RAGOPTIMA_CONNECTOR_ENV_ALLOWLIST` can restrict the rest to an explicit list - without
it, any tenant able to register an application could point `env:SOME_SERVER_VARIABLE` at a host
it controls, so set the allow-list in multi-tenant deployments. Resolution happens just-in-time
inside the adapter (API process and workers alike); plaintext is held only in the adapter's
memory, scrubbed from error text, masked (`***`) in request previews and never present in
responses, test results, stored application specs, study specs/reports, audit events or logs
(tests check each of these for the literal secret). Without `RAGOPTIMA_ENCRYPTION_KEYS` a `conn:`
reference fails with a message saying exactly that. Rotation: put the new key first in `RAGOPTIMA_ENCRYPTION_KEYS`, deploy, run
`ragoptima secrets rotate`, then drop the old key. Losing all keys makes the secrets
unrecoverable by design. Keys belong in a secret manager, not next to the database.
The compose file contains no credentials; they come from the git-ignored `.env.stack`.

## 7. Audit trail

Append-only table; one hash chain per tenant (`hash = sha256(canonical event ‖ prev_hash)`,
unique `(tenant, seq)`, PostgreSQL advisory lock per tenant chain, retry on conflict).
Recorded: job lifecycle (incl. worker-side `succeeded/failed/retry/recovered`), API-key and
connection-settings changes, every denied request (401/403/429), and successful mutations on
other routes. Details pass through the redactor. `GET /api/audit/verify` recomputes the chain
and reports the first bad `seq`; tests prove it detects an edited row and a deleted row.
**Honest limit:** the chain detects tampering by someone who cannot rewrite the *entire*
chain; a database superuser can. Ship events to an external WORM store/SIEM if you need that
guarantee. Audit writes never fail a request (they are logged loudly if they fail) - a
deliberate availability-over-completeness choice you may want to invert.
Unauthenticated denials are recorded under the synthetic tenant `_unauthenticated` (readable by a
platform admin) so an attacker cannot fill a real tenant's log.

## 8. PII redaction and retention

- `RegexRedactor` masks e-mail, phone, US SSN, Luhn-valid card numbers, IPv4, bearer/API-key
  looking tokens, and the *values* of keys named like credentials (password, secret, token,
  api_key, authorization, …). Applied to audit details and every log record. It is a pragmatic
  baseline with false negatives (names, addresses, non-US ids) - plug a real engine in through
  the `Redactor` protocol: `Platform(settings, redactor=MyPresidioRedactor())`.
- Retention (job deletion, per-case free-text scrubbing, audit pruning) is off by default and
  described in CONFIGURATION_GUIDE.md §5. Scrubbing keeps ids and numbers so statistics stay
  reproducible. **Stored experiment data (questions, answers, retrieved text) is not redacted at
  write time** - if your corpus contains personal data, set `case_retention_days`, or redact in
  the adapter before returning a `RAGResponse`.

## 9. Transport, headers, CORS, process hardening

TLS is expected at a reverse proxy/ingress (not terminated by the app).
**CORS is off by default.** `RAGOPTIMA_CORS_ALLOWED_ORIGINS` accepts only explicit origins
(`scheme://host[:port]`); `*`, wildcards, paths and non-http(s) schemes refuse startup, so a
browser origin is never allowed implicitly. Only listed origins get `Access-Control-Allow-Origin`
(never `*`); preflight answers carry no data and need no credentials; credentials mode is a
separate opt-in; allowed request headers are limited to `Authorization, Content-Type,
X-API-Key, Idempotency-Key, X-Request-ID`. CORS is a browser mechanism, not authorization - every
request is still authenticated, RBAC-checked and tenant-scoped, and a non-browser client ignores
it. Responses carry
`X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and `X-Request-ID`. Containers run
as UID 10001; app services in compose use `no-new-privileges`, `cap_drop: ALL`, `init`, and
resource limits (**not exercised against a Docker daemon** - see DEVELOPMENT.md §6). Postgres
and Redis are not published to the host by default; Redis requires a password and runs with
`noeviction`.

## 10. Deployment checklist

- [ ] `RAGOPTIMA_AUTH_MODE=api_key`, unique `KEY_HASH_SECRET`, Fernet `ENCRYPTION_KEYS` set
- [ ] bootstrap key rotated out or stored in a secret manager; per-user keys with least role
- [ ] TLS at the proxy; `TRUST_PROXY_HEADERS` only if the proxy sets `X-Forwarded-For`
- [ ] `RAGOPTIMA_CORS_ALLOWED_ORIGINS` empty, or the exact UI origins (never a wildcard)
- [ ] multi-tenant: `RAGOPTIMA_CONNECTOR_ENV_ALLOWLIST` set, `RAGOPTIMA_EGRESS_*` (workers) match the
      API's egress policy, `RAGOPTIMA_ENCRYPTION_KEYS` present on API **and** workers
- [ ] `RAGOPTIMA_REDIS_URL` set so the rate limit is shared across replicas
- [ ] PostgreSQL not publicly reachable; separate `ragoptima_optuna` database; backups tested
- [ ] `ragoptima db upgrade` as a deploy step; `/health/ready` as the readiness probe
- [ ] retention knobs set to your policy; audit events shipped to external storage
- [ ] `pip-audit`, Trivy and CodeQL green on the release commit
- [ ] OTLP endpoint configured; alert on `ragoptima.jobs.finished{status=failed}`,
      `ragoptima.jobs.recovered`, `ragoptima.auth.failures`, `ragoptima.http.rate_limited`

## 11. Reporting a vulnerability

Open a private security advisory on the repository (do not file a public issue with details).
