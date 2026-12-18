import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("workflow_deploy", ROOT / "deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "prompts" / "tableau").mkdir(parents=True)
    (tmp_path / "prompts" / "tableau" / "import_metric_view.md").write_text("current prompt", encoding="utf-8")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def _fake_cli(remote_prompts, calls):
    def run_cli(arguments, *, profile, target=None):
        calls.append(arguments[:2])
        if arguments[:2] == ["api", "get"]:
            name = arguments[2].split("name=", 1)[1].replace("%2F", "/")
            if name not in remote_prompts:
                raise subprocess.CalledProcessError(1, arguments, stderr="Error: scheduled insight not found")
            return {"name": name, "user_prompt": remote_prompts[name]}
        if arguments[:2] == ["current-user", "me"]:
            return {"id": "1"}
        return {"name": "automations/new"}

    return run_cli


def _save_state(deploy, name):
    state_path = deploy.ROOT / ".databricks" / "genie-code-dev.json"
    state_path.parent.mkdir()
    state_path.write_text(json.dumps({"import_metric_view": name}), encoding="utf-8")
    return state_path


def test_deploy_reuses_automation_whose_prompt_matches_file(deploy, monkeypatch):
    _save_state(deploy, "automations/old")
    calls = []
    monkeypatch.setattr(deploy, "run_cli", _fake_cli({"automations/old": "current prompt"}, calls))
    assert deploy.automation_id(profile="DEFAULT", target="dev", automation_name="import_metric_view") == "automations/old"
    assert ["api", "post"] not in calls


@pytest.mark.parametrize("remote_prompts", [{"automations/old": "edited earlier"}, {}])
def test_deploy_creates_automation_when_prompt_changed_or_missing(deploy, monkeypatch, remote_prompts):
    state_path = _save_state(deploy, "automations/old")
    monkeypatch.setattr(deploy, "run_cli", _fake_cli(remote_prompts, []))
    assert deploy.automation_id(profile="DEFAULT", target="dev", automation_name="import_metric_view") == "automations/new"
    assert json.loads(state_path.read_text(encoding="utf-8"))["import_metric_view"] == "automations/new"


def test_deploy_stops_on_unexpected_automation_read_error(deploy, monkeypatch):
    _save_state(deploy, "automations/old")

    def run_cli(arguments, *, profile, target=None):
        raise subprocess.CalledProcessError(1, arguments, stderr="Error: PERMISSION_DENIED")

    monkeypatch.setattr(deploy, "run_cli", run_cli)
    with pytest.raises(subprocess.CalledProcessError):
        deploy.automation_id(profile="DEFAULT", target="dev", automation_name="import_metric_view")


def test_replaced_automation_is_queued_for_deletion_only_when_it_still_exists(deploy, monkeypatch):
    _save_state(deploy, "automations/old")
    monkeypatch.setattr(deploy, "SUPERSEDED_AUTOMATIONS", [])
    monkeypatch.setattr(deploy, "run_cli", _fake_cli({"automations/old": "edited earlier"}, []))
    deploy.automation_id(profile="DEFAULT", target="dev", automation_name="import_metric_view")
    assert deploy.SUPERSEDED_AUTOMATIONS == ["automations/old"]

    (deploy.ROOT / ".databricks" / "genie-code-dev.json").write_text(json.dumps({"import_metric_view": "automations/gone"}))
    monkeypatch.setattr(deploy, "SUPERSEDED_AUTOMATIONS", [])
    monkeypatch.setattr(deploy, "run_cli", _fake_cli({}, []))
    deploy.automation_id(profile="DEFAULT", target="dev", automation_name="import_metric_view")
    assert deploy.SUPERSEDED_AUTOMATIONS == []


def test_a_failed_deletion_does_not_stop_the_deploy(deploy, monkeypatch):
    def run_cli(arguments, *, profile, target=None):
        raise subprocess.CalledProcessError(1, arguments, stderr="Error: PERMISSION_DENIED")

    monkeypatch.setattr(deploy, "run_cli", run_cli)
    assert deploy.delete_automation(profile="DEFAULT", name="automations/old") is False


def test_without_a_package_index_the_jobs_packages_stay_as_they_are(deploy):
    packages = ["../dist/*.whl", "lark==1.3.1"]

    assert deploy.with_package_index(packages, "") == packages
    assert deploy.with_package_index(packages, None) == packages


def test_a_package_index_installs_every_environment_from_the_workspace_mirror(deploy, monkeypatch):
    mirror = "https://mirror.example.com/simple"
    job = {"settings": {"name": "Propose", "deployment": {"kind": "BUNDLE"}, "environments": [
        {"environment_key": "workflow", "spec": {"dependencies": ["../dist/x.whl", "lark==1.3.1"]}},
        {"environment_key": "extracts", "spec": {"dependencies": ["--index-url=https://old.example.com", "tableauhyperapi"]}},
    ]}}
    sent = {}

    def run_cli(arguments, *, profile, target=None):
        if arguments[:2] == ["jobs", "get"]:
            return job
        sent.update(json.loads(Path(arguments[arguments.index("--json") + 1][1:]).read_text(encoding="utf-8")))
        return {}

    monkeypatch.setattr(deploy, "run_cli", run_cli)
    deploy.use_package_index(profile="p", job_id=7, package_index=mirror)

    environments = {item["environment_key"]: item["spec"]["dependencies"] for item in sent["new_settings"]["environments"]}
    assert environments == {
        "workflow": [f"--index-url={mirror}", "../dist/x.whl", "lark==1.3.1"],
        "extracts": [f"--index-url={mirror}", "tableauhyperapi"],  # an earlier mirror line is replaced, not kept twice
    }
    assert sent["job_id"] == 7 and "deployment" not in sent["new_settings"]
