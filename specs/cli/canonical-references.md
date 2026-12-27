# Canonical references and typed reference objects: requirements and engineering design

- Status: approved decisions, implemented for 0.2 through the items in
  [section H](#h-work-items-and-order). The removals are scheduled, not implemented.
  See the [migration guide](../../docs/guides/canonical-references.md).
- Feature: [#88](https://github.com/toddysm/regshape/issues/88). Target: 0.2,
  with removals in 0.3 and 0.4. This document does not publish a release.
- Decision records: [baseline, revision 1](https://github.com/toddysm/regshape/issues/88#issuecomment-8047330153),
  [tag and digest proposal](https://github.com/toddysm/regshape/issues/88#issuecomment-8072590997),
  [design lock](https://github.com/toddysm/regshape/issues/88#issuecomment-8072880444).
  On 2026-12-27 the owner confirmed P1's 0.3 removal and T4.
- Source baseline: [a1bce6c](https://github.com/toddysm/regshape/commit/a1bce6c390535bce24e7a931ec6074a7496a705d).
- Updated: 2026-12-27, after the product and engineering design reviews.

## Owner decisions

| # | Decision |
| --- | --- |
| L1 | `--artifact/-a` names every remote artifact, manifest or blob. There are no positional arguments. |
| L2 | Blob commands accept `--artifact registry/repository@sha256:digest` in 0.2. Blob `--repo` and `--digest` warn in 0.2 and are removed in 0.4. |
| L3 | A missing tag defaults to `latest`, including for `tag delete`, and the command-line interface (CLI) warns in color. |
| L4 | The library gains typed reference objects. `parse_artifact_ref` and `parse_repository_ref`, never released, return them instead of tuples. |
| L5 | `parse_image_ref`, the only released parser, keeps its tuple result, raises `DeprecationWarning` in 0.2 and is removed in 0.3. |
| L6 | `format_ref` and the library operation signatures (separate repository and reference or digest) stay. |
| P1 | `layout push` and `docker push` accept `--artifact/-a`. `--dest/-d` warns in 0.2 and is removed in 0.3. |
| P3 | Combining blob `--artifact` with `--repo` or `--digest` is a usage error, even when the values match. |
| P4 | Warnings go to stderr, in yellow on a terminal and plain otherwise. Stdout never changes. |
| P5 | `layout push` without a tag keeps using the tag recorded in the layout, or the digest if there is none. |
| P6 | Blob commands and `manifest delete` require a digest. A missing digest is an error, never a default. |
| P7 | `blob mount --from-repo`, `--registry/-r`, `docker --image/-i` and local paths are unchanged. |
| T1 | A read command given a tag and a digest requests the digest only. The tag is never looked up or compared. |
| T2 | No missing-tag warning when a digest is given. |
| T3 | In a combined reference both parts must be well formed. A bad part is an error (exit 2) before any request, with no fallback to the tag. |
| T4 | `artifact pull` does not record the tag of a combined reference in the layout. With P5, pushing that layout without a tag then publishes by digest only. |
| T5 | The typed object keeps both parts. Its request reference is the digest and its string form shows both. |
| T6 | When a digest is given, `manifest get` verifies the content, and `manifest info` and `manifest descriptor` compare the digest the registry reports. If it reports none, they succeed without having compared anything. |
| D1 | **Pushes and deletes reject a combined reference.** A digest alone still works for `manifest delete`, and a tag alone still works for `tag delete`. Each rejects the other's form, so a digest never decides which tags a `tag delete` removes. |

P2, which rejected combined references everywhere, was withdrawn.

## Part I: Product requirements

### 1. Executive overview

One reference, copied from a registry, a deployment file or another tool, should
work in every RegShape command that targets remote content. Today blobs need two
options, push commands use a third name, a missing tag is silently replaced with
`latest`, and the common pinned form `repository:tag@digest` is broken.

### 2. Problem and evidence

Behavior was measured at the source baseline with the network blocked or against a
local fake registry:

| Finding | Evidence |
| --- | --- |
| A combined reference is misparsed | The tag stays in the repository name (`team/app:v1`). `artifact pull`, `artifact inspect`, `manifest platforms` and `config get` exit 2; `manifest get`, `info`, `descriptor`, `put`, `delete`, `referrer list` and `tag list` send a malformed request path. |
| A defaulted tag is invisible | `team/app` and `team/app:latest` parse to the same tuple, so no caller can warn. |
| A digest is not always enforced | With wrong content for a digest-only reference, `manifest get`, `info` and `descriptor` exit 0. `artifact pull`, `artifact inspect`, `manifest platforms` and `config get` reject it. `layer get` reads its manifest through the same verified download as `config get`. |
| Inconsistent options | Five blob commands use `--repo` and `--digest`; two push commands use `--dest`. |

No customer survey or usage telemetry exists. The evidence is the owner's request
and the measurements above.

### 3. Customer scenarios

1. An operator pastes `registry.example.com/team/app:v1@sha256:...` from a
   Kubernetes manifest into `artifact pull` and receives exactly the pinned content.
2. A script author copies a blob reference from one command to another without
   splitting it into two options.
3. Someone runs `tag delete -a registry.example.com/team/app` and sees that
   `latest` was chosen.
4. A Python user parses a reference once and reads its tag and digest by name.
5. A maintainer's release script uses `blob get --repo ... --digest ...` and
   `layout push --dest ...`. After upgrading to 0.2 it still works, with the same
   stdout and exit codes, and stderr names the new option and the release that
   removes the old one. The maintainer follows the migration guide's before and
   after examples, and the script then runs without warnings and survives 0.3 and 0.4.
6. A Python caller of `parse_image_ref` upgrades to 0.2. The call still returns its
   tuple and emits a `DeprecationWarning` that names `parse_artifact_ref`. They find
   other uses by running their tests with `-W error::DeprecationWarning`, then replace
   the unpacking with the `registry`, `repository` and `reference` attributes, as the
   migration guide shows.
7. Someone pulls a pinned reference and pushes the layout to another registry. The
   content is identical, but without a tag on the push it is published by digest only
   (T4). The guide tells them to name the tag again.

### 4. Outcomes and scope

In scope: option names, reference parsing, missing-tag and deprecation warnings,
combined references, digest enforcement for manifest reads, documentation and the
scheduled removals.

Out of scope: checking whether a tag still points to a digest, conditional
deletes, resolving a blob from a tag, new authentication behavior, URL-scheme
input such as `oci://`, and result-schema changes.

### 5. Other tools

The [distribution reference grammar](https://github.com/distribution/reference/blob/main/reference.go)
is `name [ ":" tag ] [ "@" digest ]`. Kubernetes documents that
["only the digest will be used for pulling"](https://kubernetes.io/docs/concepts/containers/images/)
when both are present. go-containerregistry resolves the combined form to the
digest, and oras-go accepts it in its grammar.

The [OCI Distribution Specification 1.1.1](https://github.com/opencontainers/distribution-spec/blob/v1.1.1/spec.md#content-management)
defines deletion by tag and deletion by digest. Both are optional for registries.
It defines no deletion that takes both, which is why D1 rejects that form.

### 6. Command matrix

All 37 commands are listed. "Combined" means a reference with a tag and a digest. A
form outside a command's target is an error: a tag for `manifest delete` or a blob
command and a digest for `tag delete` or `layout push` exit 2, and a digest for
`docker push` exits 1, as today.

| Commands | Target | Option in 0.2 | No tag or digest | Combined |
| --- | --- | --- | --- | --- |
| `artifact pull`, `artifact inspect`, `manifest get`, `info`, `descriptor`, `platforms`, `config get`, `layer get`, `referrer list` | Tag or digest | `--artifact/-a` | `latest` + warning | Digest is used |
| `manifest put` | Tag or digest | `--artifact/-a` | `latest` + warning | Error, exit 2 |
| `manifest delete` | Digest | `--artifact/-a` | Error, exit 2 | Error, exit 2 |
| `tag delete` | Tag | `--artifact/-a` | `latest` + warning | Error, exit 2 |
| `tag list` | Repository | `--artifact/-a` | Not applicable | Whole suffix ignored, as a lone tag or digest is today |
| `blob head`, `get`, `delete`, `upload`, `mount` | Digest | `--artifact/-a`; `--repo` + `--digest` deprecated | Error, exit 2 | Error, exit 2 |
| `docker push` | Destination tag | `--artifact/-a`; `--dest/-d` deprecated | `latest` + warning | Error, exit 1, as today |
| `layout push` | Destination repository or tag | `--artifact/-a`; `--dest/-d` deprecated | Tag from the layout, or the digest if it has none; no warning | Error, exit 2, as today |
| `auth login`, `auth logout`, `catalog list`, `ping` | Registry | `--registry/-r` | Not applicable | Not applicable |
| `docker list`, `docker export` and the 11 other `layout` commands | Local | Unchanged | Not applicable | Not applicable |

`--image-ref/-i` remains a deprecated alias on the commands that have it, with no
runtime warning and no removal date.

### 7. Desired experience

```bash
# Before
regshape blob get --repo registry.example.com/team/app --digest sha256:<digest> -o layer
regshape layout push --path ./app --dest registry.example.com/team/app:v1

# After
regshape blob get --artifact registry.example.com/team/app@sha256:<digest> -o layer
regshape layout push --path ./app --artifact registry.example.com/team/app:v1
regshape artifact pull -a registry.example.com/team/app:v1@sha256:<digest> -o ./app
```

Warnings, on stderr, once per command:

```text
Warning: no tag given; using 'latest'.
Warning: --repo and --digest are deprecated in 0.2 and will be removed in 0.4; use --artifact registry/repository@digest.
Warning: --dest is deprecated in 0.2 and will be removed in 0.3; use --artifact.
```

Errors that show the reference, because it is well formed:

```text
# D1: a combined reference on manifest put, manifest delete or tag delete, exit 2
Error [registry.example.com/team/app:v1@sha256:<digest>]: manifest delete does not accept a tag and a digest together
# P6: manifest delete without a digest, with or without a tag, exit 2
Error [registry.example.com/team/app]: manifest delete requires a digest reference (@sha256:...); use 'tag delete' to delete a tag
# A digest on tag delete, exit 2
Error [registry.example.com/team/app@sha256:<digest>]: tag delete requires a tag reference; use 'manifest delete' for digest references
```

Errors that name the option instead, because the input was rejected while parsing.
The prefix is the command's own: `manifest`, `tag` and `referrer` commands print
`Error [--artifact]:`, and `artifact`, `config`, `layer` and `blob` commands print
`Error: Invalid value for --artifact:`.

```text
# T3: a malformed tag beside a digest, exit 2
Error [--artifact]: Tag must be a valid OCI tag of at most 128 characters
# T3: a malformed digest beside a tag, or a digest without a value, exit 2
Error [--artifact]: Digest must be lowercase sha256:64-hex or sha512:128-hex
# P6: a blob reference with a tag or without a digest, exit 2
Error: Invalid value for --artifact: Blob reference must be registry/repository@digest, without a tag or trailing slash
# P3: old and new blob options together, exit 2
Error: --artifact cannot be combined with --repo or --digest.
```

`docker push` keeps its own error and exit code for any digest, exit 1:

```text
Error [docker push]: Push destination must be registry/repository[:tag], not a digest or URL
```

Digest mismatches say what to do next ([#390](https://github.com/toddysm/regshape/issues/390)), exit 1:

```text
# T6: manifest get
Error [registry.example.com/team/app@sha256:<digest>]: Manifest digest verification failed : the registry returned other content; do not use it
# T6: manifest info and manifest descriptor
Error [registry.example.com/team/app@sha256:<digest>]: Registry reported a different manifest digest : use 'manifest get' to verify the content
```

A command that uses a digest prints its normal result. A successful command's
stdout is byte-identical whether or not a warning was printed.

### 8. Success measures

- Every form in the matrix has an automated test for its request, exit code and
  streams.
- No RegShape code uses `parse_image_ref` in 0.2, which makes the 0.3 removal small.
- RegShape collects no usage telemetry, so adoption is judged from issues.

### 9. Performance

Parsing stays local and constant-time in practice. Digest enforcement hashes a
manifest already held in memory. No command makes an additional request.

### 10. Security

- Unsafe input (URLs, user information, whitespace, control characters) is rejected
  before parsing, and is never shown. The one check that runs earlier recognizes a
  digest without a value, such as `repo@sha256`, so it is reported as a malformed
  digest. It applies only to a single `@` after an otherwise safe reference.
- Neither unsafe input nor a malformed pin is ever shown, because it may hold credentials.
- Credentials are resolved for the parsed registry only. Fixing the repository name
  does not change the registry, so credential scope is unchanged.
- Rejections in this design happen before credential lookup and any request.
- T6 closes a gap where a registry or proxy could return other content for a
  pinned `manifest get` without an error. `manifest info` and `manifest descriptor`
  receive no content: they catch a different reported digest, but when the registry
  reports none, they show the requested digest without having checked it. Only
  `manifest get` proves the content.
- Warnings contain fixed text and never include a reference.

### 11. Risks

Likelihood and impact are judgments, not measurements.

| Risk | Likelihood / impact | Mitigation |
| --- | --- | --- |
| A script treats any stderr output as failure | Medium / medium | Exit codes and stdout are unchanged. Naming a tag or using the new options removes the warning. |
| `tag delete` without a tag deletes `latest` | Low / high | Existing behavior, kept by L3 and now visible. |
| A registry converts manifests by `Accept` header, so content no longer matches the digest | Low / medium | Failing is correct for a pinned read. The library offers an explicit opt-out for conformance testing. |
| Users on `main` relied on tuples from the unreleased parsers | Low / low | The migration guide shows the change. No release contained them. |
| A pinned pull is pushed again and `v1` is missing at the destination (T4) | Medium / low | The content is intact and can be tagged. The migration guide says to name the tag on the push. |
| `manifest info` output is taken as proof when the registry reports no digest | Low / medium | The limit is stated in section 10 and in the reference. `manifest get` verifies content. |

### 12. Rollout

| Release | Change |
| --- | --- |
| 0.2 | New forms, warnings, typed objects, digest enforcement |
| 0.3 | Remove `parse_image_ref` ([#380](https://github.com/toddysm/regshape/issues/380)) and `--dest` ([#382](https://github.com/toddysm/regshape/issues/382)) |
| 0.4 | Remove blob `--repo` and `--digest` ([#373](https://github.com/toddysm/regshape/issues/373)) |

Each removal requires evidence that the published 0.2 release contained its warning.
The 0.2 release notes list the new forms, the changed behavior, every deprecation and
its removal release. Their text is part of the migration guide
([#379](https://github.com/toddysm/regshape/issues/379)). The 0.3 and 0.4 notes
announce each removal with its replacement (#380, #382, #373).
No pricing, customer data or service deployment is involved.

## Part II: Engineering design

### A. Typed objects

[refs.py](../../src/regshape/libs/refs.py) gains three frozen dataclasses:

```python
@dataclass(frozen=True)
class RepositoryReference:
    registry: str
    repository: str

@dataclass(frozen=True)
class ArtifactReference:
    registry: str
    repository: str
    tag: str | None
    digest: str | None
    tag_defaulted: bool = field(default=False, compare=False)

    @property
    def reference(self) -> str: ...   # digest when present, otherwise tag

@dataclass(frozen=True)
class BlobReference:
    registry: str
    repository: str
    digest: str
```

- `str()` returns the canonical form. A combined reference shows both parts.
- `tag_defaulted` is excluded from equality: `team/app` and `team/app:latest` name
  the same target.
- `tag` is `None` for a digest-only reference, so `latest` is never implied by one.
- The objects are not iterable. Tuple unpacking fails instead of silently
  returning a different shape.

### B. Parsers

| Function | Result | Rules |
| --- | --- | --- |
| `parse_artifact_ref(artifact_ref, *, strict=True)` | `ArtifactReference` | Missing tag becomes `latest` with `tag_defaulted=True`. |
| `parse_repository_ref(value, *, strict=True)` | `RepositoryReference` | Rejects any tag, digest or trailing slash, as today. |
| `parse_blob_ref(value, *, strict=True)` | `BlobReference` | New. Requires a digest and no tag. |
| `parse_push_destination(destination)` | `ArtifactReference` | Rejects digests, as today. Without a tag it returns `latest` with `tag_defaulted=True`, where it returned `None`. The caller decides what that means: see section D. |
| `parse_image_ref(image_ref, *, strict=True)` | `tuple` | Deprecated wrapper over `parse_artifact_ref`. The parameter name is unchanged, so keyword callers keep working. The third item is the request reference. |

One private splitter separates the digest at the last `@`, then the tag at a `:`
after the last `/`. Registry ports and nested repositories are therefore never
mistaken for tags.

**Accepted input and where it is checked.** Nothing is normalized: parsers return
the supplied spelling, including case.

| Input | Parsers | Checked later by |
| --- | --- | --- |
| Registry | The first path component must contain a dot or a colon, or equal `localhost` in any case. Other single-label hosts are rejected instead of guessing a default registry. | - |
| Port, IPv6 in brackets | Accepted as part of the registry | Push destinations, component downloads, artifact operations and the transport reject an invalid authority or port |
| Non-ASCII or punycode host | Passed through unchanged, except control and format characters, which are unsafe input | Transport |
| Repository | Must be present; nesting allowed | Operations that validate the OCI repository grammar, and the registry |
| Tag or digest alone | Passed through | The operation |
| Tag with digest, or blob digest | Validated by the parser | - |
| URL, user information, whitespace, control characters, `\`, `?`, `#`, `%`, leading `/` | Rejected as unsafe | - |

**Validation.** For a combined reference, `strict` parsing validates the tag against
the OCI tag grammar and the digest as lowercase sha256 or sha512. `parse_blob_ref`
validates its digest in the same way. Single-qualifier artifact references keep
their current parse-time leniency; operations continue to validate them.
`strict=False` skips the safety guard and this validation, for conformance testing.

**Errors.** All are `ValueError` subclasses or `ValueError` itself:

| Failure | Exception | CLI context |
| --- | --- | --- |
| Unsafe input, checked after a digest with no value | `UnsafeReferenceError`, as today | The option name; the input is never shown |
| Malformed tag or digest, including a digest with no value (`repo@sha256`), or a blob reference with a tag | `ReferenceValidationError` | The option name; the input is never shown |
| Well-formed reference that the operation does not accept | `ReferenceValidationError` | The reference |
| Missing registry or repository | `ValueError`, as today | The reference |

**Rejecting combined references.** `reject_tag_and_digest(reference, operation)`
raises `ReferenceValidationError` with the text
`<operation> does not accept a tag and a digest together` for `manifest put`,
`manifest delete` and `tag delete`. Push destinations already reject every digest.

**Error text.** `manifest delete` currently says that OCI does not support deleting
by tag. That is wrong. For a tag, or for neither a tag nor a digest, it now says
`manifest delete requires a digest reference (@sha256:...); use 'tag delete' to delete a tag`.

### C. Digest enforcement (T6)

`get_manifest` and `head_manifest` gain a keyword-only `strict: bool = True`,
matching the existing delete operations. It applies only when the reference is a
digest:

| Case | `get_manifest` | `head_manifest` |
| --- | --- | --- |
| Malformed or unsupported digest | `ReferenceValidationError` before any request | Same |
| Received content does not match | `ManifestError` | Not applicable |
| Registry reports a different digest, including one with another algorithm | The content decides | `ManifestError` |
| Registry reports no digest | The content decides | Returns the requested digest |

`get_manifest` hashes the received entity bytes before decoding them to text.
A HEAD response has no content, so `head_manifest` can only compare what the
registry reports. It fails when that differs from the requested digest, and
succeeds when the registry reports none; its result does not say which happened.
Use `manifest get` to verify content, or when a registry reports a different
algorithm. `strict=False` restores the previous behavior for deliberate
conformance testing and has no CLI flag.

**Callers of the new default.** The `manifest` commands call both functions and get
the enforcement they need. The only other caller in RegShape is `resolve_digest`,
which returns digests without a request and calls `head_manifest` for tags only, so
the new default cannot affect it. Component downloads, `artifact` commands and the
layout pull have their own verification and do not use these functions. Outside
RegShape, a caller that passes a digest can now see `ManifestError` or
`ReferenceValidationError` where it saw unverified content.

**Error text ([#390](https://github.com/toddysm/regshape/issues/390)).** Each
mismatch says what to do next: a `get_manifest` mismatch says not to use the
content, and a `head_manifest` mismatch points to `manifest get`. Section 7 has the text.

### D. CLI

- `emit_warning(message)` in [formatting.py](../../src/regshape/cli/formatting.py)
  writes one stderr line, in yellow only when stderr is a terminal and `NO_COLOR`
  is unset or empty.
- [options.py](../../src/regshape/cli/options.py) keeps ownership of targets.
  `artifact_option(..., default_tag=True)` shows the missing-tag warning when the
  library object reports a defaulted tag. `tag list` and `manifest delete` pass
  `default_tag=False`. An unparsable value is left for the command to report.
- `blob_target_options` declares `--artifact`, `--repo` and `--digest`, checks
  their combination, and passes the existing `repo` and `digest` parameters to the
  command. Command bodies, results and errors are unchanged.
- `push_destination_options(default_tag=...)` declares `--artifact` and `--dest` for
  both push commands and passes the existing `dest` parameter. When the destination
  has no tag, `docker push` (`default_tag=True`) pushes `latest` and shows the
  missing-tag warning; `layout push` (`default_tag=False`) uses the tag in the layout,
  then the digest, and shows none.
- Option checks and warnings run while options are parsed, before telemetry,
  credentials, Docker or registry access, and before progress starts.
- `ReferenceValidationError` from parsing exits with 2. Other parse failures keep
  their current exit codes. So does `docker push`, which already exits 1 for any
  destination it cannot parse, including a digest.
- `manifest get`, `info` and `descriptor` validate a digest while parsing the target,
  so a malformed digest exits with 2 before credentials are resolved. The library
  check remains for direct callers.

Existing values passed through `--repo` and `--digest` get no new validation, so
working scripts keep working.

### E. Compatibility

| Surface | Effect |
| --- | --- |
| Released Python API | `parse_image_ref` adds a warning; valid single-qualifier results are unchanged. A combined reference now returns the correct repository, or raises `ReferenceValidationError` if its tag or digest is malformed. A digest without a value raises that instead of `UnsafeReferenceError`. Both are `ValueError` subclasses, so existing handlers for `ValueError` still work. `get_manifest` and `head_manifest` can raise for mismatched or malformed digests. |
| Unreleased Python API | `parse_artifact_ref`, `parse_repository_ref` and `parse_push_destination` return objects. |
| CLI results | JSON schemas, stdout and exit codes are unchanged for existing valid uses. |
| `manifest info` and `descriptor` | With a digest and no reported digest, the digest field holds the requested digest instead of an empty string. |

Conflicting old and new inputs: blob options never mix. For `--artifact` with
`--dest`, matching values are accepted and different values are a usage error, as
with `--image-ref`.

Rollback is a revert of the affected pull request. No stored data changes format.

### F. Alternatives considered

| Alternative | Why not |
| --- | --- |
| Positional references | The owner chose one named option. |
| Keep tuples and add a "was the tag given" helper | Two parses per command, and no place for both tag and digest. |
| Keep the tuple parsers alongside the objects | Two permanent public ways to parse a reference. |
| Check that the tag still points to the digest on reads | Breaks a pin when the tag moves, and costs a request. |
| Let the digest win on delete | Removes every tag on the manifest when only one was named. |
| Delete a tag only if it still matches the digest | Useful, but not atomic. It can be added later because D1 rejects the form today. |

### G. Requirements traceability

| Mandatory item in #88 | Section |
| --- | --- |
| Complete matrix, syntax, alternatives | 6, 7, F |
| Named option versus positional | L1, F |
| Distinct target concepts | A, B |
| Valid target types per operation | 6 |
| Tag defaults, digest validation, ports, nesting, ambiguity | L3, T1 to T3, B |
| Blob tag rejection and destructive safeguards | P6, D1, 6 |
| Shared parser and formatter contracts | A, B, L6 |
| Transition for flags, imports and signatures | 12, E |
| URLs, credential scope, redaction | 10 |
| Output compatibility and placement | P4, D, E |
| Dependencies and order | H |

### H. Work items and order

| Order | Item | Delivers |
| --- | --- | --- |
| 1 | [#374](https://github.com/toddysm/regshape/issues/374) | This document |
| 2 | [#375](https://github.com/toddysm/regshape/issues/375) | A, B; L4 to L6, T1, T3 to T5, D1 |
| 3 | [#381](https://github.com/toddysm/regshape/issues/381) | C; T6 |
| 4 | [#376](https://github.com/toddysm/regshape/issues/376) | L3, P4, T2 |
| 5 | [#377](https://github.com/toddysm/regshape/issues/377) | L2, P3, P6 |
| 6 | [#378](https://github.com/toddysm/regshape/issues/378) | P1, P5 |
| 7 | [#379](https://github.com/toddysm/regshape/issues/379) | User documentation and migration guide |
| 8 | [#390](https://github.com/toddysm/regshape/issues/390) | T6 error guidance and the T4 test, both from the design reviews. It also updates the messages in the guide from #379 |
| 0.3 | [#380](https://github.com/toddysm/regshape/issues/380), [#382](https://github.com/toddysm/regshape/issues/382) | Remove `parse_image_ref` and `--dest` |
| 0.4 | [#373](https://github.com/toddysm/regshape/issues/373) | Remove blob `--repo` and `--digest` |

Relative sizes, not dates: #375 and #381 are medium, because they change shared
parsing and request code; #377 and #378 are medium, because each covers several
commands and two spellings; #376 and #390 are small; #379 is medium. The removals
are small: each deletes one option or function, its warning and its tests, and
updates the guide. That assumes L6 holds, no RegShape code uses the old forms (which
tests enforce for `parse_image_ref`), and 0.2 is published with the warnings. A
removal moves to a later release if its warning was not in a published one.

Scope corrections to the filed items are recorded as comments on
[#375](https://github.com/toddysm/regshape/issues/375#issuecomment-8072893035),
[#378](https://github.com/toddysm/regshape/issues/378#issuecomment-8072894613) and
[#379](https://github.com/toddysm/regshape/issues/379#issuecomment-8072896072).

### I. Test plan

Tests run in the existing pytest suites and [Tests workflow](../../.github/workflows/tests.yml),
including its minimum-Click and platform jobs.

| Area | Cases |
| --- | --- |
| Parsing | Round trips; ports; nested repositories; IPv6; defaulted, explicit, digest-only and combined forms; malformed parts; unsafe input; `strict=False` |
| Deprecation | Tuple parity; one warning attributed to the caller; no use inside RegShape |
| Reads | Combined references request the digest path only, for all nine commands |
| Pinned layouts (T4, #390) | A combined pull records no tag, a pull by tag does, and pushing the pinned layout without a tag publishes by digest |
| Writes and deletes | Combined references are rejected before any request: exit 1 for `docker push`, 2 for the others |
| Digest enforcement | Matching, mismatched, missing, malformed and other-algorithm digests; the next step in each mismatch message; `--raw` and `--output` write nothing on failure |
| Warnings | Exactly once; terminal, redirected and `NO_COLOR`; stdout byte parity including `--json` |
| Blob and push options | Request and output parity between old and new forms; every invalid combination |

No test contacts a live registry. Live-registry checks need separate authorization.
