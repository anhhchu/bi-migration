"""Public Tableau sample files used as realistic test inputs (Superstore and its table mapping)."""

from __future__ import annotations

from pathlib import Path

SAMPLES_DIR = Path(__file__).resolve().parent / "fixtures" / "superstore"


def sample_file(name: str) -> Path:
    return SAMPLES_DIR / name
