# Manifest operations

<!-- doc-type: reference -->

## Overview

`regshape.libs.manifests` provides registry manifest operations independently of
the CLI. The defaults below target the 0.2 development interface. Authenticate
separately with [the authentication API](auth.md) or `regshape auth login`
before accessing a private registry.

## Protocol defaults

```python
from regshape.libs.manifests import (
    DEFAULT_MANIFEST_ACCEPT,
    get_manifest,
    head_manifest,
    push_manifest,
)
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="registry.example.com"))
body, media_type, digest = get_manifest(client, "team/image", "v1")
digest, media_type, size = head_manifest(client, "team/image", "v1")
```

Replace the synthetic registry/repository/tag before executing these network
calls. The caller owns the client.

### `get_manifest` and `head_manifest`

Both operations accept `accept: str | None = None`. Omission or `None` selects
`DEFAULT_MANIFEST_ACCEPT`: the comma-joined, sorted `ALL_MANIFEST_MEDIA_TYPES`
set of supported OCI and Docker manifest/index types.

`get_manifest` returns `(body_text, content_type, digest)`; `head_manifest`
returns `(digest, media_type, size)` without downloading the body.

When the reference is a digest, both honor it by default. `get_manifest` verifies
the received content, and `head_manifest` rejects any other digest the registry
reports. Either raises `ManifestError` on a mismatch. The digest that `get_manifest`
returns is still the registry's unchecked header, which can be empty or any other
digest; `head_manifest` returns the digest you requested. A malformed digest raises
`ReferenceValidationError` before the request. Pass `strict=False` to skip these
checks for conformance testing. Tag references are not verified.

### `push_manifest`

```python
from pathlib import Path

# Publish an existing manifest file under a new tag. This writes remotely.
payload = Path("manifest.json").read_bytes()
published_digest = push_manifest(
    client, "team/image", "copy", payload,
)
```

Place a valid manifest in `manifest.json` before running this example.
`content_type: str | None = None` uses the JSON object's `mediaType` field.
A missing field, invalid/undecodable JSON or a non-object JSON body falls back
to `application/vnd.oci.image.manifest.v1+json`. Inference does not rewrite
the supplied bytes or validate/normalize a present field value.

The return value is the registry's `Docker-Content-Digest` header (possibly
empty). For byte-verified publication, pass `expected_digest`; see the
[strict publication contract](../../specs/operations/manifests.md#push_manifest).

### Explicit overrides

```python
head_manifest(client, "team/image", "v1", accept="application/x.test")
push_manifest(client, "team/image", "probe", b"invalid JSON", content_type="")
```

Explicit header strings, including empty strings, are sent verbatim and never
replaced by defaults. This supports deliberate non-conformant requests;
registry errors raise `ManifestError`, authentication errors retain
`AuthError`, and transport exceptions propagate. Strict publication still
applies its input/acknowledgement checks when `expected_digest` is supplied.

See the [complete operations reference](../../specs/operations/manifests.md)
and [transfer observations](transfer-progress.md).

## Resolve a tag and list referrers

`resolve_digest(client, repo, reference, *, accept=None) -> str` is the companion
for the digest-only `list_referrers` and `list_referrers_all` APIs. Their existing
`digest=` signatures remain unchanged. This SDK-only path accepts a full tagged
artifact reference through the shared parser:

```python
from regshape.libs.manifests import resolve_digest
from regshape.libs.referrers import list_referrers_all
from regshape.libs.refs import parse_artifact_ref
from regshape.libs.transport import RegistryClient, TransportConfig

target = parse_artifact_ref("registry.example.com/team/image:v1")
client = RegistryClient(TransportConfig(registry=target.registry))
digest = resolve_digest(client, target.repository, target.reference)
referrers = list_referrers_all(
    client, target.repository, digest, artifact_type="application/vnd.example.sbom.v1",
)
print(referrers.to_dict())
```

Authenticate separately and replace the synthetic reference before running.
Use `list_referrers` instead for one page; omit `artifact_type` for all types.
The caller owns the client.

The resolver accepts the parsed final token, not the full artifact reference.
Digest-shaped tokens pass through unchanged without a lookup or validation;
use `regshape.libs.refs.validate_digest` separately for strict supported-digest
syntax. Tags cause one HEAD request using `DEFAULT_MANIFEST_ACCEPT`, unless an
explicit `accept` override (including `""`) is supplied.

A missing, empty or whitespace-only `Docker-Content-Digest` raises
`ManifestError` with the existing CLI resolution wording. A nonblank header is
returned verbatim; this is not digest verification. HEAD authentication,
registry and transport errors propagate unchanged. Referrer errors retain
their existing `ReferrerError` mapping.
