"""Resolve local paths before creating application state."""

import os
from pathlib import Path

_SYNC_ROOT_VARIABLES = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")


def resolve_runtime_directory(directory: Path | None = None) -> Path:
    """Return an absolute, unsynchronized path without creating it."""
    if directory is None:
        if os.name == "nt":
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise ValueError("LOCALAPPDATA is required to select the Windows runtime directory")
            directory = Path(local_app_data) / "SentinelUav"
        else:
            directory = Path.home() / ".local" / "state" / "sentinel-uav"

    if not directory.is_absolute():
        raise ValueError("The runtime directory must be absolute")
    if directory.drive.startswith("\\\\"):
        raise ValueError("The runtime directory must be on a local filesystem")
    try:
        resolved = directory.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Cannot resolve the runtime directory: {directory}") from error
    if resolved.drive.startswith("\\\\"):
        raise ValueError("The runtime directory must be on a local filesystem")

    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file() and resolved.is_relative_to(checkout):
        raise ValueError("The runtime directory must be outside the project checkout")
    if _is_onedrive_path(resolved):
        raise ValueError("The runtime directory must be outside OneDrive")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("The runtime path must refer to a directory")

    return resolved


def _is_onedrive_path(path: Path) -> bool:
    for part in path.parts:
        name = part.casefold()
        if name == "onedrive" or name.startswith("onedrive - "):
            return True
    for variable in _SYNC_ROOT_VARIABLES:
        value = os.environ.get(variable)
        if value:
            root = Path(value)
            if root.is_absolute() and path.is_relative_to(root.resolve()):
                return True
    return False
