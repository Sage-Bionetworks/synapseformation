"""Test the command line client"""

from types import SimpleNamespace

import click
import pytest
from pulumi import automation as auto

from synapseformation import __main__ as main
from synapseformation.engine import ENVIRONMENT_OUTPUT
from synapseformation.providers import ENDPOINT_ENV_VAR, STAGING_ENV_VAR

DEV = "https://repo-prod.dev.sagebase.org"


@pytest.fixture
def recorded_stack(monkeypatch, tmp_path):
    """Return get_stack for a template whose stack recorded ``environment``."""
    template = tmp_path / "study.yaml"
    template.write_text(
        "resources:\n  t:\n    type: team\n    properties:\n      name: Study team\n"
    )
    monkeypatch.delenv(ENDPOINT_ENV_VAR, raising=False)
    monkeypatch.delenv(STAGING_ENV_VAR, raising=False)
    monkeypatch.setattr(main.shutil, "which", lambda _: "pulumi")

    def get_stack(environment):
        stack = SimpleNamespace(
            name="study",
            outputs=lambda: {ENVIRONMENT_OUTPUT: SimpleNamespace(value=environment)},
        )
        monkeypatch.setattr(auto, "create_or_select_stack", lambda **_: stack)
        return main.get_stack(str(template), None, "s3://bucket")

    return get_stack


def test_get_stack_with_endpoint_stack_refuses_production(recorded_stack):
    with pytest.raises(
        click.ClickException, match=f"manages Synapse {DEV}, not production"
    ):
        recorded_stack(DEV)


def test_get_stack_with_production_stack_refuses_endpoint(recorded_stack, monkeypatch):
    monkeypatch.setenv(ENDPOINT_ENV_VAR, DEV)
    with pytest.raises(
        click.ClickException, match=f"manages Synapse production, not {DEV}"
    ):
        recorded_stack("production")


def test_get_stack_with_same_endpoint_runs(recorded_stack, monkeypatch):
    monkeypatch.setenv(ENDPOINT_ENV_VAR, f"{DEV}/")
    assert recorded_stack(DEV).name == "study"
