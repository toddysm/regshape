#!/usr/bin/env python3

"""Registry authentication helpers for preflight, verification and persisted login."""

from regshape.libs.auth.credentials import login, validate_login_configuration, verify_credentials

__all__ = [
    'credentials',
    'dockerconfig',
    'dockercredstore',
    'login',
    'registryauth',
    'validate_login_configuration',
    'verify_credentials',
]