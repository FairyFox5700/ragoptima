"""Shared fixtures."""

import pytest

from ragoptima.synthetic.corpus import SyntheticWorld, build_world


@pytest.fixture(scope="module")
def world() -> SyntheticWorld:
    return build_world(seed=7)
