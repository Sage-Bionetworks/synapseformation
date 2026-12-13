# synapseformation

[![Get synapseformation from PyPI](https://img.shields.io/pypi/v/synapseformation.svg?&logo=pypi)](https://pypi.python.org/pypi/synapseformation) [![Coverage Status](https://img.shields.io/coveralls/github/Sage-Bionetworks/synapseformation.svg?&label=coverage&logo=Coveralls)](https://coveralls.io/github/Sage-Bionetworks/synapseformation) [![build](https://github.com/Sage-Bionetworks/synapseformation/actions/workflows/ci.yml/badge.svg)](https://github.com/Sage-Bionetworks/synapseformation/actions/workflows/ci.yml)

> [!WARNING]
> This package is not actively maintained and is an MVP. The functionality and dependencies may change at any time, but will follow semantic versioning guidelines. Use at your own risk.

> [!CAUTION]
> This project is completely AI vibe coded. Read what `plan` says it will change before you `apply`, and try new templates against Synapse staging (`--staging`) first.

Manage Synapse teams, projects, folders, access controls, storage locations, upload destinations, JSON schemas, metadata curation tasks and upload tasks as code, from a YAML or JSON [template](templates). `synapseformation` runs on the [Pulumi](https://www.pulumi.com/) engine, which handles state, dependency ordering, plans, drift detection and deletes. Each Synapse resource type is a Pulumi dynamic provider written in Python on top of the `synapseclient` object models.

## Installation

```
pip install synapseformation
```

`synapseformation` supports Python 3.11 to 3.15.

You also need the [Pulumi CLI](https://www.pulumi.com/docs/install/). No Pulumi Cloud account is needed: state is kept locally by default.

Synapse credentials are read from `SYNAPSE_AUTH_TOKEN` or `~/.synapseConfig`. Set `SYNAPSEFORMATION_REQUIRE_TOKEN=1` to use only `SYNAPSE_AUTH_TOKEN`: `synapseformation` then fails if it is not set, rather than falling back to `~/.synapseConfig`, and also fails if `SYNAPSEFORMATION_ENDPOINT` is not set, rather than guessing which Synapse the token is for. Run commands from an activated virtual environment that has `synapseformation` installed, because Pulumi runs the providers in a separate Python process.

## Usage

```
synapseformation plan TEMPLATE      # show what would change (reads Synapse first to catch drift)
synapseformation apply TEMPLATE     # create, update and delete to match the template
synapseformation refresh TEMPLATE   # update state from Synapse without changing anything
synapseformation output TEMPLATE    # print the Synapse ID of each resource
synapseformation destroy TEMPLATE   # delete everything this template manages
```

Useful options: `--diff` for property-level changes, `--yes` to skip confirmation, `--no-refresh` to skip reading Synapse first, `--stack NAME` to manage several copies of one template, and `--staging` to work against Synapse staging (`https://staging.synapse.org`) instead of production. `SYNAPSEFORMATION_STAGING=1` does the same as `--staging`.
Set `SYNAPSEFORMATION_ENDPOINT` to a Synapse base URL, such as `https://repo-prod.dev.sagebase.org`, to work against that Synapse instead; it takes precedence over `--staging`.

### Trying a template against a local Synapse

[Synapse-Repository-Services](https://github.com/Sage-Bionetworks/Synapse-Repository-Services) runs any branch as a local stack with `./local/synapse up`, which seeds a certified test user and writes its token to `local/.state/user.json`.
Point `synapseformation` at it with the endpoint and that token:

```
export SYNAPSEFORMATION_ENDPOINT=http://localhost:8080/services-repository-develop-SNAPSHOT
export SYNAPSE_AUTH_TOKEN=<the accessToken in local/.state/user.json>
synapseformation apply templates/example_template.yaml --yes
```

The template's Pulumi stack records the local endpoint, so its state is never applied to another Synapse.
`tests/test_live.py` applies templates there, checks what they made, and destroys it: a team, a project, a folder and an ACL, and a protected storage location on a new LocalStack bucket made the project's upload destination, with a folder on Synapse's default storage.
Run it with `SYNAPSEFORMATION_LIVE_TEST=1` and the two variables above, and with `boto3` installed for the storage test, which writes the bucket's `owner.txt` to LocalStack (`AWS_ENDPOINT_URL`, by default `http://localhost:4566`).
It refuses any endpoint not on this machine.

### State

Each template file gets its own Pulumi stack, named after the file. State is stored in `./.synapseformation/` unless you pass `--backend-url` or set `PULUMI_BACKEND_URL`. For shared use, put state somewhere central, for example `--backend-url s3://my-bucket/synapseformation`.

With `--staging` the stack is named `<template>-staging`. Staging is a copy of production, so the same Synapse IDs exist in both; each stack records which one it manages, and `synapseformation` refuses to run a stack against the other.
A stack run with `SYNAPSEFORMATION_ENDPOINT` records that endpoint instead, so it is refused against production, staging or any other endpoint.

## Templates

```yaml
version: 1
name: "Example"
resources:
  data_scientists:
    type: team
    properties:
      name: "Example Data Scientists"
      description: "Analysts on the study"

  study_project:
    type: project
    protect: true            # refuse to delete
    properties:
      name: "Example Study"

  raw_data:
    type: folder
    properties:
      name: "Raw Data"
      parent: !Ref study_project

  raw_data_acl:
    type: acl
    properties:
      resource: !Ref raw_data
      grants:
        - principal: !Ref data_scientists
          access_type: [READ, DOWNLOAD]
        - principal: AUTHENTICATED_USERS
          access_type: [READ]
```

| Type | Properties |
| --- | --- |
| `team` | `name`, `description`, `can_public_join` |
| `project` | `name`, `description` |
| `folder` | `name`, `parent`, `description` |
| `acl` | `resource`, `grants` (list of `principal` and `access_type`), `exclusive` |
| `storage_location` | `bucket`, `base_key`, `sts_enabled`, `require_entity_authorization` |
| `upload_destination` | `resource`, `locations` (list) |
| `schema_organization` | `name`, `grants` (as for `acl`) |
| `json_schema` | `organization`, `name`, `version`, and `path` (a JSON file, relative to the template) or `schema` (inline) |
| `schema_binding` | `resource`, `schema`, `enable_derived_annotations` |
| `file_based_metadata_task` | `folder`, `curation_task_name`, `instructions`, `schema`, `enable_derived_annotations`, `entity_view_name`, `view_type_mask`, `column_order`, `assignee`, `authorization_mode` |
| `record_based_metadata_task` | `folder`, `record_set_name`, `record_set_description`, `curation_task_name`, `upsert_keys`, `instructions`, `schema`, `bind_schema_to_record_set`, `enable_derived_annotations`, `column_order`, `assignee`, `authorization_mode` |
| `upload_task` | `project`, `data_type`, `instructions`, `source_id`, `data_storage_location`, `data_folder`, `submissions_folder`, `report_folder`, `sidecar_schema_id`, `report_schema_id`, `executor_id`, `run_as_principal_id`, `assignee`, `next_task_template` (`data_type`, `executor_id`, `assignee`) |

### References

One resource points at another with `!Ref <logical_name>`, as in AWS CloudFormation. `!Ref` is a YAML tag; in a JSON template write `{"Ref": "raw_data"}` instead (that long form works in YAML too). A reference stands for the other resource's ID, and resources can be listed in any order: dependencies are worked out from the references.

`!Ref` uses the *logical name*, the key under `resources`, not the resource's `name` in Synapse. Keys are unique across all types, so `!Ref` needs no type; Synapse names can repeat freely:

```yaml
resources:
  study_project:              # logical name, used by !Ref; must be unique
    type: project
    properties:
      name: "Treat AD"        # Synapse name; may repeat
  study_folder:
    type: folder
    properties:
      name: "Treat AD"        # same Synapse name as the project is fine
      parent: !Ref study_project
```

The type is checked where the reference is used, so `parent: !Ref data_scientists` is an error because a team cannot be a parent. A template that uses the same key twice is rejected.

Any plain string is a literal, never a reference:

| Property | `!Ref` to a | or a literal |
| --- | --- | --- |
| `parent`, `resource`, `folder`, `data_folder`, `submissions_folder`, `report_folder` | `project` or `folder` | Synapse ID, such as `syn123` |
| `project` | `project` | Synapse ID, such as `syn123` |
| `principal`, `assignee` | `team` | numeric principal ID; `principal` also takes `PUBLIC` or `AUTHENTICATED_USERS` |
| `schema` | `json_schema` | URI of a schema already registered in Synapse |
| `organization` | `schema_organization` | name of an existing organization |
| `locations`, `data_storage_location` | `storage_location` | storage location ID, such as `12345` |

`!Ref` is only accepted in these properties. Before 1.0.0, references were strings such as `folder.raw_data`; those are now an error that tells you which `!Ref` to write.

Editors that validate YAML may flag `!Ref` as an unknown tag. For the VS Code YAML extension, add `"yaml.customTags": ["!Ref scalar"]` to your settings.

Any team, project, folder or schema organization can take:

- `import: <id>` to adopt an existing resource (for an organization, its name). It is updated to match the template and managed from then on, including deletion on `destroy`, so combine it with `protect` if it should outlive the stack.
- `protect: true` to make `apply` and `destroy` refuse to delete it.

Any resource can take `depends_on: [<logical_name>, ...]` to be created after other resources it does not reference (and deleted before them), as CloudFormation's `DependsOn`. The names must be in the template, and a cycle is an error.

### How ACLs behave

An `acl` resource manages grants only for the principals it lists. Other entries, such as the creator's administrator access, are left alone. If the entity was inheriting its permissions, the inherited ACL is copied down first so nobody loses access. Removing the `acl` resource then restores inheritance; otherwise it removes only its own principals.

With `exclusive: true`, the entity's own ACL is exactly `grants` plus your entry (the user `synapseformation` logs in as), which is never changed, since that access is what lets `synapseformation` manage the entity. Every other principal, such as anyone shared with by hand, shows as drift in `plan` and is removed by `apply`. An entity that was inheriting gets an ACL of `grants` plus you as administrator, not a copy of the inherited one. Listing yourself in an exclusive `grants` is an error.

### Storage locations

```yaml
  bucket_location:
    type: storage_location
    properties:
      bucket: example-bucket

  project_uploads:
    type: upload_destination
    properties:
      resource: !Ref study_project
      locations: [!Ref bucket_location]

  sts_folder_acl:
    type: acl
    properties:
      resource: !Ref sts_folder
      exclusive: true
      grants:
        - principal: 3333333
          access_type: [READ, DOWNLOAD, CREATE, UPDATE, DELETE]

  sts_location:
    type: storage_location
    properties:
      bucket: example-bucket
      sts_enabled: true

  sts_uploads:
    type: upload_destination
    depends_on: [sts_folder_acl]   # the folder's own sharing first
    properties:
      resource: !Ref sts_folder
      locations: [!Ref sts_location]
```

See [`templates/storage_template.yaml`](templates/storage_template.yaml) for the full example.

- `storage_location` is an external S3 storage location of yours on `bucket` (under `base_key`, if given). Synapse checks the bucket's `owner.txt` lists you, and returns your existing location when you create an identical one. Locations cannot change, so editing any property makes a new one; Synapse cannot delete them, so a removed location stays in Synapse, unused.
- `upload_destination` makes `locations` the project's or folder's upload locations, replacing any others (including Synapse's default storage); the first is the default. A change made by hand shows as drift. Removing it removes the upload setting, so the container uploads where its parent does.
- With `sts_enabled: true`, principals the folder is shared with can get temporary AWS (STS) credentials for the bucket. Give the folder an exclusive `acl` and make its `upload_destination` depend on it, so it never shares the project's settings while it has an STS location.
- With `require_entity_authorization: true`, Synapse protects the location's files, and those of every location on the same bucket under its `base_key`: each is served only through the one FileEntity whose data file it is, to whoever that entity lets download it, and can't be a RecordSet's data file, a wiki attachment or a message body. Synapse refuses it together with `sts_enabled`. A folder whose files must not be protected, such as one holding RecordSets, gets Synapse's default storage, location `1`, as its `upload_destination`.

### Upload tasks

```yaml
  intake:
    type: upload_task
    properties:
      project: !Ref study_project
      data_type: "upload:example-source"
      instructions: "Upload each batch with its sidecar."
      source_id: example-source
      data_storage_location: !Ref bucket_location
      data_folder: !Ref data_folder
      submissions_folder: !Ref submissions_folder
      report_folder: !Ref report_folder
      sidecar_schema_id: example.org-Sidecar-1.0.0
      report_schema_id: example.org-Report-1.0.0   # optional
      executor_id: rapid-intake
      run_as_principal_id: 3481671
      next_task_template:                          # optional
        data_type: "qc:${sourceId}:${batchId}"
        executor_id: cirro-qc
        assignee: 3481671                          # optional
```

An `upload_task` is a curation task with Synapse's `UploadTaskProperties`: where a contributor's batches are stored and reported, the schema each sidecar must match, and the executor that registers each batch as the `run_as_principal_id` user.
Synapse saves `run_as_principal_id` only from that user, so apply a template that sets it with that user's token.
`next_task_template` is the task Synapse creates and runs each time a run of this task completes with outcome SUCCEEDED.
Synapse fills in `${sourceId}` and `${batchId}` in its `data_type`, so `synapseformation` sends them as written.
Synapse cannot move a task to another project, so a new `project` deletes the old task before creating the new one; any other change, including a new `data_type`, updates the task in place.
The ID that `output` prints for an upload task is its task ID.

### Metadata curation

The curation types cover what the `synapseclient.extensions.curator` functions do, as resources that can be planned, updated and deleted. See [`templates/curator_template.yaml`](templates/curator_template.yaml) for a full example.

```yaml
  example_org:
    type: schema_organization
    properties:
      name: "example.org"
      grants:
        - principal: !Ref curators
          access_type: [CREATE, READ]

  biospecimen_schema:
    type: json_schema            # register_jsonschema
    properties:
      organization: !Ref example_org
      name: "Biospecimen"
      version: "1.0.0"
      path: schemas/biospecimen.json

  biospecimen_metadata:
    type: record_based_metadata_task   # create_record_based_metadata_task
    properties:
      folder: !Ref biospecimen_records
      record_set_name: "Biospecimen records"
      record_set_description: "One row per biospecimen"
      curation_task_name: "BiospecimenRecords"
      upsert_keys: [specimenID]
      instructions: "Fill in one row for every specimen collected."
      schema: !Ref biospecimen_schema
```

- `schema_organization` creates the organization that schemas are registered in. Organization names are global across Synapse: 6 to 250 characters in dot-separated parts that start with a letter and contain only letters and digits. `grants` work like `acl` grants: only the listed principals are managed, so you keep your own access. Synapse won't delete an organization that still has schemas, so `import` and `protect` it if other people register schemas there too.
- `json_schema` registers one schema version in an organization. A registered version cannot change, so editing the body without bumping `version` is an error. Bumping it registers the new version, points the template's bindings and tasks at it, then deletes the old version. Bindings made outside the template are not moved.
- `schema_binding` is `bind_jsonschema`: it binds a schema to a project or folder.
- `file_based_metadata_task` binds `schema` to the folder (if given; otherwise the folder must already have one), creates a file view with one column per schema property, and creates a file-based curation task. A new schema, `view_type_mask` or `column_order` recreates the view. The view holds no data, since annotations live on the files.
- `record_based_metadata_task` creates a record set whose CSV has one column per schema property (upsert keys first), binds the schema to it unless `bind_schema_to_record_set: false`, and creates a record-based curation task. The schema only shapes the empty CSV: once the record set exists its rows belong to the curators, so later schema changes rebind it but never rewrite or replace it. No Grid is created; curators open grid sessions from the task.
- `view_type_mask` takes a name or list of names (`FILE`, `FOLDER`, ...) or an integer. `authorization_mode` is `SESSION_OWNER` or `SOURCE_BENEFACTOR`.
- Synapse allows one curation task per `curation_task_name` in a project. Renaming one deletes the old task before creating the new one.

## Using it from Python

The providers are ordinary Pulumi resources, so they can be used in a Pulumi program directly:

```python
from synapseformation.providers import SynapseProject, SynapseFolder

project = SynapseProject("study", name="Example Study")
SynapseFolder("raw", name="Raw Data", parent_id=project.id)
```

Storage is `SynapseStorageLocation` and `SynapseUploadDestination`. The curation types are `SynapseSchemaOrganization`, `SynapseJsonSchema`, `SynapseSchemaBinding`, `FileBasedMetadataTask` and `RecordBasedMetadataTask` (the last two are Pulumi components made of `SynapseSchemaView`, `SynapseRecordSet` and `SynapseCurationTask` resources).
An upload task is `SynapseUploadTask`.

## Contributing

Please view our [contributing guide](CONTRIBUTING.md)
