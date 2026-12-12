"""Applies a template to a running Synapse, checks what it made, and destroys it.

Skipped unless SYNAPSEFORMATION_LIVE_TEST=1. SYNAPSEFORMATION_ENDPOINT and SYNAPSE_AUTH_TOKEN then name the Synapse and
a certified user of it, and the test runs with SYNAPSEFORMATION_REQUIRE_TOKEN, so the token goes nowhere else. It is
meant for a local stack, such as Synapse-Repository-Services' ./local/synapse up, never for production.
"""

import os
import uuid

import pytest
from click.testing import CliRunner
from synapseclient.core.exceptions import SynapseHTTPError

from synapseformation import providers
from synapseformation.__main__ import cli, get_stack

pytestmark = pytest.mark.skipif(
    os.environ.get("SYNAPSEFORMATION_LIVE_TEST") != "1",
    reason="needs a running Synapse: set SYNAPSEFORMATION_LIVE_TEST=1, SYNAPSEFORMATION_ENDPOINT and SYNAPSE_AUTH_TOKEN",
)


def test_apply_and_destroy_with_running_synapse(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSEFORMATION_REQUIRE_TOKEN", "1")
    suffix = uuid.uuid4().hex[:8]
    template = tmp_path / "live.yaml"
    template.write_text(
        f"""version: 1
name: "synapseformation live test"
resources:
  analysts:
    type: team
    properties:
      name: "synapseformation live {suffix}"
  study:
    type: project
    properties:
      name: "synapseformation live {suffix}"
  raw_data:
    type: folder
    properties:
      name: "Raw Data"
      parent: !Ref study
  raw_data_acl:
    type: acl
    properties:
      resource: !Ref raw_data
      grants:
        - principal: !Ref analysts
          access_type: [READ, DOWNLOAD]
"""
    )
    backend = f"file://{tmp_path / 'state'}"
    runner = CliRunner()

    # call under test
    applied = runner.invoke(cli, ["apply", str(template), "--yes", "--backend-url", backend])

    assert applied.exit_code == 0, applied.output
    outputs = {name: value.value for name, value in get_stack(str(template), None, backend).outputs().items()}
    syn = providers.get_client()
    project = syn.get(outputs["study"], downloadFile=False)
    folder = syn.get(outputs["raw_data"], downloadFile=False)
    assert project.name == f"synapseformation live {suffix}"
    assert folder.parentId == project.id
    assert set(syn.getPermissions(folder, outputs["analysts"])) == {"READ", "DOWNLOAD"}

    # call under test
    destroyed = runner.invoke(cli, ["destroy", str(template), "--yes", "--backend-url", backend])

    assert destroyed.exit_code == 0, destroyed.output
    with pytest.raises(SynapseHTTPError):
        syn.get(outputs["study"], downloadFile=False)
