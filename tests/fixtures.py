"""Optional local fixtures. The school workbook must stay outside the repository."""
import os
from pathlib import Path


def form_a_path() -> Path:
    configured = os.environ.get("SUBJECT_ALLOCATOR_FORM_A")
    if configured:
        return Path(configured).expanduser()
    name = "Form A - Mock Subject Selection (Responses).numbers"
    # Preserve the original macOS Google Drive setup without depending on a username.
    mounts = Path.home() / "Library" / "CloudStorage"
    return next(mounts.glob(f"GoogleDrive-*/My Drive/2627/Subject Selection/{name}"), mounts / name)


FORM_A_PATH = form_a_path()
