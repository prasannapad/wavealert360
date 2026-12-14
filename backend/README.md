# WaveAlert360 development backend

This is a development/test system, not an operational beach-warning service.
It does not replace professional site policy review, commissioning, physical
lamp verification, outage planning or production validation.

## Components

- Python Azure Functions: authenticated human API, device check-in API,
  minute-based NWS scheduling, queue workers, and daily history retention.
- Azure SQL Database S0: tenants, sites, inventory, assignments, users, scopes,
  device credentials, desired/reported state, draft policies and audit records.
- Private Blob Storage: raw NWS response evidence, retained for 30 days.
- One static TypeScript/MSAL portal: Platform Admin and scoped Operator views.
- Entra B2B: operator invitations using existing Microsoft identities.

The deployed URLs and resource identifiers are generated into `.azure/dev.json`
at the repository root. This ignored file contains deployment metadata, not
device credentials. `portal/public/config.json` is generated from it and contains
only public browser configuration.

No custom DNS records, domain transfers, firmware uploads or hardware output
changes are performed by these deployment scripts.

An already-verified custom portal hostname can be selected with
`infra/deploy.ps1 -PortalHostname dev.wavealert360.com` alongside its other
required parameters. The hostname is retained in local environment metadata on
subsequent runs. Its Azure binding must be `Ready` first. The default Azure URL
and existing Microsoft redirect URIs remain supported; the custom URL becomes
the invitation destination and is added to API CORS. DNS and hostname binding
are separate, explicit operations; no DNS credentials belong in this repository.

## Safety and authorization boundaries

Only **PlatformAdmin** and **Operator** human roles exist. Entra validates
identities; the application checks its SQL role/scope assignments on every
request. Human access tokens must have the expected signature, tenant, issuer,
API audience, expiration and delegated scope. ARM/Graph tokens are not accepted
as WaveAlert API tokens. Email alone is never authorization.

The API registration preauthorizes the portal and Microsoft's Azure CLI client.
CLI access is for development verification and still requires an assigned
WaveAlert user. Operators receive no Azure infrastructure permissions.

The portal separately requests delegated Microsoft Graph `User.Read` to display
the signed-in identity's profile photo. Deployment grants consent for that scope,
not directory-wide application photo access. Photo bytes stay in browser memory;
no photo is stored in SQL or Blob Storage. Missing photos retain initials, and
photo permission/service errors are explained in the account panel.

The Function App's managed identity has narrowly scoped SQL permissions,
Storage Blob Data Contributor on its storage account, and Microsoft Graph's
`User.Invite.All` application permission. Graph invitation calls are exposed
only through the Platform Admin API. Guest invitation/consent/MFA remains
subject to Entra and agency cross-tenant policy.

Device identifiers are not credentials. The credential endpoint returns a
cryptographically random credential once; SQL stores its SHA-256 verification
hash. Rotation invalidates the previous credential. QR labels must not contain
credentials. This backend does not yet provision credentials into ESP32 storage.

All device instructions are hard-limited to **COMMISSIONING**, with all requested
outputs OFF and a short validity deadline. Tests/overrides return an explicit
disabled error on the hardware-control endpoints. The separate `warning-control`
endpoint saves scoped, audited **software-only** operator choices with a required
reason and future end time. It does not send a command or change reported outputs.
Choices expire automatically on reads and become invalid when the device's
assignment version changes. Concurrent edits require matching control and
device versions. Operators can only manage their currently assigned devices.
Merely changing an Azure setting cannot enable operational
warning control. Site policy documents remain drafts; empty/failed/stale NWS
responses never produce green. No operational hazard-to-light policy is shipped.

The current EdgeBox firmware has not been changed to consume this API.
Reported outputs are device claims, not physical lamp confirmation.

## Development deployment

Use an appropriate Azure subscription and Entra directory. Visual Studio
monthly-credit subscriptions are for individual development/testing, not
production, and retain their existing spending limit.

```powershell
python -m venv backend\.venv
& .\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Set-Location portal
npm.cmd ci
Set-Location ..

.\infra\deploy.ps1 -SubscriptionId '<subscription UUID>' -TenantId '<Entra UUID>' `
    -Location westus2 -SqlLocation westus3 -NotificationEmail '<your email>'
.\infra\publish.ps1
```

Azure SQL provisioning availability can differ by region and subscription.
The deployment uses a separate resource group and does not modify archived V1
resources. Re-running it preserves the application's existing database records.
Application registrations are matched by exact deployment-specific display name;
duplicates require manual resolution.

The Functions app uses remote Linux/Python 3.12 builds and its platform-provided
Microsoft ODBC driver. Local administrative tools use Microsoft's bundled
`mssql-python` driver, avoiding a machine-wide ODBC installation.

Deployment requires Azure resource creation/RBAC permissions, Entra application
registration and Graph application-consent permissions, and SQL Entra admin
access. It fails explicitly rather than weakening authentication when denied.

SQL administration temporarily allows the deploying computer's public IP and
removes that firewall rule in `finally`. Runtime SQL access uses the
development-only Azure-services firewall rule, encrypted connections and Entra
authentication, with no SQL passwords. This rule permits network access from
other Azure subscriptions too; SQL authentication still restricts access.
Private networking and a production availability design are separate rollout
requirements.

The development budget is $50/month for this resource group, with actual and
forecast email alerts when a notification address is supplied. Budgets are
notifications, not hard caps. The subscription spending limit is not changed.
No always-ready Functions instances, SQL geo-secondary, paid Static Web Apps
tier, or Application Insights resource is provisioned. Application audit and
NWS run history are available in the portal; comprehensive runtime telemetry and
independent outage alerting are required before production.

## Verification

Run the mandatory release gate from the repository root:

```powershell
& .\backend\.venv\Scripts\python.exe .\tools\verify.py --environment .\.azure\dev.json
```

It checks Python lint/formatting, unit tests, per-file backend line/branch
coverage, portal and test typechecking, production build, frontend coverage,
real SQL integration, browser regressions, and compiled-portal E2E through
the actual Function HTTP entrypoints and a disposable SQL database. Backend and
frontend application modules require at least **95% lines and branches per
file**; frontend statements/functions also require 95%. Tests must be updated
with every application change; the WaveAlert360-only policy is in `AGENTS.md`.
Runtime dependencies are pinned to tested versions, checked against the local
environment, and checked for Linux/Python 3.12 wheel availability before release.

Local verification uses the signed-in SQL Entra administrator and creates a
uniquely named `wa360_test_<random>` **Basic test database**, plus a uniquely
named temporary firewall rule. It never uses the application database. Both
are removed in `finally`, including on test failure. This incurs a small,
temporary Azure SQL charge; forcible process/machine termination can interrupt
cleanup. The database guard rejects production names before accessing tables.
Exact per-run resource names and cleanup status are retained in
`.test-results/sql-leases/` for recovery after interrupted runs.
Keep Azure CLI authenticated in the configured subscription. Docker is not
required on this Windows workstation.

CI uses a disposable SQL Server 2022 container with an ephemeral password
instead of Azure credentials:

```text
python tools/verify.py --database-container
```

Install declared Python/npm dependencies and Playwright's browser first.
Windows uses Edge; CI installs Chromium and tests Python 3.12, matching the
cloud runtime. Local Python may differ and is recorded in test output.
CI fetches the development portal's public configuration for anonymous
Microsoft sign-in readiness; it contains no credentials.

`infra/publish.ps1` always runs the full gate before application/cloud mutation,
even with `-SkipMigration`. It deploys the already-tested frontend build rather
than rebuilding after publishing the API. A source/artifact fingerprint and
one-hour freshness check reject changed or stale candidates. Automated tests
also deliberately fail verification and execute the real PowerShell publish
script to prove no Azure command is reached.

Reports are under `.test-results/`: the release result/fingerprint, JUnit XML,
coverage JSON/XML/HTML/LCOV, browser reports and failure diagnostics. The
GitHub Actions workflow uploads these reports on success or failure. The
workflow only becomes active when committed/pushed; server-side required-check
branch protection is a separate repository setting, not configured by a local
workflow file.

### Coverage and verification boundaries

| Area | Automated checks |
| --- | --- |
| Authentication | Real RSA-signed fixture tokens; issuer/audience/tenant/scope/expiry and malformed claims; roles read from SQL, not token role claims |
| Authorization | Global Admin, site-scoped Operator, tenant isolation, revoked/disabled access, self-lockout prevention |
| Inventory | Registration, MAC uniqueness, assignment history, optimistic conflicts/concurrent updates, credential rotation/revocation and hashed storage |
| Site configuration | Creation, coordinates and relationships, draft policy validation/versioning; no activation |
| Audit/data | Real FK/unique/JSON/check constraints, transaction rollback, migration replay/checksums and runtime-role audit immutability |
| NWS | Parsing, bounded responses, duplicate/out-of-order work, failures/staleness, evidence failures and bounded retention; never infer green |
| Portal | Real DOM behavior and browser forms, roles, identity/photo states, responsive text, account ambiguity, validation/errors and unsafe text |
| Release | Lint/type/build/coverage failures block; test identities do not enter production bundles; changed candidates rejected |

This is not a claim that every possible failure is covered or that regressions
are impossible. Coverage is for `backend/wavealert`, `function_app.py` and
`portal/src`, not archived V1 software, firmware or physical behavior.
Full tenant/site/device edit/delete functionality is **not implemented** and
is not described as tested. See `portal/tests/README.md` for browser details.

The test HTTP bridge exists only in excluded test files, binds to loopback,
requires a disposable database, and verifies fixture JWT signatures using
an in-memory test key. It is not a production authentication bypass. Real
MSAL is used in compiled E2E, but seeded test sessions do not verify actual
Microsoft password/MFA/consent or customer cross-tenant policy. Anonymous
sign-in readiness does exercise Microsoft's live login page.

Graph invitations, profile photos, NWS HTTP and Blob persistence boundaries
use controlled fixtures; no invitation emails are sent. The SQL test client
uses Microsoft's bundled driver, while deployed Functions use ODBC 18 and
managed identity. Azure trigger hosting, live external-service permissions,
availability, and actual device/physical lamp verification require separate
staging/commissioning checks. No automated test uploads firmware or switches
hardware outputs.

The older `backend/tools/verify_live.py` writes sandbox records into its target
database and is deliberately **not** part of this gate. Do not run it against
production/customer records or substitute it for disposable verification.

## API summary

All paths start with `/api/`. Human endpoints require Microsoft API bearer
tokens; the device endpoint requires its own device credential.

| Method/path | Purpose |
|---|---|
| `GET health/live` | Public, non-sensitive liveness |
| `GET v1/me` | Current role, memberships and disabled control capabilities |
| `GET/POST v1/tenants` | Scoped listing / administrator creation |
| `GET/POST v1/sites` | Scoped listing / administrator creation |
| `GET/POST v1/devices` | Scoped listing / administrator registration |
| `PUT v1/devices/{id}/assignment` | Administrator assignment with expected version |
| `GET v1/devices/{id}/history` | Administrator assignment history, including previous tenants |
| `POST/DELETE v1/devices/{id}/credentials` | Administrator credential rotation/revocation |
| `POST v1/devices/{id}/acknowledgements` | Scoped acknowledgement; does not clear a physical fault |
| `GET/PUT/DELETE v1/devices/{id}/warning-control` | Read / save / end a software-only operator choice with expected control and assignment versions |
| `GET v1/sites/{id}/history` | Scoped NWS retrieval history |
| `GET/PUT v1/sites/{id}/policy` | Read policy / administrator draft save with expected version |
| `GET/POST v1/access` | Administrator access listing/grants |
| `POST v1/access/invite` | Administrator B2B Operator invitation |
| `DELETE v1/access/{id}` | Administrator scope revocation |
| `POST v1/users/{id}/disable` | Administrator user disable; self-disable rejected |
| `GET v1/audit` | Administrator audit history |
| `GET v1/admin/health` | Administrator database/worker readiness |
| `POST device/v1/check-in` | Authenticated device report and commissioning instruction |

List endpoints accept `limit=1..200` and `offset`. The initial portal displays
up to 100 records per list and labels that limit; use API pagination for larger
inventories. NWS run/evidence retention is 30 days; audit records are not deleted
by the runtime. Unit IDs stay stable across site assignments.

The device warning panel separates NWS-based recommendations, the operator's
saved choice, and actual device reports. NWS-to-color mapping is not active, so
no automatic color is invented and **Use NWS** remains unavailable. **End
override** is still available to clear a saved choice. **Keep current color**
requires a recent, unambiguous, non-simulated report; it only fills the color
choice and still requires a reason, end time and Submit. Reports pulse gently
only while recent, stop after 180 seconds without a newer report, and respect
reduced-motion settings. This is report freshness, not physical lamp verification.
