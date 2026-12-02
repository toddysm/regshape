# Docker Hub hostname normalization and credential aliases

<!-- doc-type: reference -->

- Status: Owner-approved design baseline; published for agent review.
  Implementation and merge are not authorized.
- Tracking: [#147](https://github.com/toddysm/regshape/issues/147).
- Design work item: [#248](https://github.com/toddysm/regshape/issues/248).
- Planning format: Full product requirements and engineering design.
- Prepared: 2026-12-02 (UTC).
- Evidence baseline: authentication and transport files in the current checkout
  match [main at cee043d9](https://github.com/toddysm/regshape/commit/cee043d951f3e7df48e7c76947f47b5867b9ae0c).
- Owner approved this design and breakdown on 2026-12-02 (UTC), then authorized
  publication for agent review with hosted continuous integration (CI).
- This specification uses the repository's existing `specs/` layout rather than
  introducing a separate requirements directory.

## Part I - Product requirements

### 1. Executive overview

Make Docker Hub references work without requiring users to know its internal
registry hostname or copy Docker credentials between configuration entries.
The Python library owns both behaviors; the command-line interface (CLI)
exposes them without its own hostname mapping.

### 2. Problem and evidence

[#147](https://github.com/toddysm/regshape/issues/147) reports two failures:
`docker.io` registry requests redirect to website content instead of the registry
application programming interface (API), and Docker credentials stored under
`https://index.docker.io/v1/` are not found by hostname-only lookup.
The report covers both legacy and pooled downloads and identifies review of
[#146](https://github.com/toddysm/regshape/pull/146) as its discovery context.

Source inspection confirms separate URL construction in the ordinary client
and pooled authentication provider, and exact-key-only credential lookup.
No live Docker Hub probe or access to the user's credential store was performed.

> NOTE: Customer counts, production incidence, and achieved rate-limit improvement
> are not available. This is a reported interoperability bug, not a measured
> adoption initiative; no customer or performance evidence is invented.

### 3. Customer scenarios

The developer described by #147 supplies `docker.io/library/ubuntu:latest`
to an existing registry operation. Today the request targets the website and
can fail while parsing its response. With this change, the library dispatches
directly to the registry API while preserving the repository and tag.

The same developer has already logged in using Docker. Their native helper or
configuration contains Docker Hub credentials under the historical index URL.
RegShape discovers those existing credentials and uses them in its normal
Bearer challenge exchange. The developer does not need a second login.

If no credentials exist, public access remains anonymous. If the configured
helper is broken, the developer receives an actionable authentication error
instead of a failure being disguised as an anonymous lookup.

### 4. Outcomes, scope, and non-goals

| Requirement | Proposed acceptance criterion |
| --- | --- |
| R1 - Correct routing | Bare `docker.io`, `index.docker.io`, and `registry-1.docker.io` target `registry-1.docker.io` in ordinary and pooled registry operations. |
| R2 - Docker credential compatibility | Each accepted Hub hostname can resolve username/password or personal access token credentials under the three host keys and `https://index.docker.io/v1/`, in `auths`, `credHelpers`, and `credsStore`. |
| R3 - Predictable precedence | Complete explicit credentials bypass storage; per-registry helper overrides global store; helper lookup precedes `auths`; the requested key wins within a source. |
| R4 - Boundaries preserved | No suffix matching, DNS-based equivalence, redirected-origin aliasing, or unrelated-registry credential lookup. Explicit-port authorities are not treated as Hub aliases. |
| R5 - Failures remain visible | Genuine helper misses permit fallback; execution/protocol failures do not become silent anonymous Hub access. |
| R6 - Compatibility and documentation | Existing signatures, reference parsing, output shapes, credential writes/removals, and non-Hub resolution behavior remain unchanged, except directly coupled sanitized helper-protocol error handling. Document the alias rules and limits. |

R1-R5 are required correctness behavior; R6 is a required delivery guardrail.

Non-goals: implicit `docker.io` defaults, implicit `library/` insertion, registry
mirrors, Docker website/Hub REST API operations, Docker login/device-code flows,
credential migration, alias-wide credential deletion, and identity-token refresh.
Identity-token refresh remains separately tracked in
[#148](https://github.com/toddysm/regshape/issues/148).

### 5. Existing internal solution

Reuse `RegistryClient`, `DownloadTransport`, Docker configuration loading,
credential helper invocation, and existing authentication exchanges. Do not
introduce another client, transport backend, or credential store.

### 6. External compatibility

Docker's helper protocol supplies a server-address string to `get`.
Docker's configured per-registry helper overrides the default credential store.
This proposal follows those behaviors, while retaining RegShape's documented
fallback to `auths` after a genuine helper miss.

### 7. Desired experience

Python applications and CLI operations both benefit automatically. Registry
selection stays explicit. The supplied registry spelling remains available for
diagnostics; actual network requests use the API hostname. No new CLI flags,
success messages, or JSON fields are required.

Login verifies against the mapped API endpoint, but credential storage and
logout retain their existing exact-key behavior. Logging in with `docker.io`
stores under `docker.io`; logging out with that same spelling removes that entry.
This proposal does not promise that `auth logout -r docker.io` removes credentials
written by Docker under its historical URL.

Graphical interfaces, infrastructure-as-code templates, and deployment resources
are not applicable: this is a local library/CLI compatibility correction.

### 7A. Sample output

Proposed Python success view, with explicit synthetic credentials to avoid
reading the machine's store:

```python
>>> from regshape.libs.transport import RegistryClient, TransportConfig
>>> client = RegistryClient(TransportConfig("docker.io", username="demo", password="demo"))
>>> print(client.config.registry)
docker.io
>>> print(client.base_url)
https://registry-1.docker.io
```

Existing CLI login success output remains:

```text
Login succeeded.
```

Proposed CLI error view when a configured Hub helper cannot be executed:

```text
Error [docker.io]: Docker Hub credential helper 'desktop' failed; repair it or provide explicit credentials.
```

That error exits with code 1. It does not include helper stdout, passwords, or
tokens. To maintain this CLI contract, credential resolution in `auth login`
must be covered by its existing authentication-error renderer; currently that
lookup occurs before the command's exception handler.

### 8. Success measures

At implementation completion, automated fixtures must demonstrate:

- All three accepted host spellings route correctly on both download backends,
  including ordinary middleware-enabled and middleware-disabled calls.
- All supported credential source/key combinations resolve without copying
  credentials; conflict fixtures enforce the specified precedence.
- Zero credential-store lookups in download forks.
- Zero credential negotiations initiated by an off-origin 401.
- Non-Hub routing and resolution regression cases remain passing.

The issue report is the baseline; these are proposed deterministic delivery
gates, not results already achieved. Do not promise a particular Docker Hub
quota, download speed, or successful authorization of every repository.

### 9. Pricing

No RegShape pricing or billing change. Docker Hub continues to control its
account tiers, permissions, and request limits.

### 10. Performance and scale

Host matching is a constant-size local operation. Credential candidates are
bounded to at most five keys: the original spelling and four fixed aliases,
deduplicated. Load configuration once per non-explicit resolution and query
one selected helper at most once per candidate. Worker count must not multiply
credential-store lookups.

No additional registry probes are introduced by normalization. Existing HTTP
timeouts, pool limits, and retry budgets remain unchanged.

> NOTE: No new latency service-level objective is proposed for external Docker
> helpers or Docker Hub. Existing helper calls have no subprocess timeout; this
> proposal does not claim to solve helper hangs or establish a new timeout policy.

### 11. Troubleshooting

Existing HTTP telemetry shows `registry-1.docker.io` as the dispatch hostname.
Credential diagnostics identify the source and selected key, never the secret.
A helper failure asks the caller to repair its configuration or supply explicit
credentials. A genuine miss remains distinguishable from an execution failure.
Registry authentication rejection and throttling retain existing error/retry
handling; credential discovery does not establish repository permissions.

### 12. Security and privacy

Only a fixed allowlist establishes Docker Hub credential equivalence. HTTPS
remains the default; explicit insecure mode retains its existing behavior.
Authentication-origin validation checks the actual API origin, not a set of
alias-equivalent response origins. Token realm, service, and repository scope
remain server-issued and subject to the existing backend checks.

No new credentials, telemetry backend, account identifiers, retention policy,
or cryptographic mechanism is introduced. Existing Docker configuration and
native helpers remain the persistence boundary. Helper output is untrusted and
must not be included in new diagnostics. No region-residency guarantee is made
for Docker Hub or existing external token services.

### 13. Risks and decisions awaiting approval

The main risks are mismatched pooled origins, conflicting credentials, and
helper faults misclassified as misses. The engineering rules and tests below
mitigate them.

The owner-approved scope is read-only alias resolution, not a unified
login/logout credential identity. This baseline specifies read-only
aliases. Alias-wide writes/removals would require an approved lifecycle design,
including conflicts and partial deletion, rather than a hidden side effect.

### 14. Rollout

First approve the design and breakdown; then authorize implementation. Land
small dependency-ordered changes with regression coverage, then final user
documentation. Inventory remains Planned until delivery begins and becomes
Implemented only through the reviewed close-out after required work completes.
No package publication or release date is authorized by this proposal.

> NOTE: Target release and calendar dates remain owner decisions.

## Part II - Engineering design

### A. Abstract

The design separates the hostname used to contact Docker Hub from the keys used
to locate its credentials. A small shared library module defines an exact,
fixed mapping from Docker Hub's bare registry hostnames to its API hostname and
an ordered set of credential aliases. The existing ordinary client and pooled
authentication provider use that mapping when constructing their trusted base
URL, without rewriting caller-owned configuration or broadening response-origin
trust. Credential resolution preserves complete explicit credentials, selects
one configured helper, probes a bounded set of aliases, and then considers
configuration entries after genuine misses. A narrow helper-protocol change
distinguishes the upstream standardized credentials-not-found response from
execution or malformed-response failures. Credential persistence, removal,
reference parsing, token scope, and unrelated registries remain outside alias
normalization. Tests use synthetic configuration and network-free Requests
adapters, not the user's Docker credentials or live registry availability.

### B. Prerequisites

The requirements source is [#147](https://github.com/toddysm/regshape/issues/147).
The owner approved this requirements baseline and breakdown before publication.
No existing state comment or native sub-issue was present at initial inspection.
Existing CLI/library separation makes a library-owned correction appropriate.

### C. Current implementation gap

- [Ordinary transport](../../src/regshape/libs/transport/client.py)
  resolves credentials from `config.registry` and interpolates it into `base_url`.
- [Pooled transport](../../src/regshape/libs/transport/download.py)
  independently interpolates `config.registry` into its authentication origin.
- [Credential resolution](../../src/regshape/libs/auth/credentials.py)
  looks up one exact key and currently logs helper `AuthError` before fallback.
- [Helper invocation](../../src/regshape/libs/auth/dockercredstore.py)
  parses `get` stdout as JSON without distinguishing nonzero process status
  or the standardized missing-credentials response.

These gaps directly explain the reported routing and discovery problems.

### D. Proposed design

#### D1. Shared identity rules

Introduce one dependency-light internal module, proposed as
`src/regshape/libs/_registry.py`, used by transport and credential resolution.
It owns pure host normalization and ordered credential-key construction.
It imports neither Click nor the transport/auth packages, preventing an import
cycle. It adds no configuration flags or new public SDK entry point.

| Supplied registry authority | Network authority | Hub credential aliases? |
| --- | --- | --- |
| `docker.io` | `registry-1.docker.io` | Yes |
| `index.docker.io` | `registry-1.docker.io` | Yes |
| `registry-1.docker.io` | `registry-1.docker.io` | Yes |
| Case variants of those bare hostnames | `registry-1.docker.io` | Yes; original credential key is checked first |
| `docker.io:443`, `docker.io:5000` | Unchanged | No |
| `docker.io.example`, `auth.docker.io`, other registries | Unchanged | No |
| `https://index.docker.io/v1/` | Not a transport registry input | Historical credential key only |

Do not strip whitespace, trailing dots, paths, user information, or ports into
an accepted Hub hostname. Existing transport URL-scheme rejection remains.
The historical credential URL is never fetched as a registry endpoint.

#### D2. Ordinary and pooled transport

`RegistryClient.base_url` normalizes only the network authority.
Keep `TransportConfig.registry` as supplied so exact-key credential precedence,
diagnostics, and caller configuration inspection remain compatible.

`_DownloadAuth` constructs its base URL using the same pure host mapping.
The operation's configuration snapshot and worker forks retain the supplied
registry, while all built-in request dispatch and trusted-origin checks agree
on the mapped API URL. Do not add mutable client attributes that would
invalidate the existing safe-fork capability checks.

Credential aliases are not authentication-origin aliases. A response issued by
`docker.io` after a redirect must not become trusted merely because a request
was configured with that spelling. Existing successful content-delivery-network
redirect behavior is unchanged; token-negotiation policies are unchanged.
Do not rewrite arbitrary absolute response URLs or custom middleware targets.

#### D3. Ordered credential aliases

For an accepted Hub registry, construct this deduplicated sequence:

1. The exact supplied registry string.
2. `https://index.docker.io/v1/`.
3. `registry-1.docker.io`.
4. `docker.io`.
5. `index.docker.io`.

Examples:

```text
docker.io:
  docker.io
  https://index.docker.io/v1/
  registry-1.docker.io
  index.docker.io

registry-1.docker.io:
  registry-1.docker.io
  https://index.docker.io/v1/
  docker.io
  index.docker.io
```

For any other registry, the only candidate remains its exact supplied string.
Do not infer aliases for arbitrary Docker-looking URLs.

#### D4. Credential source precedence

For Hub resolution:

1. Return a complete explicit username/password pair immediately, without
   configuration or helper access. Preserve partial-explicit behavior.
2. Load the selected Docker configuration once using its existing path rules.
3. Select the first nonempty `credHelpers` entry in candidate order.
   If no override exists, select global `credsStore`.
4. Query that one selected helper using each candidate, in order, stopping
   at the first valid username/secret pair.
5. After genuine misses, decode `auths` entries in candidate order using
   the existing decoder and its existing diagnostic policy.
6. Return `(None, None)` only after no supported credentials were found.

The matching helper entry selects the executable; the candidate key supplies
the exact server-address string to `get`. No helper enumeration is needed.
When multiple aliased helper entries conflict, the first selects the helper.
An alias override must not be shadowed by global `credsStore`, and an explicitly
selected per-registry helper must not silently switch to the global helper.
An exact `auths` entry does not outrank a helper: source precedence comes first.

Preserve the existing non-Hub resolver path and its logged fallback policy.
Keep `_get_cred_helper` used by credential writes/removals exact-key-only.
Do not accidentally enable aliased mutation by changing that shared helper.

#### D5. Distinguish helper misses from faults

In `dockercredstore.get`, inspect process return status before decoding JSON.
On nonzero status, recognize only Docker's exact standardized response after
whitespace trimming: `credentials not found in native keychain`.
Represent that miss with a proposed `CredentialNotFoundError(AuthError)`.
Hub resolution catches only that specific miss for continued alias lookup.

Other nonzero statuses, a missing executable, invalid JSON, a non-object JSON
result, and invalid username/secret types raise sanitized `AuthError`.
A successful empty object can remain a logged empty result for compatibility.
Do not classify a successful JSON response as a miss merely because its secret
contains the standardized error string. Do not expose raw stdout or stderr.

This narrow `get` protocol correction is directly coupled to alias probing;
it is not a rewrite of helper `store`, `erase`, or `list`. It can change which
`AuthError` is observed by direct helper callers, but preserves that base type.
Cover Hub resolution errors with existing CLI error rendering where needed;
the CLI still implements no identity or credential-selection logic.

#### D6. Lifecycle and versioning

Resolution remains read-only. No persistent key migration, duplicate credential
write, schema change, global cache, or alias-wide deletion occurs.
Ordinary public signatures and tuple return shapes stay unchanged.
Network endpoints remain Open Container Initiative (OCI) Distribution `/v2/`.
No API-version field, cache-key migration, or new package dependency is needed.

### PM-1. Traceability

| Requirements and scenarios | Design | Verification |
| --- | --- | --- |
| R1; developer supplies Hub reference | D1-D2 | Actual prepared request hostname and challenge origin across backends |
| R2-R3; developer reuses Docker login | D3-D4 | Source/key matrix, explicit bypass, conflicting helper/store/auths fixtures |
| R4; lookalikes, explicit ports, redirected 401 | D1-D2 | Negative routing/credential tests and existing origin-boundary regressions |
| R5; helper missing versus broken | D5 | Synthetic process statuses, protocol payloads, sanitized exception/CLI output |
| R6; existing SDK/CLI callers | D2, D4-D6 | Config preservation, no worker lookup, unchanged write/remove and non-Hub tests; final docs |

The helper-miss distinction is supporting work for R5. Alias-wide writes,
deletions, and identity-token exchange are explicitly excluded, not silently
introduced by the implementation.

### PM-2. API and compatibility contract

Changed behavior is described by D1-D6. Existing `TransportConfig`,
`RegistryClient`, `resolve_credentials`, `login`, `store_credentials`, and
`erase_credentials` signatures remain unchanged. The proposed missing-credential
exception subclasses `AuthError`; callers catching that base remain compatible.
No new commands or output fields. Lookup is idempotent and non-mutating.

### PM-3. Telemetry, usage, and cost

Use existing opt-in HTTP and method telemetry plus sanitized credential-source
diagnostics. Deterministic tests measure dispatches and helper invocations.
No unsolicited telemetry, per-account usage backend, or churn measurement is
added to a local client bug fix.

> NOTE: Longitudinal adoption instrumentation is not available and is not
> proposed. This is an explicit measurement gap, not an assertion that the
> general product-analytics rubric is satisfied.

Incremental costs are local fixed-size host/key matching and at most five
helper invocations per Hub resolution. No new service or registry request is
introduced. External helper latency remains unmeasured and potentially unbounded.

### PM-4. Authentication, authorization, and networking

Stored passwords/tokens continue through the existing challenge exchange.
No new identity or permissions are granted. Pull scopes remain tied to the
requested repository. Public API routing changes to `registry-1.docker.io`;
the registry can delegate token issuance to its existing token service.
Proxy, certificate-authority, and TLS-verification behavior remain unchanged.
No firewall, private-endpoint, or infrastructure resource is provisioned.

### PM-5. Error and boundary cases

| Condition | Defined behavior |
| --- | --- |
| No config or no credentials | Existing logged anonymous result; public access may still succeed |
| Standardized helper miss | Try next candidate; after misses, consider `auths` |
| Broken helper or invalid helper protocol | Sanitized `AuthError`; do not impersonate an anonymous miss for Hub |
| Malformed `auths` entry | Existing decoder diagnostics and fallthrough behavior; do not expand this into config validation cleanup |
| Conflicting entries | Source precedence, then requested-key/alias order |
| Explicit port or lookalike | Exact authority and credential key only |
| Registry/authentication rejection | Existing domain error or status behavior; no alias-based identity retry |
| Throttling or network timeout | Existing backend retry/timeout policy; no new retries |
| Concurrent download workers | Shared resolved snapshot; no repeated helper access |
| Identity-token configuration | Refresh semantics remain #148; do not claim support from a successful key lookup |

### E. Risk identification and assessment

| Risk category | Assessment and mitigation |
| --- | --- |
| Compatibility | API endpoint changes intentionally for bare Hub aliases; preserve config and persistence keys and test explicit-port exclusions. |
| Authentication/security | Mapped request origin must equal trusted challenge origin; retain fail-closed response-origin checks. |
| Privacy | Sanitize new helper diagnostics; no raw subprocess output or secret-bearing test evidence. |
| Dependencies | No new package; test the existing helper protocol and dependency-minimum transport path. |
| Infrastructure/deployment | No infrastructure changes or credential backfill; use existing package delivery. |
| Multi-tenancy/contention | No process-global token state; resolved credentials remain operation-owned and workers do not probe stores. |
| Regression | Ordinary transport, pooled auth, source precedence, low-level `get`, and directly coupled CLI error rendering each receive focused coverage. |

### F. Intentional compatibility changes

Bare Hub aliases now dispatch to the API instead of the website. Hub helper
faults surface instead of disappearing into anonymous fallback. Direct
`dockercredstore.get` callers receive sanitized `AuthError` on a nonzero result
even if its stdout happens to look like credential JSON.
These changes must be documented; there is no signature or persistence change.

### G. Security risk management

Keep alias sets fixed, deduplicated, and exact. No network-discovered aliases.
Use existing argument-list subprocess invocation, not a shell command.
Check status and payload types before accepting helper output.
Do not log secrets, decoded credentials, or helper output. Existing credential
rotation and OS-store protection are unchanged. No cryptographic changes.

### H. Privacy and data sovereignty

No new persistent user data or remote analytics. Credentials stay in the existing
configured store; normal Docker Hub authentication still transmits credentials
to its token service under existing authentication policies. Existing opt-in
local logs remain user-controlled; no new residency guarantee is introduced.

### I. Observability risk management

Fixture evidence links success measures to actual dispatch URL, credential
source, and helper-call count. Existing HTTP telemetry identifies the API host;
sanitized errors separate protocol faults from missing credentials.
There is no new continuously operated backend or alerting service.

### J. Dependencies

Reuse Python standard-library facilities, Requests, Docker configuration loading,
and existing helper invocation. The proposed pure identity module introduces
no auth-to-transport dependency cycle. Do not install new packages for this fix.

### K. Deployment and buildout

Deliver through the normal reviewed repository/package path. No credential
backfill, manual store mutation, infrastructure rollout, or package publication.
Host normalization must land for ordinary and pooled transport together so
there is no intermediate mismatched authentication origin.

### L. Multi-tenancy

No new hosted multi-tenant component. Existing operation-scoped credential/token
isolation and worker concurrency controls remain; no process-wide alias cache.

### M. Regression assessment

Ordinary transport must retain config inspection, timeout/insecure behavior,
middleware options, probe handling, and response ownership. Pooled transport
must retain fork eligibility, scoped authentication, isolation, and one-time
credential resolution. Resolver tests must preserve explicit/partial-explicit
behavior, non-Hub source precedence, and existing write/erase keys.
Helper tests must distinguish exit status, genuine misses, and invalid output.
CLI tests must preserve login success text and render new lookup failures.

### N. Rollback

Reverting the implementation restores the old routing/lookup behavior.
No schema or credential rewrite requires rollback migration. Users can continue
using `registry-1.docker.io` and exact-key credentials as the existing workaround.
The proposed new exception remains an `AuthError` subclass.

### PM-6. Proposed breakdown and estimates

The owner approved these deliverables and dependency order. Estimates are
planning guidance, not delivery commitments. Native work-item links are recorded
below; implementation remains gated.

Native work items:
[design #248](https://github.com/toddysm/regshape/issues/248) ->
[transport #249](https://github.com/toddysm/regshape/issues/249) ->
[credentials #250](https://github.com/toddysm/regshape/issues/250).
[Final user documentation #251](https://github.com/toddysm/regshape/issues/251)
depends on both implementation items. Each item's captured acceptance criteria
are immutable; current ownership, approval and validation live in state comments.

| Item | Deliverable and acceptance criteria | Dependency | Rough engineering effort |
| --- | --- | --- | --- |
| Design (`type:prd`) | Approved requirements, host/key tables, error contract, scope and native breakdown; design pull request (PR) stays open until approval | Owner authorization to publish | 0.5-1 day, including review |
| Transport (`type:task`) | Shared identity rules; ordinary and pooled dispatch agree; original config preserved; negative authority and origin tests; source documentation for changed/internal declarations | Approved design | 0.5-1 day implementation; 0.5 day tests |
| Credentials (`type:task`) | Fixed candidate/source order; one selected helper; typed misses and sanitized faults; exact write/remove keys unchanged; CLI error boundary and source documentation | Transport shared identity rules | 1-1.5 days implementation; 0.5-1 day tests |
| User documentation (`type:docs`) | SDK and CLI auth docs cover aliases, precedence, error recovery, and exact-key logout limitations; design/index links and inventory evidence current | Both implementation items | 0.5 day writing and link/signature checks |

Allow approximately 0.5 day additional review/rollout/rollback preparation.
Estimates are preliminary; helper compatibility and review are the main unknowns.
There is no required external team or dependency on #148.

### PM-7. Validation and continuous integration

Use existing pytest tests and fixtures, extending:

- [Transport tests](../../src/regshape/tests/test_transport_client.py):
  actual dispatched API URLs with middleware enabled and disabled, config
  preservation, case variants, explicit ports, and unrelated registries.
- [Credential and CLI tests](../../src/regshape/tests/test_auth_cli.py):
  all source/key combinations, precedence conflicts, explicit bypass,
  genuine misses, failures, and unchanged store/erase keys.
- [Authentication-origin tests](../../src/regshape/tests/test_auth_challenge_origin.py):
  real prepared requests through the existing in-memory adapter for legacy and
  pooled downloads; API-issued challenge accepts stored credentials; off-origin
  401 fails; valid external token realm remains supported.
- [Pooled transport tests](../../src/regshape/tests/test_download_transport.py):
  mapped auth origin, worker snapshot reuse, and no worker credential lookup.
- [Authentication operation tests](../../src/regshape/tests/test_auth_operations.py):
  login verification precedes storage and failure prevents persistence.

Add focused `dockercredstore.get` process tests in the appropriate existing auth
test module, with synthetic exit codes and protocol bytes. No real helper,
user Docker configuration, netrc, socket, proxy, or Docker Hub account is needed
for alias-routing tests. Do not replace host normalization with a localhost
proxy: assert the actual `registry-1.docker.io` prepared request hostname.

Proposed smallest combined implementation check:

```sh
python -m pytest -q \
  src/regshape/tests/test_transport_client.py \
  src/regshape/tests/test_auth_cli.py \
  src/regshape/tests/test_auth_operations.py \
  src/regshape/tests/test_auth_challenge_origin.py \
  src/regshape/tests/test_download_transport.py
```

Existing [Tests workflow](../../.github/workflows/tests.yml)
runs pytest on Python 3.10-3.12 for pull requests and main pushes. Its legacy
urllib3 job already includes the transport/origin/download test modules.
Extend an existing selector only if a new test placement requires it.
Any required hosted checks remain binding.

Testing mode: **hosted**, explicitly authorized by the owner for this design PR
and automated review. Existing workflows, including macOS Homebrew validation,
run normally. No workflow suppression or workflow changes are authorized.

Documentation-only proposal drafting does not require runtime tests. No runtime
validation or live-registry results are claimed by this document.

### O. Approval and next actions

The owner approved the read-only alias scope, precedence, explicit-port
exclusions, visible-helper-failure policy, and breakdown. Alias-wide login/logout
identity is excluded. Agent feedback that materially changes this baseline
requires renewed owner approval.

The owner authorized the following publication scope:

1. Create an owned worktree and unique branch
   `prd/docker-hub-identity-8772e73b`, with the confirmed repository document path.
2. Preserve #147's captured body, retain its `bug` label, add the workflow's
   agreed tracking/group labels, and initialize its state comment/checkpoint.
3. Create the four native child items above, with complete acceptance criteria,
   dependency links, and the required final documentation item.
4. Update only #147's existing Planned inventory row and specification navigation.
5. Commit and push the documentation branch, then open one ready-for-review
   design PR; keep it open for owner approval. Use issues-only tracking unless
   Project access is confirmed.

Tracking is issues-only: the current token lacks Project read access. The native
hierarchy and prerequisite links are authoritative; no Project board was changed.
The approved baseline and breakdown are locked for review. Publication does not
authorize merging this PR; the design work item remains open until review and
explicit owner merge authorization are satisfied.

That authorization does not authorize implementation, merge, release, branch
deletion, broader credential migration, or edits to other feature obligations.

### P. References

- [Captured requirements #147](https://github.com/toddysm/regshape/issues/147).
- [Related identity-token work #148](https://github.com/toddysm/regshape/issues/148).
- [SDK auth reference](../../docs/library/auth.md).
- [CLI auth reference](../../specs/cli/auth.md).
- [Existing capability inventory](../../docs/project-state.md).
- [Docker login and credential-helper protocol](https://docs.docker.com/reference/cli/docker/login/).
- [Docker upstream helper client error classification](https://github.com/docker/docker-credential-helpers/blob/master/client/client.go).
- [Docker standardized credentials-not-found definition](https://github.com/docker/docker-credential-helpers/blob/master/credentials/error.go).
