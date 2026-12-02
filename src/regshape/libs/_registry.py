"""Pure internal registry identity rules, independent of auth and transport.

Only ASCII bare Docker Hub hostnames have network and credential-key equivalence.
Credential aliases never expand the trusted origin for authentication challenges.
"""


def _registry_host(registry: str) -> str:
    """Map bare Hub hostnames to their API host without normalizing other authorities.

    Matching is ASCII case-insensitive; non-ASCII authorities remain unchanged.
    Never strip ports, whitespace, trailing dots, paths or user information.
    The supplied configuration is not mutated.

    :param registry: Caller-supplied registry authority, not a URL.
    :returns: The Hub API hostname for an accepted bare host; otherwise the
        exact supplied string.
    """
    if registry.isascii() and registry.lower() in (
        "docker.io",
        "index.docker.io",
        "registry-1.docker.io",
    ):
        return "registry-1.docker.io"
    return registry


def _credential_keys(registry: str) -> tuple[str, ...]:
    """Return bounded read-only credential keys, checking exact input first.

    Accepted Hub hosts share historical and bare-host keys, deduplicated without
    changing case or spelling. All other inputs retain exact-key-only lookup.
    These keys must not be used to expand credential writes or removals.

    :param registry: Caller-supplied registry string.
    :returns: Ordered unique server-address strings for credential lookup.
    """
    if _registry_host(registry) != "registry-1.docker.io":
        return (registry,)
    return tuple(dict.fromkeys((
        registry,
        "https://index.docker.io/v1/",
        "registry-1.docker.io",
        "docker.io",
        "index.docker.io",
    )))
