"""Package version must stay aligned with pyproject.toml on Python 3.10+."""

import re
import unittest
from pathlib import Path

import adaptive_engine

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"\s*$')


def _pyproject_version(text):
    """Return the [project] version without requiring tomllib (3.11+)."""
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        data = tomllib.loads(text)
        return data["project"]["version"]
    match = _VERSION_RE.search(text)
    if match is None:
        raise AssertionError("pyproject.toml is missing a quoted version field")
    return match.group(1)


class VersionIntegrityTests(unittest.TestCase):
    def test_dunder_version_matches_pyproject(self):
        declared = _pyproject_version(PYPROJECT.read_text(encoding="utf-8"))
        self.assertEqual(adaptive_engine.__version__, declared)


if __name__ == "__main__":
    unittest.main(verbosity=2)
