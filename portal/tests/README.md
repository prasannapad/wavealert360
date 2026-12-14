# Frontend verification

Run from `portal` after the normal locked dependency restore:

```powershell
npm run check
npm run check:tests
npm run test:unit
npm run build
npm test
```

`test:unit` imports the real `src/main.ts` into the actual `index.html` in
jsdom. Only MSAL, network, dialog and image-decoding boundaries are substituted.
It exercises authentication selection/redirects, configuration validation,
profile-photo consent and validation, role/scope changes, safe text rendering,
empty/stale/reported states, navigation, dialogs, all forms and actions,
optimistic versions, failures and duplicate-action suppression. V8 coverage
includes **every `src/**/*.ts` file** and enforces **95% per-file statements,
branches, functions and lines**; thresholds and exclusions are not relaxed.
Reports are written to `..\..\.test-results\frontend-coverage`, relative to
this directory. Vitest also writes `..\..\.test-results\frontend-unit.xml`
(JUnit).

`npm test` preserves the development-server workspace regressions, including
desktop/mobile layout, typography, identity, roles, denied access, scope pickers
and photo states. Those tests intentionally substitute the Vite MSAL import and
application responses; they are UI regressions, **not backend evidence**.

## Compiled application + disposable SQL

The required `test:e2e` suite is separate and never substitutes application API
responses or the application's MSAL implementation. First start the isolated
SQL-backed HTTP test host. It must not point at Azure, customer records, real
invitation mail, firmware or hardware.

```powershell
npm run build
$env:PORTAL_TEST_BUILT = "1"
$env:WAVEALERT_TEST_API_URL = "http://127.0.0.1:4290"
# Supply this through the environment/secret store; never echo it.
# WAVEALERT_TEST_CONTROL_TOKEN must match the isolated test host.
npm run test:e2e
Remove-Item Env:PORTAL_TEST_BUILT
```

The Playwright server runs **`vite preview` over the existing `dist` candidate**
at `http://localhost:4280`; it does not rebuild or reuse a running server.
The suite fails (rather than skips) without built mode, the control token,
or a working host. Keep port 4280 available and unset `PORTAL_URL` locally;
built mode explicitly rejects `PORTAL_URL`. Both local server modes use
`reuseExistingServer: false` and `--strictPort`.

The test-only preview configuration (`tests\preview.config.ts`) serves real
network responses with the **compiled candidate's unchanged SWA global
headers**. Anonymous startup checks the exact production CSP, then uses the
candidate's real public Entra configuration and reaches the live Microsoft
login form without submitting credentials. Authenticated synthetic sessions
mark only their local document request; the preview middleware appends **only
the isolated API origin to `connect-src`**. No production CSP file or compiled
asset is changed. Each authenticated page asserts there were no CSP violations.
Serving these headers through the real preview socket, rather than fulfilling
the document in Playwright, also preserves Chromium's loopback address-space
classification and local-network protections.

### Isolated host contract

* `WAVEALERT_TEST_API_URL` defaults to `http://127.0.0.1:4290`.
* `POST /__test__/reset` with `X-Test-Control` resets disposable synthetic SQL
  data before **each** test. It seeds Admin, Operator, tenant `E2E Coast` and
  site `E2E Beach`, no devices; Operator is scoped to the seeded site.
* `GET /__test__/session?role=admin|operator` with the same control header returns
  `{configuration, account, idToken, accessToken, clientInfo}`. `account` is an
  MSAL `AccountInfo`; `clientInfo` is the base64url-encoded Microsoft `uid`/`utid`
  structure. The ID token must contain a usable account identity and expiry.
* Public directory: `11111111-1111-4111-8111-111111111111`; SPA client:
  `22222222-2222-4222-8222-222222222222`; API client:
  `33333333-3333-4333-8333-333333333333`.
* Bearer tokens must be **signed and genuinely verified** by the isolated
  backend. Roles, enabled status and memberships must be loaded from real SQL
  for every request, not trusted from a role claim or a browser fixture.
* The host serves real `/api/v1` handlers and supports CORS/preflight for
  `http://localhost:4280` (also allow `http://127.0.0.1:4280` for local tools),
  `Authorization`, `Content-Type`, GET/POST/PUT/DELETE/OPTIONS.
* Every required endpoint, including draft policy/history, one-time credential
  issue/rotation/revocation, acknowledgements, access grants/revocation,
  disable and immutable audit, must persist against the disposable database.
  No invitation endpoint is exercised by this suite.

The browser first loads the anonymous compiled candidate. The tests execute
the **installed unmodified MSAL browser distribution** and call
`getTokenCache().loadExternalTokens(...)`, then reload the candidate, whose
own bundled SDK reads the seeded session cache. Authenticated synthetic sessions
fixture Microsoft discovery/authorize boundaries and Graph photo responses.
The anonymous smoke does **not** intercept Microsoft responses.
The Graph cache token is separate and test-only. Public config points directly
to the real HTTP host; no `/api/v1` browser route interception is registered.

HTTPS remains mandatory for remote API endpoints. HTTP is accepted only when
**both the portal hostname and API hostname are explicit loopback hosts**
(`localhost`, `127.0.0.1`, `[::1]`), supporting real local development without an
authentication bypass or a test identity in production.

The suite covers anonymous sign-in, actual SDK cache use, admin dashboard,
tenant/site/device creation, HTML-safe names, assignment/unassignment/history,
stale version rejection, draft policy persistence, credential rotation and
revocation, acknowledgements, audit, operator scope, denied admin operations,
grant/revoke and immediate disable with the same bearer token. Screenshots,
traces and videos are disabled for this suite to avoid credential artifacts.
Each multi-step SQL-backed test has a 120-second overall budget. Individual
assertions retain Playwright's five-second default; API calls and mutation
response waits have 15-second limits. Mutation waits require an actual
POST/PUT/DELETE/PATCH response (never a successful OPTIONS preflight), assert
HTTP success, and wait for the UI refresh to finish.

### Reports and artifacts

Paths are relative to the repository root and are separate between suites:

| Suite | JUnit | HTML | Artifacts |
| --- | --- | --- | --- |
| Workspace UI | `.test-results\browser-workspace\junit.xml` | `.test-results\browser-workspace\html` | `.test-results\browser-workspace\artifacts` |
| Compiled application | `.test-results\browser-application\junit.xml` | `.test-results\browser-application\html` | `.test-results\browser-application\artifacts` |
| Deployed smoke | `.test-results\browser-deployed\junit.xml` | `.test-results\browser-deployed\html` | `.test-results\browser-deployed\artifacts` |

Running one suite does not erase another suite's reports. Re-running the same
suite replaces that suite's previous report. HTML reporters never open a
browser automatically. Failed application runs attach sanitized browser
network errors without request headers or bearer tokens.

### Browser selection

Windows defaults to installed Edge; other systems default to Playwright
Chromium. Set `PLAYWRIGHT_BROWSER_CHANNEL=chromium` (or an empty value) on CI
and provision Chromium using
the existing Playwright installation (`npx playwright install chromium`).
`CI=true` also defaults to Chromium. `PLAYWRIGHT_BROWSER_CHANNEL=msedge` selects
Edge explicitly. `PLAYWRIGHT_CHANNEL` remains a supported lower-priority alias.
`PLAYWRIGHT_EXECUTABLE_PATH` optionally selects an existing browser executable.
All browser suites, including the deployed smoke, honor these settings.

## Deployed anonymous smoke

`PORTAL_URL=<development deployment>` followed by `npm run test:live` preserves
the deployed CSP/anonymous startup/real Microsoft sign-in smoke against actual
SWA responses, rather than the test preview middleware. Do not equate fixture-backed identity
boundaries with verification of real Entra consent, invitation delivery, Graph
availability, NWS availability, or physical lamp behavior.

Frontend commands are only part of release verification. The repository's full
release verification remains required before deployment; passing coverage does
not establish hazard-policy correctness or hardware safety.
