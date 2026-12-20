from __future__ import annotations

import sys
import warnings
from pathlib import Path
from typing import Any

import pytest

warnings.filterwarnings("ignore", message=".*Decimal objects natively.*")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "approvals"))   # reuse the Module 07 harness


@pytest.fixture(scope="session")
def m09_template_root(tmp_path_factory: Any) -> Any:
    return tmp_path_factory.mktemp("m09-template")


@pytest.fixture
def x(tmp_path: Any, m09_template_root: Any) -> Any:
    from m09_harness import X
    world = X(tmp_path, m09_template_root)
    yield world
    world.h.engine.dispose()
