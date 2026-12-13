"""Applies templates to a running Synapse, checks what they made, and destroys it.

Skipped unless SYNAPSEFORMATION_LIVE_TEST=1. SYNAPSEFORMATION_ENDPOINT and SYNAPSE_AUTH_TOKEN then name the Synapse and
a certified user of it, and the tests run with SYNAPSEFORMATION_REQUIRE_TOKEN, so the token goes nowhere else. They run
only against a Synapse on this machine, such as Synapse-Repository-Services' ./local/synapse up, whose S3 is LocalStack
at AWS_ENDPOINT_URL (default http://localhost:4566).
"""

import os
import uuid
from urllib.parse import urlparse

import pytest
from click.testing import CliRunner
from synapseclient.core.exceptions import SynapseHTTPError

from synapseformation import providers
from synapseformation.__main__ import cli, get_stack

pytestmark = pytest.mark.skipif(
    os.environ.get("SYNAPSEFORMATION_LIVE_TEST") != "1",
    reason="needs a running Synapse: set SYNAPSEFORMATION_LIVE_TEST=1, SYNAPSEFORMATION_ENDPOINT and SYNAPSE_AUTH_TOKEN",
)


@pytest.fixture
def backend(tmp_path, monkeypatch):
    """A state backend for the test's stack, with the client logged in afresh with the token alone."""
    monkeypatch.setenv(providers.REQUIRE_TOKEN_ENV_VAR, "1")
    # A client cached by an earlier test may have logged in some other way; monkeypatch restores it afterwards
    monkeypatch.setattr(providers, "_CLIENT", None)
    assert urlparse(providers.endpoint()).hostname in {"localhost", "127.0.0.1"}, (
        "the live tests run only against a Synapse on this machine"
    )
    return f"file://{tmp_path / 'state'}"


def run(command, template, backend):
    result = CliRunner().invoke(cli, [command, str(template), "--yes", "--backend-url", backend])
    assert result.exit_code == 0, result.output


def outputs(template, backend):
    return {name: value.value for name, value in get_stack(str(template), None, backend).outputs().items()}


def assert_not_found(get):
    with pytest.raises(SynapseHTTPError) as error:
        get()
    assert error.value.response.status_code == 404


def test_apply_and_destroy_with_running_synapse(tmp_path, backend):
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

    try:
        # call under test
        run("apply", template, backend)

        made = outputs(template, backend)
        syn = providers.get_client()
        project = syn.get(made["study"], downloadFile=False)
        folder = syn.get(made["raw_data"], downloadFile=False)
        assert project.name == f"synapseformation live {suffix}"
        assert folder.parentId == project.id
        assert syn.getTeam(made["analysts"]).name == f"synapseformation live {suffix}"
        assert set(syn.getPermissions(folder, made["analysts"])) == {"READ", "DOWNLOAD"}
        # The grant is on the folder's own ACL, not inherited from the project's
        assert syn.getPermissions(project, made["analysts"]) == []
    finally:
        # call under test
        run("destroy", template, backend)

    assert_not_found(lambda: syn.get(made["study"], downloadFile=False))
    assert_not_found(lambda: syn.getTeam(made["analysts"]))


def test_apply_storage_with_running_synapse(tmp_path, backend):
    boto3 = pytest.importorskip("boto3")
    suffix = uuid.uuid4().hex[:8]
    bucket = f"synapseformation-live-{suffix}"
    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566"),
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    syn = providers.get_client()
    s3.create_bucket(Bucket=bucket)
    # Synapse accepts an external S3 location only when the bucket's owner.txt names the user
    s3.put_object(Bucket=bucket, Key="owner.txt", Body=syn.getUserProfile()["userName"].encode())
    template = tmp_path / "storage.yaml"
    template.write_text(
        f"""version: 1
name: "synapseformation live storage test"
resources:
  study:
    type: project
    properties:
      name: "synapseformation live storage {suffix}"
  bucket_location:
    type: storage_location
    properties:
      bucket: {bucket}
      require_entity_authorization: true
  study_uploads:
    type: upload_destination
    properties:
      resource: !Ref study
      locations: [!Ref bucket_location]
  reports:
    type: folder
    properties:
      name: reports
      parent: !Ref study
  reports_uploads:
    type: upload_destination
    properties:
      resource: !Ref reports
      locations: [1]
"""
    )

    try:
        # call under test
        run("apply", template, backend)

        made = outputs(template, backend)
        location = syn.restGET(f"/storageLocation/{made['bucket_location']}")
        assert location["bucket"] == bucket
        assert location["requireEntityAuthorization"] is True
        setting = syn.restGET(f"/projectSettings/{made['study']}/type/upload")
        assert setting["locations"] == [int(made["bucket_location"])]
        setting = syn.restGET(f"/projectSettings/{made['reports']}/type/upload")
        assert setting["locations"] == [1]
    finally:
        try:
            # call under test
            run("destroy", template, backend)
        finally:
            s3.delete_object(Bucket=bucket, Key="owner.txt")
            s3.delete_bucket(Bucket=bucket)

    assert_not_found(lambda: syn.get(made["study"], downloadFile=False))
