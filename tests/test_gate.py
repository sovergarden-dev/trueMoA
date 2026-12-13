"""Exercise the isolated Hermes integration suite from pytest."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_CORE_AVAILABLE = all(
    importlib.util.find_spec(module) is not None
    for module in ("hermes_cli", "agent")
)


@pytest.mark.skipif(
    not _CORE_AVAILABLE,
    reason="live Hermes core (hermes_cli + agent) not available; "
           "run selftest.py inside a Hermes environment",
)
def test_all_guarantees() -> None:
    """All offline recovery guarantees in ``selftest.py`` must hold."""
    from true_moa.offline import run

    result = run(retries=3)
    assert result["ok"], result["log"]
    for skip in result["skipped"]:
        print(skip)
