# Use canonical references and migrate to 0.2

<!-- doc-type: how-to -->

From release **0.2**, one option names every remote artifact, manifest and blob:
`--artifact`, or `-a`. This guide shows what to change in scripts and Python code,
what still works, and when the old forms are removed.

0.2 is not released yet. To check your installation, run `regshape blob get --help`
and look for `--artifact`.

## Removal schedule

| Deprecated | Use instead | Warns in | Removed in |
| --- | --- | --- | --- |
| `layout push --dest`, `docker push --dest` | `--artifact` | 0.2 | **0.3** |
| Python `parse_image_ref` | `parse_artifact_ref` | 0.2 | **0.3** |
| `blob` commands: `--repo` with `--digest` | `--artifact registry/repository@digest` | 0.2 | **0.4** |
| `--image-ref`, `-i` on manifest, tag, referrer and artifact pull commands | `--artifact` | Help text only | Not scheduled |

`docker --image/-i` names a local Docker image and is not deprecated.

## 1. Choose a reference form

| Form | Selects |
| --- | --- |
| `registry.example.com/team/app:v1` | Whatever `v1` points to now |
| `registry.example.com/team/app@sha256:...` | Exactly this content |
| `registry.example.com/team/app:v1@sha256:...` | Exactly this content; `v1` is a label for the reader |
| `registry.example.com/team/app` | `latest`, with a warning |

The registry is always required. Digests are lowercase sha256 or sha512.

### Pin a tag

Find the digest that the tag points to now:

```bash
MANIFEST_DIGEST=$(regshape manifest descriptor -a registry.example.com/team/app:v1 \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["digest"])')
```

Commands that read a manifest or artifact accept the tag with that digest and use
only the digest:

```bash
regshape artifact pull -a "registry.example.com/team/app:v1@$MANIFEST_DIGEST" -o ./app
```

- RegShape does not check whether `v1` still points to that digest, so the pin keeps
  working after the tag moves.
- A malformed tag or digest is an error; RegShape never falls back to the other part.
  A wrong but valid tag is not detected, because the tag is never looked up.
- `artifact pull` does not record the tag in the layout. Name the tag again when you
  push the layout; otherwise `layout push` publishes it by digest only.

Commands that change a registry, and all `blob` commands, reject the combined form:

| Command | Accepts |
| --- | --- |
| `manifest put` | A tag or a digest |
| `manifest delete` | A digest. Every tag that points to the manifest stops working |
| `tag delete` | A tag. What happens to the manifest depends on the registry |
| `docker push`, `layout push` | A tag |
| `blob` commands | A digest; blobs have no tags |

## 2. Update blob commands

Join the repository and the blob's digest with `@`. Blob digests are listed under
`config` and `layers` in the output of `manifest get`:

```bash
# Before
regshape blob get --repo registry.example.com/team/app --digest "$BLOB_DIGEST" -o layer.bin

# After
regshape blob get --artifact "registry.example.com/team/app@$BLOB_DIGEST" -o layer.bin
```

This applies to `blob head`, `get`, `delete`, `upload` and `mount`. `blob mount
--from-repo` is unchanged. You cannot combine `--artifact` with `--repo` or
`--digest`, even when they name the same blob.

## 3. Update push commands

```bash
# Before
regshape layout push --path ./app --dest registry.example.com/team/app:v1
regshape docker push --image app:dev --dest registry.example.com/team/app:v1

# After
regshape layout push --path ./app --artifact registry.example.com/team/app:v1
regshape docker push --image app:dev --artifact registry.example.com/team/app:v1
```

Without a tag, `docker push` uses `latest` and warns. `layout push` uses the tag
recorded in the layout, or the digest if there is none, and does not warn.

## 4. Handle the new warnings

Warnings are single lines on stderr. They are yellow on a terminal, and plain when
redirected or when `NO_COLOR` is set to a non-empty value:

```text
Warning: no tag given; using 'latest'.
Warning: --repo and --digest are deprecated in 0.2 and will be removed in 0.4; use --artifact registry/repository@digest.
Warning: --dest is deprecated in 0.2 and will be removed in 0.3; use --artifact.
```

What each command does without a tag or digest:

| Commands | Without a tag or digest |
| --- | --- |
| `artifact pull`, `artifact inspect` | Uses `latest`, with a warning |
| `manifest get`, `info`, `descriptor`, `platforms`, `put` | Uses `latest`, with a warning |
| `config get`, `layer get`, `referrer list` | Uses `latest`, with a warning |
| `tag delete`, `docker push` | Uses `latest`, with a warning |
| `layout push` | Uses the tag recorded in the layout, or the digest. No warning |
| `tag list` | Lists the repository. No warning |
| `manifest delete`, `blob` commands | Exits 2; a digest is required |

Stdout and exit codes do not change, so `--json` output stays valid. If a script
treats any stderr output as a failure, check the exit code instead, or name the tag
and use the new options.

> **Check `tag delete`:** without a tag it deletes `latest`. This is not new, but it
> now prints a warning.

## 5. Check digest reads

`manifest get`, `manifest info` and `manifest descriptor` now honor a digest in the
reference. Earlier versions accepted other content without an error.

| Message | Meaning | What to do |
| --- | --- | --- |
| `Manifest digest verification failed : the registry returned other content; do not use it` | The registry returned other content for the digest | Check for a proxy, or an `--accept` value that makes the registry convert the manifest |
| `Registry reported a different manifest digest : use 'manifest get' to verify the content` | `info` or `descriptor` could not confirm the digest | Run `manifest get`, which checks the content itself. If it succeeds, the content matches; the registry may only report the digest with another algorithm |

## 6. Update Python code

`parse_artifact_ref` returns an object with named fields. `parse_image_ref` still
returns a tuple and emits a `DeprecationWarning`:

```python
from regshape.libs.refs import parse_artifact_ref, parse_blob_ref

digest = "sha256:" + "a" * 64

# Before: registry, repository, reference = parse_image_ref(value)
target = parse_artifact_ref(f"registry.example.com/team/app:v1@{digest}")
assert (target.registry, target.repository) == ("registry.example.com", "team/app")
assert (target.tag, target.digest) == ("v1", digest)
assert target.reference == digest

assert parse_artifact_ref("registry.example.com/team/app").tag_defaulted
assert parse_blob_ref(f"registry.example.com/team/app@{digest}").digest == digest
```

- Pass `target.repository` and `target.reference` to operations such as
  `get_manifest`. Their signatures have not changed.
- A reference with a tag and a digest now raises `ReferenceValidationError`, a
  `ValueError`, if either part is malformed. This includes `parse_image_ref`.
- `parse_artifact_ref` and `parse_repository_ref` returned tuples in development
  builds. No release contained them.
- `get_manifest` and `head_manifest` raise `ManifestError` for content or a reported
  digest that does not match a digest reference. Pass `strict=False` only to test
  registries that misbehave on purpose.

To find remaining uses in your tests, run them with
`python -W error::DeprecationWarning`.

## Release note for 0.2

- **New:** `--artifact` on blob, `layout push` and `docker push` commands; pinned
  `repository:tag@digest` references for reads; typed reference objects in Python.
- **Changed:** a missing tag prints a warning; manifest reads by digest fail when the
  content or reported digest does not match.
- **Deprecated:** `--dest` and `parse_image_ref` (removed in 0.3); blob `--repo` and
  `--digest` (removed in 0.4).

## References

- [Design and complete command matrix](../../specs/cli/canonical-references.md)
- Command references: [blob](../../specs/cli/blob.md),
  [manifest](../../specs/cli/manifest.md), [tag](../../specs/cli/tag.md),
  [layout push](../../specs/cli/layout-push.md) and
  [Docker](../../specs/docker/docker-desktop-integration.md)
- [Artifact option aliases](artifact-options.md)
