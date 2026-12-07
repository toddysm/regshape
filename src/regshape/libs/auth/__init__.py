#!/usr/bin/env python3

"""Registry credential snapshots, read-only resolution, verification and persisted login."""

from regshape.libs.auth.credentials import (
    RegistryCredentials,
    login,
    resolve_auth_credentials,
    validate_login_configuration,
    verify_credentials,
)

__all__ = [
    'credentials',
    'dockerconfig',
    'dockercredstore',
    'login',
    'RegistryCredentials',
    'registryauth',
    'resolve_auth_credentials',
    'validate_login_configuration',
    'verify_credentials',
]