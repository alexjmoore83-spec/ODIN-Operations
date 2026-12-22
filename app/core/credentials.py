"""
Credential discovery.

Credentials come ONLY from this process's environment (or the project's own ``.env``, loaded by the settings layer).
The platform never reads credential stores that belong to other applications.
"""

import os


def discover_nvidia_api_key() -> str:
    """Return the NVIDIA API key from ``NVIDIA_API_KEY`` / ``NV_API_KEY``, or an empty string. Never logs the value."""
    key = os.environ.get("NVIDIA_API_KEY") or os.environ.get("NV_API_KEY")
    return key.strip() if key and key.strip() else ""
