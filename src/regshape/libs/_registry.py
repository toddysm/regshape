"""Pure internal registry identity rules, independent of auth and transport.

Only exact bare Docker Hub hostnames have network equivalence. Credential
lookup and actual-response origin validation remain separate responsibilities.
"""


def _registry_host(registry: str) -> str:
    """Map bare Hub hostnames to its API host without normalizing other authorities.

    Matching is case-insensitive, but never strips ports, whitespace, trailing
    dots, paths or user information. The supplied configuration is not mutated.

    :param registry: Caller-supplied registry authority, not a URL.
    :returns: The Hub API hostname for an accepted bare host; otherwise the
        exact supplied string.
    """
    if registry.lower() in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        return "registry-1.docker.io"
    return registry
