"""Stand-in for Airflow, which runs in its own container and is not installed here.

Call `install_airflow_stub()` before importing anything from `airflow/dags/`. The names
below must match what the DAG files import: a missing parent package fails the import.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

_DAGS_DIR = str(Path(__file__).parent.parent / "airflow" / "dags")

_MODULES = (
    "airflow",
    "airflow.providers",
    "airflow.providers.standard",
    "airflow.providers.standard.operators",
    "airflow.providers.standard.operators.python",
)


def install_airflow_stub() -> None:
    """Register the fake Airflow modules and make the DAG files importable."""
    for name in _MODULES:
        sys.modules.setdefault(name, MagicMock())
    if _DAGS_DIR not in sys.path:
        sys.path.insert(0, _DAGS_DIR)
