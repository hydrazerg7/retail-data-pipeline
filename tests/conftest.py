"""Shared fixtures: one pipeline run on the real extract, used by several test files."""

import hashlib

import pytest

import pipeline
from config import RAW_DIR


def raw_digests() -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(RAW_DIR.glob("*.csv"))}


@pytest.fixture(scope="session")
def real_run(tmp_path_factory):
    """(result, output folder, raw file hashes before the run, raw file hashes after it)."""
    out_dir = tmp_path_factory.mktemp("output")
    before = raw_digests()
    result = pipeline.run(out_dir=out_dir)
    return result, out_dir, before, raw_digests()
