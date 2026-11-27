from pathlib import Path

import pytest

from sentinel_uav.runtime import resolve_runtime_directory

pytestmark = pytest.mark.foundation


def test_explicit_local_directory_is_resolved_without_creating_it(tmp_path: Path) -> None:
    directory = tmp_path / "state" / ".." / "sentinel-state"

    assert resolve_runtime_directory(directory) == tmp_path.resolve() / "sentinel-state"
    assert not (tmp_path / "sentinel-state").exists()


def test_relative_directory_is_rejected() -> None:
    with pytest.raises(ValueError, match="absolute"):
        resolve_runtime_directory(Path("relative/runtime"))


def test_checkout_directory_is_rejected() -> None:
    checkout = Path(__file__).resolve().parents[1]

    with pytest.raises(ValueError, match="checkout"):
        resolve_runtime_directory(checkout / "runtime")


@pytest.mark.parametrize("onedrive_name", ["OneDrive", "oNeDrIvE - University"])
def test_standard_onedrive_directory_is_rejected(tmp_path: Path, onedrive_name: str) -> None:
    with pytest.raises(ValueError, match="OneDrive"):
        resolve_runtime_directory(tmp_path / onedrive_name / "runtime")


def test_custom_onedrive_directory_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced_root = tmp_path / "custom-sync"
    monkeypatch.setenv("OneDriveCommercial", str(synced_root))

    with pytest.raises(ValueError, match="OneDrive"):
        resolve_runtime_directory(synced_root / "runtime")


def test_existing_file_cannot_be_a_runtime_directory(tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_text("untouched", encoding="utf-8")

    with pytest.raises(ValueError, match="directory"):
        resolve_runtime_directory(file)

    assert file.read_text(encoding="utf-8") == "untouched"
