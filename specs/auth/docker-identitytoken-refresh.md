# Docker identity-token refresh support

<!-- doc-type: reference -->

- Status: Proposed full product requirements and engineering design; awaiting
  owner approval. No implementation or merge is authorized.
- Tracking issue: [#148](https://github.com/toddysm/regshape/issues/148).
- Design item: [#282](https://github.com/toddysm/regshape/issues/282).
- Prepared: 2026-12-07 (UTC).
- Evidence baseline: [main at ac3a1ac2](https://github.com/toddysm/regshape/commit/ac3a1ac26823601bf319de82d52e89a4e1677bef).
- Publication: Ready-for-review pull request from
  `prd/docker-identitytoken-refresh-c5557469`, using normal hosted continuous
  integration (CI) and automated review. Publication is authorized; design
  approval, implementation, release and merge remain separate owner gates.
- Location: Follow the established [authentication specifications](./)
  rather than introducing a separate requirements directory.

## Part I - Product requirements

### 1. Executive overview

Developers who already authenticated through Docker should be able to use
RegShape's Python software development kit (SDK) and command-line interface
(CLI) when their credential store holds an identity token rather than a
password. The library will recognize that credential, exchange it for a
registry access token, and reuse it in ordinary and pooled operations.
The driver is the interoperability gap reported in #148, discovered during
review of [#146](https://github.com/toddysm/regshape/pull/146).

### 2. Problem and evidence

The issue reports that `auths.identitytoken` is ignored and identity-token
helper output is not carried separately from username/password. Inspection
confirms that [credential resolution](../../src/regshape/libs/auth/credentials.py)
returns a two-value tuple, while [ordinary authentication](../../src/regshape/libs/auth/registryauth.py)
and [pooled authentication](../../src/regshape/libs/auth/download.py) only
attempt refresh after a rejected password GET with Azure Container Registry
(ACR)'s all-zero sentinel username.

Docker's documented helper representation is **`Username: "<token>"` and
`Secret: "<opaque identity token>"`**, not a required `identitytoken` JSON field.
The design supports that standard representation as well as explicit
identity-token fields returned by helpers.

> NOTE: The available evidence is one maintainer report, source inspection and
> protocol documentation. No three-customer dataset, production failure rate,
> adoption baseline or live-registry certification is available. None is
> invented to satisfy a cloud-service product rubric.

### 3. Customer scenarios

**S1 - Existing Docker login.** The developer described by #148 has completed
Docker login and then requests a private manifest or artifact through RegShape.
Their selected configuration contains an identity token, or their selected
helper returns `<token>`/`Secret`. Today the token is missed or sent as a Basic
password. After this change, the library resolves one credential snapshot and
directly exchanges the identity token for an access token. The developer
receives the existing operation result without another login or credential
rewrite. Docker Hub's historical credential keys remain discoverable.

**S2 - Pooled download and expiry.** The same developer starts a parallel blob
or artifact download. Workers reuse the original resolved identity token and
the existing per-repository single-flight provider. Peers share a negotiated
access token; expiry causes another refresh grant using the same snapshot,
not another helper call. The existing progress, verification and output
publication contracts remain unchanged.

**S3 - Rejection and recovery.** The stored identity token is revoked, malformed,
or rejected. The operation reports a sanitized authentication failure instead
of silently trying anonymous access or a different stored password. The
developer renews credentials with the tool that originally obtained them and
starts a new client/operation. A Basic-only registry needs a real password
pair; an identity token is never a Basic credential.

**S4 - Existing integration.** A Python caller still unpacks
`resolve_credentials(...)` into two values, or uses ordinary passwords,
anonymous access or ACR's sentinel-password convention. Those established
password/anonymous results and ACR exchange semantics remain compatible.
If the old tuple-only API encounters identity material, it reports how to
use the new API instead of losing that material or returning a fake password.

### 4. Outcomes, scope and non-goals

The outcome is successful reuse of existing identity-token credentials
without identity substitution, extra logins or CLI-owned authentication.

| Requirement | Priority | Acceptance criterion |
| --- | --- | --- |
| R1 - Recognize stored tokens | Must | Read nonempty config `identitytoken`, standard helper `<token>`/`Secret`, and helper `IdentityToken`/`identitytoken`; token-only entries do not require a username/password. |
| R2 - Carry separate material | Must | Use a typed immutable username/password/identity-token snapshot; never infer an ordinary password is an identity token or merge credentials across sources/keys. |
| R3 - Exchange correctly | Must | Both ordinary paths and pooled auth directly POST an identity-token refresh grant with `client_id=regshape`, service and applicable scope; only the resulting access token authorizes registry requests. |
| R4 - Preserve compatibility | Must | Keep old positional arguments, tuple results for password/anonymous callers, precedence, Hub aliases, exact writes/removals, ACR fallback and existing operation output. Explicitly document the identity-bearing legacy projection error. |
| R5 - Fail safely | Must | Validate token inputs/realms, close and bound new exchanges, reject redirects, preserve scope/origin checks and surface failures without token disclosure or identity downgrade. |
| R6 - Preserve pooled isolation | Must | Snapshot once, copy identity material without store I/O, update strict safe-fork checks and retain single-flight, expiry, retry ownership and token-generation behavior. |
| R7 - Deliver documentation/tests | Must | Focused regression tests run through existing pipelines; final library/user documentation matches the delivered contracts. |

Non-goals: device-code login, new CLI credential flags, requesting offline
tokens, persisting or rotating refresh tokens returned by servers, copying
identity material during `auth login`, credential-store migration, new
backends, implicit registry/repository defaults, broad hardening of unrelated
legacy GET behavior, new telemetry storage, or release publication.

### 5. Existing internal solution

Extend the existing resolver and transports. Reuse Docker configuration/helper
selection, the shared HTTP instrumentation, pooled token parsing/redirect
guards, existing scope locks and [Hub identity design](docker-hub-identity.md).
Preserve ACR's password-based compatibility path rather than treating it as
the general Docker identity-token representation.

### 6. External compatibility

[Docker's login/helper documentation](https://docs.docker.com/reference/cli/docker/login/#credential-helper-protocol)
defines the `<token>` username marker.
[Distribution's OAuth2 protocol](https://distribution.github.io/distribution/spec/auth/oauth/)
defines form-encoded refresh grants and the client identifier. Tokens are
opaque; RegShape will not parse them as JSON Web Tokens or derive identity
from their contents. This is protocol interoperability, not a claim of
competitive differentiation or support for every provider's login flow.

### 7. Desired customer experience

Non-auth CLI operations continue constructing a library client and rendering
their existing results/errors. There is no new flag or implicit login.
Python callers can resolve the full snapshot or supply an explicit identity
token through the proposed APIs in [PM-2](#pm-2-apis).

`auth login` remains an explicit username/password verification-and-storage
operation. A complete explicit pair bypasses stored-token resolution. Without
that pair, a token-bearing tuple projection fails before prompting, verification
or storage, with guidance to supply explicit login credentials or use the
identity-aware SDK/non-auth workflow. `auth logout` retains exact-key erasure.

Graphical user interfaces and agent-specific protocols are not applicable:
this is a library/CLI capability. Infrastructure-as-code templates such as
Bicep, Terraform and Helm are not applicable because no resource is deployed.
Packaging and published version metadata are unchanged.

### 7A. Primary output samples

These are proposed Python outputs from synthetic fixtures, not live results.
For a valid stored token, the new snapshot excludes all credential fields
from its representation:

```python
credentials = resolve_auth_credentials("registry.example.com")
print(credentials)
```

```text
RegistryCredentials()
```

After the client completes the challenged identity-token exchange:

```python
response = client.get("/v2/")
try:
    print(response.status_code)
finally:
    response.close()
```

```text
200
```

For a rejected identity-token refresh, the existing exception formatting
renders the proposed sanitized error:

```text
AuthError: Identity-token refresh failed : Status code: 401
```

For an identity-bearing result requested through the old tuple API:

```text
AuthError: Stored credentials include an identity token; use resolve_auth_credentials, or supply explicit username/password for auth login
```

Final documentation must reproduce tested errors and command formatting;
these samples do not change unrelated command success text.

### 8. Goals and measurable exit criteria

At design approval, R1-R7 and the API/compatibility choices must be approved.
At implementation review, all mapped synthetic config/helper/transport cases
must pass, including zero Basic/anonymous GETs in the direct identity branch,
zero additional worker credential lookups and zero credential canaries in
captured diagnostics. At delivery close-out, all required children and final
documentation must be complete.

Baseline: current source lacks explicit identity-token handling; the test
baseline must reproduce that failure before implementation. Target: the
defined test matrix passes before merge. Guardrails: unchanged password/ACR
tests, no new credential-store writes, bounded responses and request counts.
No production conversion/adoption claim follows from passing synthetic tests.

### 9. Pricing

No pricing or billing impact: this is local open-source library functionality.

### 10. Performance and scale

The direct identity branch uses one token POST per negotiation, not GET plus
POST. Resolution performs no token network request. Preserve the existing
pool's 32-scope bound, per-scope lock and caller-specified pool/worker limits.
Do not increase retry budgets or introduce a refresh loop inside negotiation.
Access-token responses accept at most 1,048,576 decoded bytes; test both that
boundary and one byte over it. Each new exchange has a positive finite
per-request timeout, using the client's configured timeout where supplied.

> NOTE: No new latency percentile, throughput or availability service-level
> objective is approved. This is not a hosted service. Validate deterministic
> request/lookup counts and existing concurrency guards; a per-request timeout
> is not an overall operation deadline or a measured performance guarantee.

### 11. Observability and troubleshooting

Use existing authentication-grouped HTTP/debug/request-report signals and
sanitized errors. No token values, helper output, token response bodies or
secret-bearing URL queries may enter newly affected diagnostics.

| Detect | Diagnose privately | Resolve |
| --- | --- | --- |
| Refresh status 401/403 | Selected credential source and provider login state; do not print tokens | Renew with the original provider/Docker login tool, then construct a new client |
| Invalid token type/conflict | Selected config entry or helper protocol, without sharing secret values | Repair the source; do not substitute another identity |
| Legacy projection error | Tuple-only caller or implicit `auth login` reuse | Use the full snapshot API/non-auth operation, or supply explicit login credentials |
| Basic-only challenge | Registry authentication scheme | Use a real username/password pair, not the identity token |
| Unsafe realm/redirect/oversized response | Registry/token-server configuration and sanitized status | Correct the server; do not bypass token safety or retry as anonymous |
| Timeout/transport failure | Existing proxy, TLS and connectivity diagnostics | Repair connectivity; retry through the existing caller-owned policy |

Configuration selection remains the first existing override, `DOCKER_CONFIG`
file, or default file. A missing override is not isolation. Existing unreadable
or malformed whole-file handling and Hub/non-Hub helper-fault policy remain
documented; token recognition does not silently change them.

### 12. Security

Identity/refresh tokens are secrets, distinct from the access token sent in
`Authorization`. Resolution is read-only, no permissions or identities are
created, and repository scopes remain those requested by the operation.
HTTPS is the default; a known HTTPS origin cannot send identity material to
an HTTP token realm. The existing explicit insecure setting permits HTTP,
not an automatic downgrade. No new key store, encryption scheme, managed
identity, role assignment or compliance certification is introduced.

### 13. Risks and open approval decisions

The owner is the design approver; the implementing work-item owner is
responsible for its mitigation and evidence.

- Tuple compatibility: choose an additive full-snapshot resolver, not a
  three-element replacement for the existing tuple. Token-bearing legacy
  calls intentionally fail with migration guidance.
- Standard versus extended helper output: support the documented sentinel
  and explicit fields; conflicting nonempty representations fail rather than
  guessing which identity wins.
- Identity downgrade: explicit/stored identity material wins Bearer
  negotiation; rejection cannot enable password, anonymous or ACR fallback.
- Unsafe pooled adaptation: update the strict attribute/credential checks,
  not just worker copying. New built-in state must remain forkable without
  permitting modified/custom state.
- Token-server compatibility: an OAuth POST rejection, including 404, is
  explicit failure for identity-only material. An unauthenticated GET cannot
  safely recover that identity.

> NOTE: Explicit-token API naming, the token-bearing legacy projection error
> and the no-downgrade policy are proposed choices for owner approval, not
> previously approved requirements or implemented behavior.

### 14. Rollout and milestones

Dates are not committed. Design preparation occurred on 2026-12-07 (UTC).
The sequence is owner approval of this design/breakdown, dependency-ordered
implementation and review, final documentation, then an authorized inventory
close-out. Implementation cannot start until approval and testing-mode/build
authorization are recorded. Private/public cloud preview phases are not
applicable to this local library fix.

The existing unreleased 0.2 authentication documentation is the proposed
release context, not an authorization to change version numbers, publish
packages or announce a launch. All components ship in one package after the
reviewed changes are integrated; there is no regional deployment/backfill.

## Part II - Engineering design

### A. Abstract

This design adds Docker identity-token interoperability to RegShape's existing
credential resolution and authentication paths. A new immutable credential
snapshot carries username, password and identity token separately. A new
identity-aware resolver shares the existing precedence and alias machinery;
the old two-value resolver remains a compatible password/anonymous projection
and explicitly rejects token-bearing snapshots. Config identitytoken entries,
Docker's documented helper token sentinel and explicit helper token fields
are recognized without changing or migrating stored credentials. On a Bearer
challenge, an identity token causes a direct form-encoded refresh grant using
the existing client identifier, service and scope. Ordinary middleware,
non-middleware and pooled workers use that same material and shared bounded
exchange helpers. Existing password and anonymous GET negotiation and the
ACR-specific password fallback remain intact. New identity exchanges validate
their realms, reject redirects, apply finite timeouts, bound response parsing
and keep secrets out of diagnostics. Pooled credential copying and strict
safe-fork checks change together, while scope locks, token expiry and generation
rules remain unchanged. Focused mocked and loopback tests and final user
documentation are required before the capability can be recorded as delivered.

### B. Prerequisites

[#148](https://github.com/toddysm/regshape/issues/148) is the immutable problem
source; Part I is the proposed detailed requirements. The owner authorized
design preparation only. The current Hub aliases and authentication/reporting
infrastructure are present at the stated main baseline; no unmerged
predecessor or active overlapping pull request was found at capture time.
Recheck upstream and ownership before implementation.

### C. Introduction

The current resolver cannot express identity material without overloading a
password. Adding refresh logic alone would leave config-only credentials
unreachable and Docker's `<token>` helper value misclassified. The chosen
change therefore spans resolution, client snapshots and negotiation. It
addresses the concrete review discovery now without reimplementing Docker
login or expanding the CLI's responsibilities.

### D. Design

#### D1. Components and data flow

```text
Explicit SDK input        Selected Docker config/helper
         \                  (existing precedence/Hub keys)
          +--------------------------+
                                     |
                      resolve_auth_credentials
                                     |
                       RegistryCredentials snapshot
                           /                 \
          resolve_credentials projection    RegistryClient (snapshot once)
          pair or explicit token error        /                 \
                                     AuthMiddleware       DownloadTransport
                                     or direct path       safe worker forks
                                            |                  |
                                  registryauth.authenticate   per-scope provider
                                            \                  /
                                             shared token helpers
                                                     |
                              POST validated realm, form refresh grant
                                                     |
                                  access token -> registry retry/result
```

| Component | Change and existing-feature impact |
| --- | --- |
| [credentials.py](../../src/regshape/libs/auth/credentials.py), [auth exports](../../src/regshape/libs/auth/__init__.py) | R1/R2/R4: introduce typed full resolution; legacy wrapper shares that engine. Reuse helper selection, config decoding and aliases instead of maintaining two lookup chains. |
| [dockercredstore.py](../../src/regshape/libs/auth/dockercredstore.py) | R1/R5: retain standard helper execution/miss and Username/Secret validation. Preserve additional token fields for resolver validation; no helper storage/protocol rewrite. |
| [TransportConfig/RegistryClient](../../src/regshape/libs/transport/client.py) | R3/R4/R6: append keyword-only explicit token configuration, resolve once, carry private token state, update pipeline/direct calls and safe-fork guards. |
| [AuthMiddleware](../../src/regshape/libs/transport/middleware.py) | R3/R5: accept separate keyword-only token and pass trusted origin/timeout to identity-aware negotiation. Retain 401 origin validation and retry construction. |
| [registryauth.py](../../src/regshape/libs/auth/registryauth.py) | R3/R4/R5: direct identity POST branch before legacy GET; preserve old password/anonymous and gated ACR branches. |
| [auth/download.py](../../src/regshape/libs/auth/download.py) | R3/R5/R6: direct identity branch; reuse bounded validation/parsing and preserve expiry metadata. |
| [transport/download.py](../../src/regshape/libs/transport/download.py) | R6: copy identity_token to context/provider/workers; compare it in strict fork eligibility, retain locks/scope/generation/retry ownership. |
| Proposed private `libs/auth/_token.py` | R3/R5: extract shared realm validation, form construction, redirect hook and bounded payload parsing from existing prior art. No new public module contract or independent client. |
| Existing [authentication](../../src/regshape/tests/test_auth.py), [client](../../src/regshape/tests/test_transport_client.py), [middleware integration](../../src/regshape/tests/test_client_middleware_integration.py), [download](../../src/regshape/tests/test_download_transport.py) and [report integration](../../src/regshape/tests/test_request_report_integration.py) tests | R7: focused new cases and directly dependent mocks/fixtures; preserve old behavior rather than rewrite unrelated tests. |

#### D2. Credential representation and selection

`RegistryCredentials` is a frozen dataclass with optional string `username`,
`password` and `identity_token` fields, all excluded from repr, defaulting to
`None`. It is not iterable or a drop-in tuple. A usable identity token does not
require either of the other fields. Ordinary stored pairs remain complete;
anonymous material has all fields `None`.

`resolve_auth_credentials` becomes the single lookup implementation.
`resolve_credentials` calls it and returns the two existing values only when
there is no identity token. Token-bearing projection raises the error in
section 7A, including when a password pair is also present, so a tuple consumer
cannot accidentally select a different authentication route.

Complete explicit username/password input, including existing empty-string
semantics, bypasses storage. Partial pairs retain stored-lookup behavior.
A nonempty explicit identity_token bypasses storage, but combining it with
any explicit username/password is rejected before I/O. Explicit empty or
non-string tokens fail; there is no silent storage fallback for invalid input.

For stored sources, absent/empty string tokens mean no token. Present
non-string explicit token fields, including null, fail with sanitized
`AuthError`. Inspect config `identitytoken` before optional password decoding:
it is sufficient even if an accompanying `auth` is absent or unusable.
Retain a usable pair from that same entry when available, never another entry.
Do not log invalid base64 input or decoder values.

For helpers, collect nonempty `IdentityToken`/`identitytoken` fields plus
`Secret` when `Username` equals the exact `<token>` sentinel. Equal token
representations agree; different nonempty values fail. Sentinel Username/Secret
are not retained as a password pair. An explicit token with a real complete
helper pair can retain both, with the token preferred for Bearer challenges.
An empty sentinel Secret is a logged empty helper result unless another
valid explicit token field is present.

Validate recognized explicit token fields/conflicts in the common resolver
outside the exception handler that implements non-Hub helper-I/O fallback;
these invalid material errors must propagate. Existing helper-process,
Username/Secret-type and miss handling keeps its documented Hub/non-Hub
policy. Do not broadly catch the new resolver's `AuthError`.

Keep source/key precedence: complete explicit material, selected helper,
then auths, then anonymous. The first usable entry wins within that ordering;
a later alias's token does not override an earlier complete password pair.
Config loads and helper queries retain current bounds and selection semantics.
Resolution never invokes token endpoints, verifies, stores or removes.

#### D3. Authentication branch selection

For Basic, use only a real complete username/password pair in the snapshot.
Identity-only material raises `AuthError`; do not encode `<token>` or the
identity token as Basic credentials.

For Bearer with an identity token, validate the challenge then directly POST:

| Form field | Value |
| --- | --- |
| `grant_type` | `refresh_token` |
| `refresh_token` | Exact opaque identity_token string, never logged |
| `client_id` | Existing constant `regshape` |
| `service` | Parsed service, preserving the existing ordinary required/pooled optional policy |
| `scope` | Applicable existing ordinary challenge scope or pooled expected repository scope |

Use form encoding, not JSON or a URL query. No username/password form field,
Basic auth argument, preliminary token GET or `access_type=offline` is added.
Explicitly suppress session-inherited and `.netrc` Basic auth for this branch;
use an explicit no-op authenticator rather than `auth=None`, which can still
enable Requests credential discovery. Preserve environment/proxy handling.
A caller's session must not inject password credentials into the refresh request.
Returned `access_token` is preferred over `token`. Require a nonempty valid
ASCII Authorization token without whitespace/control characters. Keep
pooled expiry/issued-at validation and cache binding. Do not persist a returned
refresh token or add a refresh-token rotation mechanism.

Without identity material, keep legacy GET behavior. Only GET 401 with
username `00000000-0000-0000-0000-000000000000` and nonempty password enables
the existing ACR refresh fallback. Preserve its original GET rejection on
failed fallback. A failed direct identity exchange has no original GET and
must report its own failure without activating ACR or another identity.

#### D4. Shared safety and lifecycle

Use the existing `http_request` path inside the existing
`observe_authentication` context, preserving request-report grouping and
authentication-body/query/header suppression. Extract shared helpers from
the pooled path; do not implement a second version of its guards.

New identity requests use credential-free absolute HTTP(S) realms, reject
fragments/backslashes/whitespace/control characters, forbid HTTPS-to-HTTP
downgrade from a known base origin, and reject every token redirect in a
response hook before Requests can buffer it. Direct authentication without
a base_url permits only HTTPS for identity exchange; an explicitly supplied
HTTP base origin is required to use HTTP. Integrated clients continue
validating the actual challenge issuer before negotiation.

Use `stream=True`, `allow_redirects=False`, `Accept-Encoding: identity`,
positive finite timeout, bounded decoded JSON and `ClosingResponse`.
Close each discarded/successful response; cleanup errors retain existing
primary-error reporting. HTTP rejection, decoding, payload/type, size and
transport errors in the identity branch become sanitized `AuthError`, without
raw response bodies, endpoint queries, credential values or unsafe exception
chains. Do not claim these changes harden unrelated legacy GET paths.

The client retains one snapshot for its lifetime. A download context copies
that snapshot; workers never resolve storage again. Existing successful
per-scope single-flight negotiation and expiry invalidation remain. Failed
refresh does not cache exceptions, advance generation or publish a partial
token; later operations can retry under existing policies without a new
inner retry loop. Refreshing stored credentials requires a new client.

### PM-1. Requirements traceability

| Requirement/scenario | Design | Validation/delivery |
| --- | --- | --- |
| R1, S1 | D2 token forms and existing source/key selection | #283 config/helper/alias tests |
| R2, S1/S4 | D2 full snapshot and legacy projection | #283 separate material/compatibility/error tests |
| R3, S1/S2 | D3 direct grant, all authentication entry points | #284 POST body/count and path matrix |
| R4, S4 | D2 precedence, D3 password/anonymous/ACR preservation | #283/#284 legacy tests; #285 migration guidance |
| R5, S3 | D2 validation, D3 no downgrade, D4 safe exchange | #283/#284 rejection, boundary and non-disclosure tests |
| R6, S2 | D4 snapshot/lock lifecycle and strict fork comparison | #284 lookup-count, fork, single-flight and expiry tests |
| R7, S1-S4 | Existing source and test conventions; final references | #283/#284 source contracts and CI; #285 final docs |

No login/device flow, token storage or centralized usage collection is added.
Every new helper and API above serves a listed requirement; non-goals are
exclusions, not silently deferred mandatory work.

### PM-2. APIs

New public exports from `regshape.libs.auth`:

```python
@dataclass(frozen=True)
class RegistryCredentials:
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    identity_token: str | None = field(default=None, repr=False)

def resolve_auth_credentials(
    registry: str,
    username: str | None = None,
    password: str | None = None,
    docker_config_path: str | None = None,
    *,
    use_aliases: bool = True,
    identity_token: str | None = None,
) -> RegistryCredentials: ...
```

The existing resolver's signature and pair return type stay unchanged.
Both entry points use the common engine, including typed/sanitized failures.
Resolution/configuration input errors use `AuthError`, with no secret values.

Add `identity_token: str | None` to `TransportConfig` as
`field(default=None, repr=False, kw_only=True)`. Do not insert a new positional
field before timeout or other old arguments. Token-only config is explicit
material; mixed explicit material fails before helper/network I/O.

Extend `registryauth.authenticate` and `_get_auth_token` with keyword-only
`identity_token=None`, `base_url=None` and `timeout=30`; the additions configure
the identity branch, not a rewrite of existing GET behavior. Extend
`AuthMiddleware` with keyword-only identity_token, timeout and trusted-origin
propagation while retaining its old positional parameters. Extend the existing
keyword-only section of `negotiate_download_token` with `identity_token=None`.
Thread the private state through all built-in client/context/fork call sites.

Python 3.10-3.12 remain supported. This is additive unreleased 0.2 API
evolution with the explicitly documented legacy token error, no deprecation
of ordinary tuple callers, no persisted schema/cache-key version change and
no new REST/queue contract. The grant POST is read-only from RegShape's store
perspective; no credential persistence or automatic rotation is retried.
Existing caller-owned retry budgets govern subsequent attempts.

### PM-3. Metrics, usage and cost

Preserve existing request counts, elapsed-time/byte/status metrics and
authentication grouping for the new POST. Map section 8's guards to synthetic
test assertions and captured diagnostic canaries; map operational failure/
latency investigation to existing optional debug/request reports.

No telemetry backend or customer identifier is introduced. A caller can
retain its existing request reports over time in its own deployment, aggregate
authentication POST frequency and cost, and compare recurring failures.
POST counts are not a reliable identity-token adoption metric because ACR
also uses POST. Per-customer adoption/churn is not measured by RegShape.

> NOTE: Centralized longitudinal usage and per-customer churn measurement from
> a cloud-service PM rubric is a known non-applicable product-model mismatch,
> not a newly approved collection system or a completed adoption metric.

Local cost consists of one token request per direct negotiation, bounded
response memory and existing pool/lock resources. No new infrastructure or
paid dependency is added. Provider network/service charges depend on the
registry; count actual requests rather than inventing a monetary estimate.

### PM-4. Authentication, authorization and networking

No identities, role permissions, firewall rules, private endpoints or network
services are provisioned. Registry-issued scopes and token service determine
access; identity material is sent only to the validated challenge realm,
not the resource URL or redirect destination. A realm can be external to the
registry, as today; credentials/configuration and the trusted registry issuer
remain trust boundaries. Use existing proxy/TLS behavior and explicit insecure
configuration, with the no-downgrade rule in D4. No process-global token cache
or cross-client credential sharing is introduced.

### PM-5. Error handling and edge cases

| Boundary | Required behavior |
| --- | --- |
| Empty/no stored credentials | Retain existing logged empty/miss handling and anonymous flow |
| Invalid explicit token, stored explicit token type or conflicting representations | Sanitized AuthError; no token-specific validation failure swallowed by generic helper fallback |
| Token plus pair in same stored entry | Bearer chooses identity; Basic can use only the actual pair |
| Token plus explicit username/password | Reject before storage/network I/O, not an undocumented precedence choice |
| Missing/unsafe realm, issuer mismatch or pooled scope mismatch | Fail before identity POST, retaining existing issuer/scope errors |
| Identity POST 401/403/404/429/5xx | Report its rejected status; no anonymous/password/ACR downgrade |
| Redirect, timeout, transport or malformed/oversized response | Close/reject with sanitized identity AuthError; no inner retry loop |
| Token expires during pooled operation | Existing single-flight re-negotiation/generation rules; same resolved snapshot |
| Failed concurrent refresh | No cached exception or successful generation; existing peer/retry behavior, not a new guarantee of failure coalescing |
| Store changes after client construction | Existing snapshot remains; construct a new client to observe changes |

No new config/helper response-size policy is silently imposed on unrelated
legacy sources. The new token response bound and existing scope/worker bounds
are enforced; no pagination or persistent partial-write problem is introduced.

### E. Risk identification and assessment

| Category | Assessment | Mitigation |
| --- | --- | --- |
| API/CLI compatibility | Identified: tuple consumers and positional config callers | Additive API, keyword-only field, token error guidance and old-call tests |
| Security/authentication | Identified: secret reuse, redirect leakage and identity downgrade | Separate material, shared safe exchange, no fallback and canary tests |
| Privacy | Identified: repr/debug/report/exception disclosure | Repr exclusions and existing authentication telemetry context; inspect all affected sinks |
| Dependencies | Existing Docker/provider protocol compatibility | Standard sentinel plus explicit fields; clear failure without token parsing |
| Infrastructure/deployment | No infrastructure change | Existing package pipeline; no config backfill/migration |
| Multi-tenancy/noisy neighbor | Existing per-operation concurrent peers, not hosted tenants | Preserve scope locks, pool bounds and retry owner |
| Regression | Each component in D1 is affected | Credential/API, ordinary/middleware, pooled/fork and telemetry regression matrix |

### F. Breaking changes and compatibility

Old password/anonymous API results and positional meanings are preserved.
The tuple API's rejection of token-bearing stored entries is an intentional
behavior change: today these are missed/misclassified, while after this
change losing identity material is an explicit error. Document migration to
the full resolver and automatic client resolution. Implicit `auth login`
cannot verify/store a token as a password; supply an explicit pair instead.
No CLI flag removal, credential deletion, store-format migration or ACR
sentinel removal is proposed.

### G. Security risk management

Reassess secret flow at resolver, immutable repr, config, middleware, shared
HTTP diagnostics, reports and error boundaries. Preserve authentication
annotation and response-body suppression, validate realms before sending
material, reject redirects before buffering and bound token JSON. Tests use
synthetic secret canaries and never the user's store.

There are no cryptography or customer-managed-key changes; helper key
management and refresh-token revocation remain with Docker/provider tooling.
Do not execute token contents, log raw parsing exceptions, add token content
to URLs, or retain returned refresh tokens. The caller controls configuration,
trusted registry authority and optional insecure mode.

### H. Privacy and data sovereignty

Resolution reads existing local credentials; new snapshots are in-memory and
not stored by this feature. Reports/logs stay in the caller's existing chosen
destination and retention policy, without new credential-bearing fields.
Token requests go to the registry-issued realm, possibly in another region;
there is no promise of in-region token processing. Users with residency
constraints must choose a compliant registry/provider endpoint.
No new backups, central telemetry or per-person identity labels are created.

### I. Observability risk management

Resolver logs identify source/miss/failure, never token content. Ordinary and
pooled exchanges retain the existing authentication annotation and physical
HTTP status/count/timing signals. Detect rejection from sanitized status,
unsafe protocol from fixed errors and transport problems from sanitized
failure classification; follow section 11's recovery paths.
The local library has no hosted health dashboard/alerting service. Optional
caller diagnostics expose operational signals, not a new availability promise.

### J. Dependencies

No new package/service dependency. Reuse Requests, existing Docker helper
execution and registry token servers. Their availability, provider limits,
pricing and regional placement remain caller/provider concerns. Helper and
token-server failures are covered in PM-5; do not add an auth/transport import
cycle when extracting `_token.py`.

### K. Deployment and buildout

Integrate dependency-ordered reviewed changes through the existing package
pipeline. No credential/config migration, backfill or new-region automation
is necessary because stored formats are already Docker formats.
Resolution may land before client integration without claiming the feature
delivered; the release must include the complete required breakdown.
No manual user edits are required for valid existing identity-token stores.
Publishing a release remains a separate authorization.

### L. Concurrent-operation isolation

This is not a multi-tenant backend. Retain per-client credential snapshots,
operation-owned pools, worker-local sessions, scope locks and existing
scope/worker/retry limits. No global cache or customer fairness layer is added.
Under contention, existing bounded connection slots and retries govern work;
identity support must not reset those budgets or weaken custom-fork guards.

### M. Regression

Credential tests retain explicit/partial pair, base64/direct pair, helper
selection/miss/fault, Hub/exact-key and anonymous behavior. Client/middleware
tests cover both ordinary paths, direct auth and explicit config positional
compatibility. Pooled tests cover actual identity snapshots, safe-fork
eligibility, custom/mutated-state rejection, scope/single-flight/expiry and
response ownership. Telemetry tests cover secret exclusion and authentication
report grouping. Login/logout tests preserve explicit-pair verification,
preflight, exact writes and token-only no-write errors.

No replication/indexing/billing subsystem is touched. Mixed installed package
versions do not share token cache/storage; old versions still lack identity
support. Update only directly dependent mocks/fixtures and changed source
contracts, not unrelated legacy tests or documentation.

### N. Rollback

Revert the reviewed implementation commits through a normal rollback pull
request or reinstall a prior build. No credential data/schema has changed.
Rolling back restores the old identity-token limitation; users needing access
must use a supported prior password/provider flow, not reinterpret tokens.
There is no irreversible migration or new feature-flag infrastructure.
Release rollback and publication are separately owned/authorized.

### PM-6. Breakdown, estimates and phasing

These are planning estimates in engineering days, not delivery dates or
measured throughput. Estimates include implementation/tests/review preparation;
deployment is existing package integration, not a new service.

| Item | Depends on | Scope | Implement / test / integrate estimate |
| --- | --- | --- | --- |
| [Design #282](https://github.com/toddysm/regshape/issues/282) | Owner review | Current full design, inventory link and approval gate | 0.5 / 0.25 / 0.25 |
| [Resolution #283](https://github.com/toddysm/regshape/issues/283) | #282 approved and integrated | Snapshot, shared resolution/projection, helper/config interpretation, exports, source contracts | 0.75 / 0.75 / 0.25 |
| [Authentication #284](https://github.com/toddysm/regshape/issues/284) | #283 | Config/client/middleware; shared helpers/ordinary/pooled exchange; context/fork guards; telemetry and regression tests | 1.25 / 1.25 / 0.25 |
| [Final docs #285](https://github.com/toddysm/regshape/issues/285) | #283 and #284 | Library/CLI recovery references and validated examples | 0.5 / 0.25 / 0.25 |

Resolution estimate covers credentials/helper/export components. Authentication
estimate covers all ordinary, pooled, shared-helper and telemetry integration
components, including 0.25 day of its integration allocation for rollback
preparation. The long pole is safely updating strict fork/mocking contracts
and preserving ACR/ordinary/pool policy differences, not new infrastructure.
No cross-team dependency or live registry is required for synthetic validation.

The native child issues capture the immutable acceptance criteria. Build must
follow their dependency order, one implementation item per pull request.
Final delivery also needs an authorized close-out inventory pull request before
closing #148; it is a delivery gate, not permission to close the parent here.

### PM-7. Test plan and continuous integration

Use existing pytest files and mocked/loopback fixtures, never actual user
credentials. The [Tests workflow](../../.github/workflows/tests.yml) runs the
normal suite on Linux/Python 3.10, 3.11 and 3.12 and transport selectors with
Requests 2.31.0/urllib3 1.26.20. New tests in these files are picked up by those
selectors; no additional workflow is needed unless implementation reveals a
missing selector. Existing Homebrew, filesystem and benchmark jobs are not
evidence of identity-token interoperability.

| Level | Focused cases |
| --- | --- |
| Resolver/helper unit | Config token-only and token+pair; sentinel and explicit helper fields; equal/conflicting forms; invalid/null/empty types; explicit bypass/mixed input; aliases/source precedence; pair projection/errors; no writes or repr leakage |
| Auth unit | Direct POST only, exact form fields/client_id/scope, returned access token not refresh token, identity versus ACR selection, missing/invalid access token, Basic-only failure |
| Client/middleware integration | Both middleware settings, explicit token-only config, trusted-origin/timeout threading, old positional parameters, existing ACR and anonymous paths |
| Pooled loopback | Client/worker snapshot identity, no repeated lookup, successful per-scope single-flight, expiry re-POST, failed refresh generation, strict built-in/custom fork checks |
| Safety/telemetry integration | Off-origin challenge and scope rejection before POST, HTTP downgrade/unsafe realm, redirect rejection before body buffering, exact 1 MiB and over-limit responses, closure, timeout, session/.netrc auth suppression, debug/report/log/exception canary exclusion |
| Login/compatibility | Existing pair/anonymous/helper cases remain green; token-only implicit login errors before prompts/writes; explicit-pair login and exact logout remain supported |

First reproduce the unsupported config/helper case against the baseline.
Run a focused combined pytest selection for changed behavior, then the actual
chosen testing mode's broader workflow-equivalent gates. Do not call a macOS
run Linux certification; runtime/dependency gaps and required hosted checks
remain explicit. No unrelated resource benchmark is authorized by this design.

The design-only branch needs link/anchor and whitespace checks, not runtime
tests. There is no configured documentation generator or Markdown linter in
the inspected repository. Hosted operations cannot start until testing-mode
and trigger policy are selected; no skip marker or draft pull request is
assumed to suppress mandatory checks or reviewers.

### O. Next actions

Review the API choice, legacy token error, standard/extended helper handling,
no-downgrade policy and #282-#285 breakdown. Record explicit owner approval
before implementation. The design pull request uses normal hosted checks and
automated review; leave it unmerged until the owner authorizes the reviewed
design gate.

No partner/legal launch campaign is required for this protocol fix.
Implementation, regression, documentation and rollback plans are above;
release communication belongs to the normal separately authorized release.

### P. References

- [Captured issue #148](https://github.com/toddysm/regshape/issues/148)
- [Discovery context #146](https://github.com/toddysm/regshape/pull/146)
- [Hub identity/alias design](docker-hub-identity.md)
- [Current library authentication reference](../../docs/library/auth.md)
- [Current CLI authentication reference](../cli/auth.md)
- [Credential setup and troubleshooting](../../docs/guides/credential-setup.md)
- [Docker helper protocol](https://docs.docker.com/reference/cli/docker/login/#credential-helper-protocol)
- [Distribution OAuth2 authentication](https://distribution.github.io/distribution/spec/auth/oauth/)
