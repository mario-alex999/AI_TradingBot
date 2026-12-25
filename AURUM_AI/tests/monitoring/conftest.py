from __future__ import annotations

import sys
import warnings
from pathlib import Path
from typing import Any

import pytest

warnings.filterwarnings("ignore", message=".*Decimal objects natively.*")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "approvals"))   # Module 07 harness
sys.path.insert(0, str(HERE.parent / "execution"))   # Module 09 harness


@pytest.fixture(scope="session")
def m10_template_root(tmp_path_factory: Any) -> Any:
    return tmp_path_factory.mktemp("m10-template")


@pytest.fixture
def w(tmp_path: Any, m10_template_root: Any) -> Any:
    from m10_harness import W
    world = W(tmp_path, m10_template_root)
    yield world
    world.x.h.engine.dispose()
