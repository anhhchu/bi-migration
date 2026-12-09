import json
import tomllib
from pathlib import Path

import pytest

from datasource_semantic_migration import __version__

WORKFLOW_ROOT = Path(__file__).resolve().parents[1]
APP_PACKAGE = WORKFLOW_ROOT.parents[1] / "app" / "bi-migration-review" / "package.json"


def test_package_version_matches_pyproject():
    pyproject = tomllib.loads((WORKFLOW_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert __version__ == pyproject["project"]["version"]


@pytest.mark.skipif(not APP_PACKAGE.is_file(), reason="the App is not next to this workflow")
def test_workflow_and_app_release_the_same_version():
    assert __version__ == json.loads(APP_PACKAGE.read_text(encoding="utf-8"))["version"]
