"""Tests for template parsing and dependency ordering"""

import json
import re
from pathlib import Path

import pytest

from synapseformation.engine import TemplateError, parse_template, view_type_mask
from synapseformation.utils import Ref, read_config

TEMPLATES = Path(__file__).parents[1] / "templates"


def template(**resources):
    return {"version": 1, "resources": resources}


EXAMPLE = template(
    acl={
        "type": "acl",
        "properties": {
            "resource": Ref("mri"),
            "grants": [{"principal": Ref("ds"), "access_type": ["READ"]}],
        },
    },
    mri={"type": "folder", "properties": {"name": "MRI", "parent": Ref("raw")}},
    raw={"type": "folder", "properties": {"name": "Raw", "parent": Ref("p")}},
    ds={"type": "team", "properties": {"name": "Data Scientists"}},
    p={"type": "project", "properties": {"name": "P"}},
)


def test_order_respects_dependencies_across_types():
    order = [s.logical_name for s in parse_template(EXAMPLE)]
    assert order.index("p") < order.index("raw") < order.index("mri")
    assert order.index("acl") > max(order.index("mri"), order.index("ds"))


def test_literal_ids_and_well_known_principals_need_no_dependency():
    specs = parse_template(
        template(
            f={"type": "folder", "properties": {"name": "F", "parent": "syn123"}},
            a={
                "type": "acl",
                "properties": {
                    "resource": "syn456",
                    "grants": [
                        {"principal": 3324230, "access_type": ["READ"]},
                        {"principal": "PUBLIC", "access_type": ["READ"]},
                        {"principal": "authenticated_users", "access_type": ["READ"]},
                    ],
                },
            },
        )
    )
    assert all(s.depends_on == [] for s in specs)


def test_import_and_protect_are_parsed():
    (spec,) = parse_template(
        template(
            p={
                "type": "project",
                "import": "syn9",
                "protect": True,
                "properties": {"name": "P"},
            }
        )
    )
    assert spec.import_id == "syn9"
    assert spec.protect is True


def curator_template(**overrides):
    resources = dict(
        p={"type": "project", "properties": {"name": "P"}},
        raw={"type": "folder", "properties": {"name": "Raw", "parent": Ref("p")}},
        ds={"type": "team", "properties": {"name": "Data Scientists"}},
        bio={
            "type": "json_schema",
            "properties": {
                "organization": "my.org",
                "name": "Bio",
                "version": "1.0.0",
                "path": "bio.json",
            },
        },
        files={
            "type": "file_based_metadata_task",
            "properties": {
                "folder": Ref("raw"),
                "curation_task_name": "BioFiles",
                "instructions": "annotate",
                "schema": Ref("bio"),
                "assignee": Ref("ds"),
                "view_type_mask": ["file", "FOLDER"],
            },
        },
        records={
            "type": "record_based_metadata_task",
            "properties": {
                "folder": "syn99",
                "record_set_name": "R",
                "record_set_description": "d",
                "curation_task_name": "BioRecords",
                "upsert_keys": ["specimenID"],
                "instructions": "fill in",
                "schema": "org.other-Thing-1.0.0",
            },
        },
    )
    resources.update(overrides)
    return template(**resources)


@pytest.fixture
def schema_dir(tmp_path):
    body = {"$id": "ignored", "type": "object", "properties": {"specimenID": {}}}
    (tmp_path / "bio.json").write_text(json.dumps(body))
    return tmp_path


def test_curator_resources(schema_dir):
    specs = {s.logical_name: s for s in parse_template(curator_template(), schema_dir)}
    # Synapse sets the schema's $id itself.
    assert specs["bio"].schema_body == {
        "type": "object",
        "properties": {"specimenID": {}},
    }
    assert sorted(specs["files"].depends_on) == ["bio", "ds", "raw"]
    # A literal schema URI and Synapse ID need no dependency.
    assert specs["records"].depends_on == []


def test_inline_schema_needs_no_file():
    (spec,) = parse_template(
        template(
            s={
                "type": "json_schema",
                "properties": {
                    "organization": "my.org",
                    "name": "n",
                    "version": "0.0.1",
                    "schema": {"type": "object"},
                },
            }
        )
    )
    assert spec.schema_body == {"type": "object"}


def test_schema_organization(schema_dir):
    config = curator_template(
        org={
            "type": "schema_organization",
            "import": "example.org",
            "properties": {
                "name": "example.org",
                "grants": [{"principal": Ref("ds"), "access_type": ["CREATE"]}],
            },
        }
    )
    config["resources"]["bio"]["properties"]["organization"] = Ref("org")
    specs = {s.logical_name: s for s in parse_template(config, schema_dir)}
    assert specs["org"].import_id == "example.org"
    assert specs["org"].depends_on == ["ds"]
    assert specs["bio"].depends_on == ["org"]
    order = [s.logical_name for s in parse_template(config, schema_dir)]
    assert order.index("org") < order.index("bio") < order.index("files")


def test_view_type_mask():
    assert view_type_mask("FILE") == 1
    assert view_type_mask(["file", "folder"]) == 9
    assert view_type_mask(33) == 33
    with pytest.raises(TemplateError, match="unknown view type"):
        view_type_mask(["FILE", "WIKI"])


def _with(name, **props):
    """``curator_template`` with properties of one resource replaced."""
    config = curator_template()
    resource = config["resources"][name]
    resource["properties"] = {**resource["properties"], **props}
    for key, value in props.items():
        if value is None:
            del resource["properties"][key]
    return config


@pytest.mark.parametrize(
    "config, message",
    [
        (_with("bio", version="1.0"), "version must look like"),
        (_with("bio", organization="my_org"), "invalid organization name"),
        (
            _with("bio", organization=Ref("nope")),
            "!Ref nope is not a resource in this template",
        ),
        (
            _with("bio", organization=Ref("ds")),
            "!Ref ds is a team, not a schema_organization",
        ),
        (
            curator_template(
                o={
                    "type": "schema_organization",
                    "properties": {"name": "org.sagebionetworks"},
                }
            ),
            "invalid organization name",
        ),
        (
            curator_template(
                o={"type": "schema_organization", "properties": {"name": "1st.org"}}
            ),
            "invalid organization name",
        ),
        (
            curator_template(
                o={
                    "type": "schema_organization",
                    "import": "other.org",
                    "properties": {"name": "example.org"},
                }
            ),
            "'import' must be the organization name",
        ),
        (
            curator_template(
                o={
                    "type": "schema_organization",
                    "properties": {"name": "example.org", "grants": [{"principal": 1}]},
                }
            ),
            "needs principal and access_type",
        ),
        (_with("bio", version="0.0.0"), "version must look like"),
        (_with("bio", path=None), "exactly one of 'path' or 'schema'"),
        (_with("bio", schema={"type": "object"}), "exactly one of 'path' or 'schema'"),
        (_with("bio", path="missing.json"), "not found"),
        (_with("files", schema=Ref("nope")), "!Ref nope is not a resource"),
        (
            _with("files", schema=Ref("ds")),
            "!Ref ds is a team, not a json_schema",
        ),
        (
            _with("files", folder=Ref("ds")),
            "!Ref ds is a team, not a folder or project",
        ),
        (_with("files", authorization_mode="ANYONE"), "authorization_mode must be"),
        (_with("files", view_type_mask="WIKI"), "unknown view type"),
        (_with("files", column_order="age"), "column_order: must be a list"),
        (_with("records", upsert_keys=[]), "upsert_keys: must be a non-empty list"),
        (_with("records", schema=None), "missing properties \\['schema'\\]"),
        (
            curator_template(
                b={
                    "type": "schema_binding",
                    "import": "syn1",
                    "properties": {"resource": "syn1", "schema": "o-n-1.0.0"},
                }
            ),
            "'import' is not supported for schema_binding",
        ),
    ],
)
def test_invalid_curator_templates(schema_dir, config, message):
    with pytest.raises(TemplateError, match=message):
        parse_template(config, schema_dir)


@pytest.mark.parametrize(
    "config, message",
    [
        ({}, "non-empty 'resources'"),
        (template(x={"type": "wiki", "properties": {}}), "unknown type 'wiki'"),
        (
            template(t={"type": "team", "properties": {"name": "Team (demo)"}}),
            "invalid team name 'Team \\(demo\\)'",
        ),
        (
            template(t={"type": "team", "properties": {"name": "AB"}}),
            "invalid team name",
        ),
        (template(x={"type": "folder", "properties": {"name": "X"}}), "missing"),
        (
            template(
                x={"type": "folder", "properties": {"name": "X", "parent": "nope"}}
            ),
            "expected !Ref <project or folder> or a Synapse ID",
        ),
        (
            template(
                x={
                    "type": "folder",
                    "properties": {"name": "X", "parent": Ref("missing")},
                }
            ),
            "!Ref missing is not a resource in this template",
        ),
        (
            template(
                t={"type": "team", "properties": {"name": "Team T"}},
                x={"type": "folder", "properties": {"name": "X", "parent": Ref("t")}},
            ),
            "!Ref t is a team, not a folder or project",
        ),
        (
            template(
                a={"type": "folder", "properties": {"name": "A", "parent": Ref("b")}},
                b={"type": "folder", "properties": {"name": "B", "parent": Ref("a")}},
            ),
            "cycle",
        ),
        (
            template(
                a={
                    "type": "acl",
                    "import": "syn1",
                    "properties": {"resource": "syn1", "grants": []},
                }
            ),
            "not supported for acl",
        ),
        (
            template(
                a={
                    "type": "acl",
                    "properties": {"resource": "syn1", "grants": [{"principal": 1}]},
                }
            ),
            "needs principal and access_type",
        ),
    ],
)
def test_invalid_templates(config, message):
    with pytest.raises(TemplateError, match=message):
        parse_template(config)


def _folder(parent, **extra):
    return template(
        p={"type": "project", "properties": {"name": "P"}},
        x={"type": "folder", "properties": {"name": "X", "parent": parent, **extra}},
    )


def test_json_long_form_ref():
    specs = {s.logical_name: s for s in parse_template(_folder({"Ref": "p"}))}
    assert specs["x"].depends_on == ["p"]


def test_plain_strings_are_literals(schema_dir):
    # Dots in literal organization names and schema URIs are not references.
    config = curator_template()
    config["resources"]["bio"]["properties"]["organization"] = "example.org"
    specs = {s.logical_name: s for s in parse_template(config, schema_dir)}
    assert specs["bio"].depends_on == []
    assert specs["records"].depends_on == []  # schema: org.other-Thing-1.0.0


@pytest.mark.parametrize(
    "config, message",
    [
        (
            _folder("project.p"),
            "'project.p' is a plain string, not a reference; write !Ref p",
        ),
        (_folder({"Ref": 3}), "Ref needs the name of a resource"),
        (_folder(Ref("p"), description=Ref("p")), "can only use !Ref in parent"),
        (
            template(
                p={"type": "project", "properties": {"name": Ref("p")}},
            ),
            "a project can only use !Ref in no properties",
        ),
        (
            template(
                ds={"type": "team", "properties": {"name": "Data Scientists"}},
                a={
                    "type": "acl",
                    "properties": {
                        "resource": "syn1",
                        "grants": [{"principal": "team.ds", "access_type": ["READ"]}],
                    },
                },
            ),
            "write !Ref ds",
        ),
        (
            template(
                s={
                    "type": "json_schema",
                    "properties": {
                        "organization": "my.org",
                        "name": "n",
                        "version": "1.0.0",
                        "schema": {"properties": {"a": {"default": Ref("x")}}},
                    },
                }
            ),
            "!Ref is not allowed in it",
        ),
    ],
)
def test_reference_errors(config, message):
    with pytest.raises(TemplateError, match=re.escape(message)):
        parse_template(config)


def test_ref_uses_the_logical_name_not_the_synapse_name():
    specs = parse_template(
        template(
            study_project={"type": "project", "properties": {"name": "Treat AD"}},
            study_folder={
                "type": "folder",
                "properties": {"name": "Treat AD", "parent": Ref("study_project")},
            },
        )
    )
    folder = next(s for s in specs if s.logical_name == "study_folder")
    assert folder.depends_on == ["study_project"]


def storage_template(**overrides):
    resources = dict(
        p={"type": "project", "properties": {"name": "P"}},
        sts={"type": "folder", "properties": {"name": "sts", "parent": Ref("p")}},
        sts_acl={
            "type": "acl",
            "properties": {"resource": Ref("sts"), "exclusive": True, "grants": []},
        },
        loc={
            "type": "storage_location",
            "properties": {"bucket": "b", "sts_enabled": True},
        },
        dest={
            "type": "upload_destination",
            "depends_on": ["sts_acl"],
            "properties": {"resource": Ref("sts"), "locations": [Ref("loc"), 12345]},
        },
    )
    resources.update(overrides)
    return template(**resources)


def test_storage_resources_and_depends_on():
    specs = parse_template(storage_template())
    by_name = {s.logical_name: s for s in specs}
    # A literal storage location ID needs no dependency.
    assert sorted(by_name["dest"].depends_on) == ["loc", "sts", "sts_acl"]
    assert by_name["loc"].depends_on == []
    order = [s.logical_name for s in specs]
    assert order.index("sts_acl") < order.index("dest")


def test_storage_example_template():
    config = read_config(str(TEMPLATES / "storage_template.yaml"))
    specs = {s.logical_name: s for s in parse_template(config)}
    assert sorted(specs["sts_uploads"].depends_on) == [
        "sts_folder",
        "sts_folder_acl",
        "sts_location",
    ]
    assert specs["bucket_location"].properties["require_entity_authorization"] is True
    assert specs["reports_uploads"].properties["locations"] == [1]


def _storage_with(name, depends_on=None, **props):
    """``storage_template`` with properties (or depends_on) of one resource set."""
    config = storage_template()
    resource = config["resources"][name]
    resource["properties"] = {**resource["properties"], **props}
    for key, value in props.items():
        if value is None:
            del resource["properties"][key]
    if depends_on is not None:
        resource["depends_on"] = depends_on
    return config


@pytest.mark.parametrize(
    "config, message",
    [
        (_storage_with("loc", bucket=None), "missing properties ['bucket']"),
        (_storage_with("loc", bucket=""), "loc.bucket: must be a bucket name"),
        (_storage_with("loc", bucket=Ref("p")), "can only use !Ref in no properties"),
        (_storage_with("loc", sts_enabled="yes"), "sts_enabled: must be true or false"),
        (
            _storage_with("loc", require_entity_authorization=1),
            "require_entity_authorization: must be true or false",
        ),
        (_storage_with("sts_acl", exclusive=1), "exclusive: must be true or false"),
        (_storage_with("dest", locations=[]), "locations: must be a non-empty list"),
        (
            _storage_with("dest", locations=["12345"]),
            "locations[0]: expected !Ref <storage_location> or a storage location ID",
        ),
        (
            _storage_with("dest", locations=[Ref("p")]),
            "!Ref p is a project, not a storage_location",
        ),
        (
            _storage_with("dest", resource=Ref("loc")),
            "!Ref loc is a storage_location, not a folder or project",
        ),
        (
            _storage_with("dest", depends_on=["nope"]),
            "dest.depends_on: nope is not a resource in this template",
        ),
        (
            _storage_with("dest", depends_on="sts_acl"),
            "dest.depends_on: must be a list of names",
        ),
        (
            _storage_with("sts_acl", depends_on=["dest"]),
            "dependency cycle between resources: ['dest', 'sts_acl']",
        ),
        (_storage_with("p", depends_on=["p"]), "dependency cycle"),
    ],
)
def test_invalid_storage_templates(config, message):
    with pytest.raises(TemplateError, match=re.escape(message)):
        parse_template(config)


def upload_template():
    return storage_template(
        ds={"type": "team", "properties": {"name": "Data Scientists"}},
        upload={
            "type": "upload_task",
            "depends_on": ["dest"],
            "properties": {
                "project": Ref("p"),
                "data_type": "upload:src",
                "instructions": "Upload one batch at a time.",
                "source_id": "src",
                "data_storage_location": Ref("loc"),
                "data_folder": Ref("sts"),
                "submissions_folder": "syn2",
                "report_folder": "syn3",
                "sidecar_schema_id": "org-sidecar-1.0.0",
                "executor_id": "rapid-intake",
                "run_as_principal_id": 3481671,
                "assignee": Ref("ds"),
                "next_task_template": {
                    "data_type": "qc:${sourceId}:${batchId}",
                    "executor_id": "cirro-qc",
                },
            },
        },
    )


def test_upload_task_references_and_depends_on():
    specs = {s.logical_name: s for s in parse_template(upload_template())}
    # The literal folder IDs need no dependency.
    assert sorted(specs["upload"].depends_on) == ["dest", "ds", "loc", "p", "sts"]


def _upload_with(**props):
    """``upload_template`` with properties of the upload task set."""
    config = upload_template()
    properties = config["resources"]["upload"]["properties"]
    properties.update(props)
    for key, value in props.items():
        if value is None:
            del properties[key]
    return config


@pytest.mark.parametrize(
    "config, message",
    [
        (
            _upload_with(run_as_principal_id=None),
            "missing properties ['run_as_principal_id']",
        ),
        (_upload_with(report_schema="x"), "unknown properties ['report_schema']"),
        (_upload_with(project=Ref("sts")), "!Ref sts is a folder, not a project"),
        (
            _upload_with(data_storage_location=Ref("sts")),
            "!Ref sts is a folder, not a storage_location",
        ),
        (
            _upload_with(source_id=Ref("p")),
            "upload.source_id: a upload_task can only use !Ref in",
        ),
        (
            _upload_with(run_as_principal_id="3481671"),
            "run_as_principal_id: must be a numeric principal ID",
        ),
        (
            _upload_with(run_as_principal_id=True),
            "run_as_principal_id: must be a numeric principal ID",
        ),
        (
            _upload_with(next_task_template={"data_type": "qc", "executor": "x"}),
            "next_task_template: needs data_type and executor_id",
        ),
    ],
)
def test_invalid_upload_tasks(config, message):
    with pytest.raises(TemplateError, match=re.escape(message)):
        parse_template(config)
