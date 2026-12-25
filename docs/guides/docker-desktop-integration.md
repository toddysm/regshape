# Guide: Docker Desktop Integration

This guide shows how to use `regshape` to interact with your local Docker
Desktop images — listing them, exporting them as OCI Image Layouts, and pushing
them directly to remote OCI registries.

## Prerequisites

Only the `regshape docker` group requires access to a Docker daemon/API
(Application Programming Interface). Ordinary registry login, manifest/blob
operations and pushes from an existing OCI layout do not require Docker
Desktop or a Docker daemon. For standalone credential helpers, macOS Keychain,
Podman interoperability and recovery after Desktop removal, follow
[Docker-free credential setup](credential-setup.md).

- **Docker Desktop** must be running (the Docker daemon must be reachable).
- The `docker` Python SDK is installed (`pip install docker>=7.0.0`).

You can verify connectivity with:

```bash
regshape docker list
```

If Docker Desktop is not running you will see:

```
Error [docker list]: Cannot connect to Docker daemon. Is Docker Desktop running?
```

---

## Listing local images

List all images available in your local Docker store:

```bash
regshape docker list
```

```
REPOSITORY                     TAG             IMAGE ID       SIZE       CREATED
nginx                          latest          a8758716bb6a   187MB      2025-12-01T10:30:00Z
python                         3.12            b5d5cef26b2a   1.02GB     2025-11-15T08:00:00Z
```

The table shows the first 12 hexadecimal characters of SHA-256 image IDs.
Sizes use powers of 1024 with compact `B`, `KB`, `MB`, and `GB` labels:
KB and MB round to whole numbers, while GB shows two decimal places.
JSON output preserves complete image IDs and sizes as integer byte counts.

### Filtering by name

Use `--filter` to show only images whose name contains a substring:

```bash
regshape docker list --filter nginx
```

### JSON output

Add `--json` for machine-readable output:

```bash
regshape docker list --json
```

```json
[
  {
    "id": "sha256:a8758716bb6a...",
    "repo_tags": ["nginx:latest"],
    "repo_digests": ["nginx@sha256:..."],
    "size": 196083713,
    "created": "2025-12-01T10:30:00Z",
    "architecture": "amd64",
    "os": "linux"
  }
]
```

---

## Exporting an image as an OCI layout

Export a Docker image to a local directory as a valid
[OCI Image Layout](https://github.com/opencontainers/image-spec/blob/main/image-layout.md):

```bash
regshape docker export --image nginx:latest --output ./nginx-oci
```

```
Exported nginx:latest to OCI layout at ./nginx-oci
```

The resulting directory has the standard OCI Image Layout structure:

```
nginx-oci/
├── oci-layout
├── index.json
└── blobs/
    └── sha256/
        ├── <manifest-digest>
        ├── <config-digest>
        ├── <layer-digest>
        └── ...
```

### Key details

- **Layers are always gzip-compressed** in the output layout, ensuring
  consistent `application/vnd.oci.image.layer.v1.tar+gzip` media types.
- The Docker config JSON is converted to OCI Image Config format
  (Docker-proprietary fields are stripped; standard OCI fields are preserved).
- The output directory must not already exist as an OCI layout or contain
  other files. Use a fresh directory for each export.

### Multi-platform images

Docker Desktop can store multi-architecture images built with `docker buildx`.
By default, all platform variants are exported:

```bash
regshape docker export --image myapp:latest --output ./myapp-oci
```

The resulting `index.json` will contain one manifest descriptor per platform,
each with a `platform` object:

```json
{
  "schemaVersion": 2,
  "mediaType": "application/vnd.oci.image.index.v1+json",
  "manifests": [
    {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:aaa...",
      "size": 528,
      "platform": { "architecture": "amd64", "os": "linux" }
    },
    {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:bbb...",
      "size": 531,
      "platform": { "architecture": "arm64", "os": "linux" }
    }
  ]
}
```

### Exporting a single platform

Use `--platform` to export only one variant:

```bash
regshape docker export --image myapp:latest --output ./myapp-amd64 --platform linux/amd64
```

If the requested platform is not available, the command exits with an error
listing the available platforms.

---

## Pushing a Docker image to a remote registry

Push a local Docker image directly to an OCI-compliant registry without
manually exporting first:

```bash
regshape docker push --image nginx:latest --artifact registry.io/myrepo/nginx:v1
```

```
Pushed nginx:latest to registry.io/myrepo/nginx:v1: 1 manifest(s), 5 blob(s) uploaded, 0 blob(s) skipped
```

Under the hood, `regshape docker push` creates a temporary OCI layout, then
uses the existing `push_layout` infrastructure to upload blobs and manifests.
An interactive stderr terminal first shows indeterminate preparation during
export/conversion, then one live row per unique blob. Each row is overwritten
through byte progress, retry, verification/commit and final state. Docker image
size is not used as a fabricated transfer total. See
[live transfer progress](live-transfer-progress.md) for snapshots and byte semantics.

### Authentication

Registry credentials are resolved from the Docker credential store (the same
credentials used by `regshape auth login`). If the registry requires
authentication and no credentials are found, the push will fail with an auth
error.

Docker-compatible configuration and the credential-helper executable are
separate from the engine. Removing Desktop can leave stale `desktop` helper
settings even when registry connectivity works; see
[credential selection and recovery](credential-setup.md#troubleshooting).

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--image` | `-i` | Docker image reference (required) |
| `--artifact` | `-a` | Destination registry reference (required). Without a tag, `latest` is used with a warning |
| `--dest` | `-d` | Deprecated in 0.2 and removed in 0.3; use `--artifact` |
| `--platform` | | Export and push only one platform variant |
| `--force` | | Skip blob existence checks; upload everything |
| `--chunked` | | Use chunked (streaming) blob uploads |
| `--chunk-size` | | Chunk size in bytes (default: 65536) |
| `--json` | | Output as JSON |
| `--no-progress` | | Disable interactive progress without changing the push or validation |
| `--request-report` | | Opt into detailed registry request diagnostics on stderr (off by default); `-tv 0` overrides it |

Format/log options alone do not enable report collection. See
[report controls and migration](../cli/request-reports.md).

### Pushing to a local registry

For testing, you can push to a local registry:

```bash
# Start a local registry
docker run -d -p 5000:5000 --name registry registry:2

# Push with --insecure (HTTP instead of HTTPS)
regshape --insecure docker push --image nginx:latest --artifact localhost:5000/nginx:latest

# Verify
regshape --insecure tag list -a localhost:5000/nginx
```

### Multi-platform push

The current Docker push path passes a tag override to layout push, which
rejects exports containing multiple manifest entries. Select a platform for
such images; live progress does not add multi-platform index publication.

```bash
# Push only one platform
regshape docker push --image myapp:latest --artifact registry.io/myrepo/myapp:v1 --platform linux/amd64
```

For supported pushes, shared blobs are deduplicated. Live `done`/`skipped`
counters count unique digests. JSON and text summaries now use the same
`PushResult` totals as `layout push`: `manifests_pushed` counts document
publications including required root aliases, `blobs_uploaded` counts unique
uploads, and `blobs_skipped` includes reused per-manifest references. These totals
replace Docker push's former per-manifest recounting; output labels and JSON keys
are unchanged. `--json`, noninteractive stderr, and `--no-progress` suppress
animation and per-state progress lines.

Docker push exposes the common timing/debug/metrics controls independently of
`--request-report`. `--telemetry-format json` selects diagnostic formatting and
suppresses live animation; it neither enables reports nor changes result JSON.
The optional library `transfer_callback` is forwarded to layout push; see the
[callback reference](../library/transfer-progress.md).

### Supplying a registry client from Python

The library accepts a caller-owned client, allowing explicit credentials, retry
settings and custom middleware without moving registry logic into the CLI:

```python
from regshape.libs.docker import push_image
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(
    registry="registry.io",
    enable_retries=True,
    timeout=60,
))
result = push_image("nginx:latest", "registry.io/myrepo/nginx:v1", client=client)
print(result.manifests_pushed, result.blobs_uploaded, result.blobs_skipped)
```

The client's configured registry must match the destination hostname
case-insensitively and preserve its optional port; a mismatch raises `ValueError`
without publishing. The client configuration is not normalized or changed.
Bare `localhost` destinations are also recognized case-insensitively, so
`LOCALHOST/repo:v1` works with a client configured for `localhost`.
Its existing transport settings take precedence, so `insecure` is ignored when
`client` is supplied. The library does not close or replace the supplied client.

Export and strict local graph verification finish before `push_image` accesses
the supplied client. Constructing that client yourself may already resolve
credentials. If `client` is omitted, `push_image` constructs one and resolves
credentials only after successful local verification, preserving the CLI's
verification-before-credential-lookup guarantee.

---

## Error handling

The registry-facing tag/manifest/referrer commands prefer `--artifact / -a`;
Docker's local-image `--image / -i` selector is unchanged and is not deprecated.
See the [artifact-option migration guide](artifact-options.md).

| Error | Cause | Resolution |
|-------|-------|------------|
| Cannot connect to Docker daemon | Docker Desktop is not running | Start Docker Desktop |
| Image not found in local Docker store | Image name/tag does not exist locally | Run `regshape docker list` to check available images |
| Output directory is already an OCI Image Layout | Previous export exists at the path | Remove the directory or use a new path |
| Output directory already exists and is not empty | Non-empty directory at the output path | Use an empty or non-existent directory |
| Platform not available | Requested platform variant does not exist | Check available platforms in the error message |
