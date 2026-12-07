# Docker Hub hostname normalization and credential aliases

<!-- doc-type: reference -->

- Status: Implemented on development main; the owner-approved design baseline
  and required delivery are recorded in the
  [capability inventory](../../docs/project-state.md#capability-inventory).
  This is not release publication or live-registry certification.
- Tracking: [#147](https://github.com/toddysm/regshape/issues/147).
- Design work item: [#248](https://github.com/toddysm/regshape/issues/248).
- Planning format: Full product requirements and engineering design.
- Prepared: 2026-12-02 (UTC).
- Evidence baseline: authentication and transport files in the current checkout
  match [main at cee043d9](https://github.com/toddysm/regshape/commit/cee043d951f3e7df48e7c76947f47b5867b9ae0c).
- Owner approved this design and breakdown on 2026-12-02 (UTC), then authorized
  publication for agent review with hosted continuous integration (CI).
- Owner subsequently authorized review fixes, per-thread replies/resolution and
  merge after green current-head CI, and approved the linked
  [login-safeguard supplement #253](https://github.com/toddysm/regshape/issues/253)
  on 2026-12-02 (UTC). The subsequently authorized implementation and documentation
  are delivered on main; further material behavior changes require renewed approval.
- This specification uses the repository's existing `specs/` layout rather than
  introducing a separate requirements directory.

## Part I - Product requirements

### 1. Executive overview

For developers using the Python software development kit (SDK) or CLI to read
Docker Hub artifacts, make explicit Hub references work without requiring the
internal registry hostname or a second login after Docker credential setup.
The immediate driver is the routing and credential-discovery defect reported in
[#147](https://github.com/toddysm/regshape/issues/147), not measured adoption growth
or a release-date commitment.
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

There is no independent affected-user count in the available evidence.
Source inspection supports the mechanism, not its frequency in production.
The maintainer can request a sanitized reproduction and installed build identity
when another user reports it; that is evidence gathering, not an existing dataset.

### 3. Customer scenarios

The developer described by #147 supplies `docker.io/library/ubuntu:latest`
to an existing registry operation. Today the request targets the website and
can fail while parsing its response. With this change, the library dispatches
directly to the registry API while preserving the repository and tag. The
developer receives the requested manifest through the existing command/API
instead of a website-JSON parsing error and can continue their artifact workflow.

The same developer has already logged in using Docker. Their native helper or
configuration contains Docker Hub credentials under the historical index URL.
RegShape discovers those existing credentials and uses them in its normal
Bearer challenge exchange. The developer does not need a second login for the read operation.

When configuration has no supported credentials and any selected helper reports
standardized misses, public access remains anonymous. A broken or missing helper,
or a nonstandard nonzero miss response, intentionally stops the read with a
sanitized authentication error rather than silently selecting anonymous access.
The developer repairs the helper or points `DOCKER_CONFIG` to a separate directory
containing a valid `config.json` whose contents are `{}` for a deliberately
anonymous non-auth command. An empty directory is insufficient: when that file
is absent, existing config discovery falls back to `~/.docker/config.json`.
This avoids deleting or rewriting their existing credentials. A complete explicit
SDK username/password pair bypasses lookup. `(None, None)` instead requests
stored lookup and is not an anonymous override.

The developer also downloads a blob or artifact through pooled workers. They
still supply the explicit Hub repository, receive verified content through the
existing output/progress workflow, and reuse the operation's resolved credential
snapshot rather than encountering the website failure or repeated helper calls.
The same routing contract applies when they choose the legacy backend.

A developer supplying `docker.io:5000/team/image:tag` or
`docker.io.example/team/image:tag` is deliberately addressing another authority.
RegShape preserves that authority and its exact credential key, rather than
silently redirecting the operation or using Docker Hub credentials there.
Connection or authentication failure at that supplied authority keeps its
existing error behavior; these exclusions are in scope under R4.

### 4. Outcomes, scope, and non-goals

| Requirement | Proposed acceptance criterion |
| --- | --- |
| R1 - Correct routing | Bare `docker.io`, `index.docker.io`, and `registry-1.docker.io` target `registry-1.docker.io` in ordinary and pooled registry operations. |
| R2 - Docker credential compatibility | Each accepted Hub hostname can resolve username/password or personal access token credentials under the three host keys and `https://index.docker.io/v1/`, in `auths`, `credHelpers`, and `credsStore`. |
| R3 - Predictable precedence | Complete explicit credentials bypass credential lookup, not login storage; per-registry helper overrides global store; helper lookup precedes `auths`; the requested key wins within a source. |
| R4 - Boundaries preserved | No suffix matching, DNS-based equivalence, redirected-origin aliasing, or unrelated-registry credential lookup. Explicit-port authorities are not treated as Hub aliases. |
| R5 - Failures remain visible | Genuine helper misses permit fallback; execution/protocol failures do not become silent anonymous Hub access. |
| R6 - Compatibility and documentation | Existing calls, reference parsing, output shapes, exact storage/removal keys, and non-Hub resolution remain compatible. The R7-approved additive resolver keyword and high-level login guard supplement the original signature constraint. Document these exceptions and the alias rules. |
| R7 - Approved review supplement | Exact-only login lookup prevents alias-derived copying; high-level Hub login rejects mismatched reader/writer helpers before verification/storage; affected CLI constructor-time credential failures use existing formatted errors. Implement through linked #253, not rewritten #250 obligations. |

R1-R5 are required correctness behavior; R6 is a required delivery guardrail.
R7 is the owner-approved supplement to R6/D6, captured immutably in
[#253](https://github.com/toddysm/regshape/issues/253). Existing issue bodies retain
their original baseline; this document explicitly records the approved delta.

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

Login first resolves only the supplied exact credential key, prompting for missing
values rather than copying an alias. The library checks read/write helper
consistency, verifies against the mapped API endpoint, and intentionally stores
the user-supplied login credentials under that exact key. Logging in with
`docker.io` stores under `docker.io` when preflight and verification succeed;
logging out with that same spelling removes that entry.
This proposal does not promise that `auth logout -r docker.io` removes credentials
written by Docker under its historical URL.

After that exact-key logout, a subsequent read can still authenticate through
the historical URL or another remaining alias. The logout message refers only
to the requested key; it is not proof of an anonymous next operation or a logout
from Docker itself. For anonymous reads, point `DOCKER_CONFIG` to a separate
directory containing a valid `config.json` with `{}`, not an empty directory.
Inspect the selected source/key with SDK diagnostics as described in section 11;
normal CLI success output does not disclose the selected account.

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

End-to-end read view against a controlled successful registry fixture, with
synthetic existing Docker Hub credentials and a minimal OCI image-index response.
The reference is illustrative, not an assertion about the live Ubuntu response:

```text
$ regshape manifest get --artifact docker.io/library/ubuntu:latest --raw --no-progress
{"schemaVersion":2,"mediaType":"application/vnd.oci.image.index.v1+json","manifests":[]}
```

This illustrates the existing command output, not a live test result. The
credential-reuse step is automatic and read-only; no `auth login` is needed.
For a controlled SDK example, an application supplies a test Docker config
containing only the historical key and performs the actual manifest operation:

```python
import json

from regshape.libs.auth.credentials import resolve_credentials
from regshape.libs.manifests.operations import get_manifest
from regshape.libs.transport import RegistryClient, TransportConfig

username, password = resolve_credentials(
    "docker.io", docker_config_path="synthetic-docker-config.json",
)
client = RegistryClient(TransportConfig(
    "docker.io", username=username, password=password,
))
body, content_type, digest = get_manifest(client, "library/ubuntu", "latest")
print(json.loads(body)["schemaVersion"])
```

With synthetic `demo:demo` credentials returned by that fixture and a synthetic
successful registry response, the printed output is `2`. This is a design sample,
not a claim that the synthetic account can authenticate to live Docker Hub.

Proposed CLI error view when a configured Hub helper cannot be executed:

```text
Error [docker.io]: Docker Hub credential helper 'desktop' failed; repair it or select a working Docker configuration.
```

Proposed login preflight error with the synthetic conflicting helper
configuration from D7:

```text
Error [docker.io]: Login would write to helper 'desktop' but reads select 'osxkeychain'; select matching working Docker credential configuration.
```

This error also exits with code 1, before registry verification or storage.
There is no `Login succeeded.` output and no automatic configuration rewrite.

That error exits with code 1. It does not include helper stdout, passwords, or
tokens. To maintain this CLI contract, credential resolution in `auth login`
must be covered by its existing authentication-error renderer; currently that
lookup occurs before the command's exception handler.
Non-auth command failures can also occur during `RegistryClient` construction,
before their operation-level `try` blocks. Under R7, every affected command must
cover that construction/factory step with its existing `AuthError` renderer,
including manifest/progress cleanup and context-preserving error wrappers.
Do not catch arbitrary exceptions or add credential logic to the CLI.
Explicit credentials bypass lookup for a non-persisting SDK operation, but do
not repair login storage: login can still fail when its exact-key storage helper
is missing. Use a working `--docker-config` for login or repair the helper.
For non-auth commands, the existing `DOCKER_CONFIG` selects the configuration;
this design adds no per-command credential/config flags.

### 8. Success measures

At implementation completion, automated fixtures must demonstrate:

- All three accepted host spellings route correctly on both download backends,
  including ordinary middleware-enabled and middleware-disabled calls.
- All supported credential source/key combinations resolve without copying
  credentials; conflict fixtures enforce the specified precedence.
- Zero credential-store lookups in download forks.
- Zero credential negotiations initiated by an off-origin 401.
- Non-Hub routing and resolution regression cases remain passing.
- D7 alias-only login never copies credentials; helper-selection mismatches
  cause zero verification requests/writes; affected construction-time CLI faults
  retain formatted errors, exit code 1, no success output and cleanup.

The issue report is the baseline; these are proposed deterministic delivery
gates, not results already achieved. Do not promise a particular Docker Hub
quota, download speed, or successful authorization of every repository.

| Gate | Available baseline | Required target | Measurement point |
| --- | --- | --- | --- |
| Implementation review | Reported website redirect and historical-key miss in #147; no production rate measured | Every R1-R7 fixture, including required #253 safeguards, and relevant hosted regression check passes on the implementation head | Before its authorized merge |
| Documentation and close-out | No delivered Hub alias guidance | Required user docs complete; all required children complete; inventory becomes Implemented | Before #147 can close |
| Release verification | No installed release carrying this change yet | Confirm the released build contains the merged implementation and request a sanitized reproduction of the reported workflow on that build | When an owner-selected release is available |

The last gate can confirm a reported user's outcome; it does not measure all Hub
users or prove population-wide adoption. No fixed release date, adoption target,
or post-release success rate is supported by the evidence. Collecting that data
would require a separately approved measurement effort. The maintainer owns
recording release/reproduction evidence without credentials or account names.

### 9. Pricing

No RegShape pricing or billing change. Docker Hub continues to control its
account tiers, permissions, and request limits.

### 10. Performance and scale

Host matching is a constant-size local operation. Credential candidates are
bounded to at most five keys: the original spelling and four fixed aliases,
deduplicated. Load configuration once per non-explicit resolution and query
one selected helper at most once per candidate. Worker count must not multiply
credential-store lookups.

For successful credentials at candidate `k`, lookup adds up to `k - 1`
process launches compared with a one-key lookup. With all candidates missing,
the worst-case completed-call cost is the sum of at most five helper durations
plus configuration load/decoding. Lowercase accepted hostnames deduplicate to
four keys; a distinct case spelling can use five. There is no measured duration
or percentile claim. During implementation, synthetic counters must verify
early stopping, the candidate cap and zero additional worker lookups; any
real-helper timing collected separately must state platform, helper version and
configuration, rather than turning an invocation bound into a latency guarantee.

No additional registry probes are introduced by normalization. Existing HTTP
timeouts, pool limits, and retry budgets remain unchanged.

> NOTE: No new latency service-level objective is proposed for external Docker
> helpers or Docker Hub. Existing helper calls have no subprocess timeout; this
> proposal does not claim to solve helper hangs or establish a new timeout policy.
If a helper never returns, credential resolution and client construction remain
blocked before registry dispatch; HTTP timeout/retry settings cannot interrupt a
subprocess. The caller must cancel their CLI/process or isolate/correct the
helper configuration before retrying. Cancellation does not promise to terminate
the external helper; no helper-kill or subprocess deadline contract is introduced.

### 11. Troubleshooting

Existing HTTP telemetry shows `registry-1.docker.io` as the dispatch hostname.
Credential diagnostics identify the source and selected key, never the secret.
A helper failure asks the caller to repair its configuration or select a working
configuration. Explicit credentials are a lookup bypass only for non-persisting
SDK operations, not a storage bypass for login. A genuine miss remains
distinguishable from an execution failure.
Registry authentication rejection and throttling retain existing error/retry
handling; credential discovery does not establish repository permissions.

Source/key diagnostics are DEBUG messages on
`regshape.libs.auth.credentials`, accessible through the application's Python
logging configuration. They include source, candidate key and helper suffix,
not username, secret, account identifier or raw helper output. Root `--verbose`
currently records a context value; it does not configure this logger.
`--debug-calls`/`--log-file` expose HTTP telemetry, not credential DEBUG logs.
No new default CLI output, flag, account-status command or automatic identity
report is promised.

For SDK troubleshooting, configure only that logger and a caller-owned handler:

```python
import logging

logger = logging.getLogger("regshape.libs.auth.credentials")
logger.setLevel(logging.DEBUG)
logger.addHandler(logging.StreamHandler())
```

Treat emitted key selection as evidence of which configuration entry was used,
not proof of the account identity or repository permissions. If identities
conflict, inspect the selected local credential source securely without copying
usernames or secrets into bug reports.

Triage:

1. Record the installed build identity, command/reference and backend without
   credentials. A failure before any HTTP event points to resolution/construction.
2. A sanitized helper fault is not a miss; repair the helper or select the
   intended configuration. A nonstandard nonzero result is a protocol fault
   under D5; it does not retry anonymously.
3. For a completed lookup, SDK DEBUG source/key messages distinguish an exact
   or aliased entry from all standardized misses and the final anonymous result.
4. Existing HTTP telemetry must show `registry-1.docker.io` for a bare Hub alias.
   A website dispatch points to an older build or a normalization regression;
   explicit-port/lookalike dispatches remain deliberately unchanged.
5. With correct routing, an authentication rejection or 429 is registry policy,
   not evidence that credential lookup failed. Confirm the selected key locally,
   supported credential type and expected repository permissions before retrying.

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

These qualitative likelihood assessments are not production-frequency estimates.

| Risk | Impact | Likelihood | Owner and mitigation |
| --- | --- | --- | --- |
| Incorrect trusted origin or cross-origin credential negotiation | Highest: credential exposure or unsafe authentication | Plausible shared-transport regression; unmeasured | Transport implementer #249, with maintainer review; exact mapping, unchanged origin guards and negative prepared-request tests |
| Conflicting alias entries choose an unexpected credential source | Wrong identity or rejected repository access | Plausible where multiple keys exist; unmeasured | Credential implementer #250; deterministic precedence and safe source/key diagnostics |
| Nonstandard misses or broken helpers now fail previously anonymous reads | Public-read compatibility regression | Plausible across helper implementations; unmeasured | Credential implementer #250 and docs implementer #251; exact miss taxonomy, synthetic failures and explicit anonymous-recovery guidance |
| Sequential or hanging helper calls | Increased startup latency or blocked construction | Unknown; no timing data | Credential implementer #250; bounded invocation count and documented lack of deadline; new timeout policy requires separate scope |

The repository maintainer accepts residual risks at the design/build gates;
implementer roles name responsibility without assigning unclaimed work to a person.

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
Preview/general-availability cloud rollout rings do not apply: this is a local
library/CLI package fix, not a hosted service deployment. The applicable stages
are reviewed design, implementation validation, documentation/close-out and
owner-selected package release. A target release is desirable before release
planning, but is not a prerequisite to implementing the approved correction;
no date/version is inferred from repository milestones. Package publication
still requires separate authorization.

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
The timing is driven by the concrete #147 reproduction across both existing
backends and the owner's request to correct it now. Source inspection supports
fixing the central routing/lookup paths together; it does not establish incidence
or a shipping deadline. That is the priority rationale, not a claimed usage trend.

### D. Proposed design

Component relationship view for reviewers, scoped to the proposed correction
against the evidence baseline. Arrows mean caller-to-callee interaction, not
trust equivalence or deployment order:

```text
SDK / CLI operation
  | constructs
  v
RegistryClient -- resolves once --> resolve_credentials
  |                                   | loads configuration / invokes helper
  |                                   v
  |                            Docker config / dockercredstore.get
  |
  +-- borrows snapshot --> DownloadTransport --> _DownloadAuth / worker clients

RegistryClient.base_url ------- calls host mapping --------+
_DownloadAuth.base_url -------- calls host mapping --------+--> _registry rules
resolve_credentials ---------- calls candidate ordering ---+

Ordinary / worker clients -- dispatch --> mapped registry API
Actual 401 issuer -------- validated --> existing origin guard
Validated challenge ------ negotiates --> existing token service
```

`_registry` is the proposed pure module; the remaining components already exist.
The view shows the D1-D5 connections, not a new store or global token cache.
The approved D7 supplement covers login/storage consistency and constructor-error
rendering; it is planned work, not a claim that the runtime has been fixed.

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
Login's approved exact-only mode is specified in D7; it does not change this
default read-mode ordering or introduce a second selected helper.

#### D5. Distinguish helper misses from faults

In `dockercredstore.get`, inspect process return status before decoding JSON.
On nonzero status, recognize only Docker's exact standardized response after
whitespace trimming: `credentials not found in native keychain`.
Represent that miss with a proposed `CredentialNotFoundError(AuthError)`.
Hub resolution catches only that specific miss for continued alias lookup.
If a helper reports a missing credential with different output and nonzero
status, the result is an `AuthError`, not an anonymous fallback, even for a public
repository. This is an intentional fail-closed boundary; no substring matching,
localized-message guessing or blanket exception fallback is permitted.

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
Existing positional calls and tuple return shapes remain compatible; D7 permits
one additive keyword-only parameter on `resolve_credentials`. Other public
signatures remain unchanged. Explicit login still writes its requested exact
key after the approved preflight; lookup never triggers persistence.
Network endpoints remain Open Container Initiative (OCI) Distribution `/v2/`.
No API-version field, cache-key migration, or new package dependency is needed.

#### D7. Approved login safeguards and CLI constructor-error supplement

This material review correction is captured in
[#253](https://github.com/toddysm/regshape/issues/253), following #250. It is the
only approved exception to the original no-signature-change constraint.

Add a keyword-only `use_aliases: bool = True` to the library resolver:

```python
resolve_credentials(
    registry: str,
    username: str | None = None,
    password: str | None = None,
    docker_config_path: str | None = None,
    *,
    use_aliases: bool = True,
) -> tuple[str | None, str | None]
```

`True` preserves D3-D5. `False` uses only the supplied exact key for helper
selection, helper `get`, and `auths` lookup; Hub faults still follow D5 rather
than being hidden as anonymous results. Complete explicit pairs still return
before lookup. Non-Hub behavior and existing positional/default calls stay
compatible. Hostname normalization is independent of this flag.

The CLI passes `use_aliases=False` for its pre-login resolution. If only the
historical URL contains credentials, exact-only resolution cannot select them;
login prompts as before. Explicit user input is an intentional login/write,
not automatic copying from the credential resolver. The high-level library
`login` still accepts explicit credentials and owns verification and persistence.

Before verification/storage for bare Hub aliases, library `login` compares:

- The helper suffix selected by default alias-enabled read resolution (D4).
- The exact-key storage helper suffix from `_get_cred_helper` (or `None` for
  direct `auths` storage).

Different suffixes reject login with sanitized `AuthError` before any registry
HTTP or credential write. This includes a global `credsStore` writer shadowed
by an aliased `credHelpers` reader and an `auths` writer with an aliased helper
reader. Matching suffixes, including two `None` values, permit the existing
verify-then-store flow. The exact key is the first default read candidate, so
there is no helper-selection disagreement in a stable matching configuration.
The guard compares configured helpers; it does not query a second helper,
change source precedence, rewrite configuration, or silently copy credentials.

Example conflict: `credsStore: desktop` plus
`credHelpers["registry-1.docker.io"]: osxkeychain`, with login requested for
`docker.io`, is rejected before verification/storage. Recovery is to choose a
working configuration with matching read/write helper selection, for example
an explicit `credHelpers["docker.io"]` override to the intended working helper.
Users edit configuration deliberately; RegShape does not modify it on their
behalf. Complete explicit credentials bypass resolver lookup, not this login
storage-consistency guard.

This guard assumes configuration remains stable during login. General
cross-process Docker configuration locking is not introduced. Direct
`store_credentials`/`erase_credentials` remain exact-key primitives; the
high-level login guard does not promise to validate low-level caller writes.

Constructor-time `AuthError` must pass through each affected CLI command's
existing formatted boundary, including direct construction and wrappers/factories.
The initial direct-call audit covers blob, manifest, tag, catalog, referrer,
ping, artifact, components and layout command modules; also verify Docker
command/library delegation paths during implementation. Preserve context,
exit code 1, progress/telemetry cleanup and no success output. This is error
presentation only: the CLI owns no credential-selection rule.

### PM-1. Traceability

| Requirements and scenarios | Design | Verification |
| --- | --- | --- |
| R1; developer supplies Hub reference | D1-D2 | Actual prepared request hostname and challenge origin across backends |
| R2-R3; developer reuses Docker login | D3-D4 | Source/key matrix, explicit bypass, conflicting helper/store/auths fixtures |
| R4; lookalikes, explicit ports, redirected 401 | D1-D2 | Negative routing/credential tests and existing origin-boundary regressions |
| R5; helper missing versus broken | D5 | Synthetic process statuses, protocol payloads, sanitized exception/CLI output |
| R6; existing SDK/CLI callers | D2, D4-D6 | Config preservation, no worker lookup, unchanged write/remove and non-Hub tests; final docs |
| R7; login copying, inaccessible storage, constructor faults | D7 and linked #253 | Exact-only/alias-only login fixtures; matching/mismatched helper preflight before HTTP/write; affected CLI constructor-error output and cleanup |

The helper-miss distinction is supporting work for R5. Alias-wide writes,
deletions, and identity-token exchange are explicitly excluded, not silently
introduced by the implementation.

### PM-2. API and compatibility contract

Changed behavior is described by D1-D7. Existing `TransportConfig`,
`RegistryClient`, `login`, `store_credentials`, and `erase_credentials` signatures
remain unchanged. `resolve_credentials` adds only the D7 keyword-only parameter,
with its default preserving existing read callers. The proposed missing-credential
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
After release, the maintainer can link installed-build reproductions to #147
and collect opt-in, sanitized selected-key evidence from users who report the
issue. This can demonstrate that an individual workflow uses the alias, not how
many users adopted it or stopped using it. There is no per-user persisted
measurement backend; automated fixtures establish capability, not adoption.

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
| Nonstandard nonzero missing-credential output | Treat as a helper protocol fault, including for public reads; for anonymous access select a separate directory whose valid `config.json` contains `{}` |
| Helper never returns | Resolution/client construction waits before HTTP; caller cancellation/configuration repair is required; no helper deadline or automatic child-process cleanup guarantee |
| Malformed `auths` entry | Existing decoder diagnostics and fallthrough behavior; do not expand this into config validation cleanup |
| Conflicting entries | Source precedence, then requested-key/alias order |
| Explicit port or lookalike | Exact authority and credential key only |
| Registry/authentication rejection | Existing domain error or status behavior; no alias-based identity retry |
| Throttling or network timeout | Existing backend retry/timeout policy; no new retries |
| Concurrent download workers | Shared resolved snapshot; no repeated helper access |
| Identity-token configuration | Refresh semantics remain #148; do not claim support from a successful key lookup |
| Exact-key logout leaves another Hub alias | Logout reports the requested key only; a later read can still select the remaining alias; DEBUG source/key evidence or `DOCKER_CONFIG` selecting a separate directory containing a valid `config.json` with `{}` makes selection/recovery explicit |
| Login has only aliased stored credentials | Exact-only pre-login lookup cannot copy them; prompt for explicit login values; default non-auth reads still reuse the alias |
| Login writer and default reader choose different helpers | Library login rejects with sanitized `AuthError` before verification/storage; choose matching working configuration; no silent write or helper fallback |
| Hub resolution fails in client construction | Existing affected CLI error boundary handles `AuthError` from construction/factories as well as the operation; preserve code 1, context and cleanup |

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
These changes must be documented. D7 adds a backward-compatible resolver keyword
and intentional high-level login preflight; persistence keys/format are unchanged.
Failing public reads with a broken/missing configured helper is intentional,
including the existing working `registry-1.docker.io` input. To regain anonymous
non-auth reads without deleting credentials, use `DOCKER_CONFIG` pointing to a
separate directory containing a valid `config.json` whose contents are `{}`.
An absent file falls back to the normal Docker config; a zero-byte file is not
valid JSON. For login, choose a functioning
`--docker-config` instead: explicit credentials still need successful storage.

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
Section 11 gives the customer triage sequence and separates SDK credential DEBUG
logging from CLI HTTP telemetry. Section 8 ties fixture/build gates and later
installed-build reproduction evidence to rollout without claiming adoption data.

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
The linked D7 supplement adds exact-only login, alias-only/no-copy cases,
matching and conflicting read/write helpers (including complete explicit
inputs), and constructor-time failures in all affected registry commands.
Those tests must assert no forbidden HTTP/storage, formatted stderr, code 1,
no false success and preserved progress/telemetry cleanup.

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
depends on both original implementation items and the approved
[login-safeguard supplement #253](https://github.com/toddysm/regshape/issues/253).
#253 follows #250. Each item's captured acceptance criteria
are immutable; current ownership, approval and validation live in state comments.
The four original work items and their frozen bodies are retained; #253 captures
the approved scope delta separately and its native prerequisites govern delivery.

| Item | Deliverable and acceptance criteria | Dependency | Rough engineering effort |
| --- | --- | --- | --- |
| Design (`type:prd`) | Approved requirements, host/key tables, error contract, scope and native breakdown; design pull request (PR) stays open until approval | Owner authorization to publish | 0.5-1 day, including review |
| Transport (`type:task`) | Shared identity rules; ordinary and pooled dispatch agree; original config preserved; negative authority and origin tests; source documentation for changed/internal declarations | Approved design | 0.5-1 day implementation; 0.5 day tests |
| Credentials (`type:task`) | Fixed candidate/source order; one selected helper; typed misses and sanitized faults; exact write/remove keys unchanged; CLI error boundary and source documentation | Transport shared identity rules | 1-1.5 days implementation; 0.5-1 day tests |
| Login/constructor supplement (`type:task`, #253) | D7 additive exact-only resolver mode, no-copy login, read/write helper preflight and existing CLI construction-error boundaries | Credentials #250 | 0.5-1 day implementation; 0.5-1 day tests and command-path audit |
| User documentation (`type:docs`) | SDK and CLI auth docs cover aliases, precedence, D7 recovery, and exact-key logout limitations; design/index links and inventory evidence current | Original implementation items and #253 | 0.5 day writing and link/signature checks |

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
  D7 preflight mismatches must reject before either action, including complete
  explicit credentials; matching/no-helper cases preserve ordering.

For #253, extend existing auth tests with exact-only and default/positional
compatibility cases and alias-only login prompting without duplicate writes.
Extend the existing tests of each affected CLI path for constructor/factory
`AuthError`, formatted error context/code, no success output and cleanup.
Combine focused selectors with the same runner; do not treat operation-only
error tests as proof of construction-time coverage.

Add focused `dockercredstore.get` process tests in the existing
[auth protocol tests](../../src/regshape/tests/test_auth.py), with synthetic exit
codes and protocol bytes. No real helper,
user Docker configuration, netrc, socket, proxy, or Docker Hub account is needed
for alias-routing tests. Do not replace host normalization with a localhost
proxy: assert the actual `registry-1.docker.io` prepared request hostname.

Proposed smallest combined implementation check:

```sh
python -m pytest -q \
  src/regshape/tests/test_auth.py \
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
The owner approved the specific D7/R7 supplement, captured in #253, after the
three review discoveries. It changes neither the other issue bodies nor the
default alias-read helper ordering. Further scope changes remain gated.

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
The subsequent owner authorization permits fixing/replying/resolving reviews
and merging #252 after green current-head hosted CI and settled reviews; it does
not authorize Build. #253 and its additional #251 dependency are approved plan
content, not completed runtime work.

No authorization here permits implementation, release, broader credential
migration or rewriting other feature obligations. Merge remains conditional;
merged-state tracking/checkpoints precede any separately authorized cleanup.

### P. References

- [Captured requirements #147](https://github.com/toddysm/regshape/issues/147).
- [Related identity-token work #148](https://github.com/toddysm/regshape/issues/148).
- [SDK auth reference](../../docs/library/auth.md).
- [CLI auth reference](../../specs/cli/auth.md).
- [Existing capability inventory](../../docs/project-state.md).
- [Docker login and credential-helper protocol](https://docs.docker.com/reference/cli/docker/login/).
- [Docker upstream helper client error classification](https://github.com/docker/docker-credential-helpers/blob/master/client/client.go).
- [Docker standardized credentials-not-found definition](https://github.com/docker/docker-credential-helpers/blob/master/credentials/error.go).
