"""Turn a synapseformation template into a Pulumi program.

Template format::

    version: 1
    name: "My study"
    resources:
      <logical_name>:
        type: team | project | folder | acl | storage_location
              | upload_destination | schema_organization | json_schema
              | schema_binding | file_based_metadata_task
              | record_based_metadata_task | upload_task
        import: syn123        # optional: adopt an existing team/project/folder
                              # (or organization, by name)
        protect: true         # optional: refuse to delete
        depends_on: [other]   # optional: logical names to create first
        properties: {...}

One resource points at another with ``!Ref <logical_name>`` (in JSON,
``{"Ref": "<logical_name>"}``), as in AWS CloudFormation. Any plain string
is a literal: entity fields also take an existing Synapse ID (``syn123``),
``schema`` a registered schema URI, ``organization`` an existing
organization name, ``locations`` a storage location ID, and principals a
numeric principal ID or ``PUBLIC`` / ``AUTHENTICATED_USERS``.
"""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import pulumi
from synapseclient.models import ViewTypeMask

from .providers import (
    FileBasedMetadataTask,
    RecordBasedMetadataTask,
    SynapseAcl,
    SynapseFolder,
    SynapseJsonSchema,
    SynapseProject,
    SynapseSchemaBinding,
    SynapseSchemaOrganization,
    SynapseStorageLocation,
    SynapseTeam,
    SynapseUploadDestination,
    SynapseUploadTask,
    without_schema_id,
)
from .utils import Ref

ENTITY_TYPES = {"project", "folder"}
TASK_TYPES = {"file_based_metadata_task", "record_based_metadata_task"}
ADOPTABLE_TYPES = {"team", "project", "folder", "schema_organization"}
REQUIRED_PROPERTIES = {
    "team": ["name"],
    "project": ["name"],
    "folder": ["name", "parent"],
    "acl": ["resource", "grants"],
    "storage_location": ["bucket"],
    "upload_destination": ["resource", "locations"],
    "schema_organization": ["name"],
    "json_schema": ["organization", "name", "version"],
    "schema_binding": ["resource", "schema"],
    "file_based_metadata_task": ["folder", "curation_task_name", "instructions"],
    "record_based_metadata_task": [
        "folder",
        "record_set_name",
        "record_set_description",
        "curation_task_name",
        "upsert_keys",
        "instructions",
        "schema",
    ],
    "upload_task": [
        "project",
        "data_type",
        "instructions",
        "source_id",
        "data_storage_location",
        "data_folder",
        "submissions_folder",
        "report_folder",
        "sidecar_schema_id",
        "executor_id",
        "run_as_principal_id",
    ],
}
UPLOAD_TASK_OPTIONAL = {"report_schema_id", "assignee", "next_task_template"}
RESOURCE_TYPES = set(REQUIRED_PROPERTIES)
#: The properties of each type that may hold a ``!Ref`` ("[]" is any list index).
REF_PROPERTIES = {
    "folder": {"parent"},
    "acl": {"resource", "grants[].principal"},
    "upload_destination": {"resource", "locations[]"},
    "schema_organization": {"grants[].principal"},
    "json_schema": {"organization"},
    "schema_binding": {"resource", "schema"},
    "file_based_metadata_task": {"folder", "schema", "assignee"},
    "record_based_metadata_task": {"folder", "schema", "assignee"},
    "upload_task": {
        "project",
        "data_storage_location",
        "data_folder",
        "submissions_folder",
        "report_folder",
        "assignee",
        "next_task_template.assignee",
    },
}
WELL_KNOWN_PRINCIPALS = {"AUTHENTICATED_USERS": 273948, "PUBLIC": 273949}
AUTHORIZATION_MODES = {"SESSION_OWNER", "SOURCE_BENEFACTOR"}
SYNAPSE_ID = re.compile(r"^syn\d+$")
SCHEMA_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
ORG_NAME_PART = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
TEAM_NAME = re.compile(r"^[A-Za-z0-9 ._-]{3,}$")
# References before 1.0.0 were strings such as "folder.raw_data".
OLD_REFERENCE = re.compile(r"^(?P<type>[a-z_]+)\.(?P<name>[^.\s]+)$")
#: Stack output naming the Synapse a stack manages: production, staging or a URL.
ENVIRONMENT_OUTPUT = "_synapse_environment"


class TemplateError(ValueError):
    """Raised when a template is invalid."""


@dataclass
class ResourceSpec:
    logical_name: str
    type: str
    properties: dict
    import_id: Optional[str] = None
    protect: bool = False
    depends_on: list[str] = field(default_factory=list)
    # json_schema only: the schema document, loaded from ``path`` or ``schema``.
    schema_body: Optional[dict] = None


def ref_name(value: Any) -> Optional[str]:
    """The logical name ``value`` points to, if it is ``!Ref`` / ``{"Ref": ...}``."""
    if isinstance(value, Ref):
        return value.name
    if isinstance(value, dict) and set(value) == {"Ref"}:
        return str(value["Ref"])
    return None


def _ref_paths(value: Any, path: str = "") -> Iterator[str]:
    """Yield the path of every reference inside ``value``."""
    if ref_name(value) is not None:
        yield path
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _ref_paths(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _ref_paths(item, f"{path}[{i}]")


def _one_of(types: set[str]) -> str:
    names = sorted(types)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


class _References:
    """Checks the reference properties of a template against its resources."""

    def __init__(self, types: dict[str, Any]):
        self.types = types

    def target(self, value: Any, allowed: set[str], where: str) -> Optional[str]:
        """The resource a reference points to, or None for a literal."""
        name = ref_name(value)
        if name is None:
            return None
        if not name or (isinstance(value, dict) and not isinstance(value["Ref"], str)):
            raise TemplateError(f"{where}: Ref needs the name of a resource")
        if name not in self.types:
            raise TemplateError(
                f"{where}: !Ref {name} is not a resource in this template"
            )
        if self.types[name] not in allowed:
            raise TemplateError(
                f"{where}: !Ref {name} is a {self.types[name]}, not a {_one_of(allowed)}"
            )
        return name

    def reject_old_syntax(self, value: Any, where: str) -> None:
        match = OLD_REFERENCE.match(value) if isinstance(value, str) else None
        if match and match["type"] in RESOURCE_TYPES and match["name"] in self.types:
            raise TemplateError(
                f"{where}: '{value}' is a plain string, not a reference; "
                f"write !Ref {match['name']}"
            )

    def entity(self, value: Any, where: str) -> Optional[str]:
        name = self.target(value, ENTITY_TYPES, where)
        if name or (isinstance(value, str) and SYNAPSE_ID.match(value)):
            return name
        self.reject_old_syntax(value, where)
        raise TemplateError(
            f"{where}: expected !Ref <project or folder> or a Synapse ID such as "
            f"syn123, not {value!r}"
        )

    def principal(self, value: Any, where: str) -> Optional[str]:
        name = self.target(value, {"team"}, where)
        if name:
            return name
        if isinstance(value, int) and not isinstance(value, bool):
            return None
        if isinstance(value, str) and (
            value.isdigit() or value.upper() in WELL_KNOWN_PRINCIPALS
        ):
            return None
        self.reject_old_syntax(value, where)
        raise TemplateError(
            f"{where}: expected !Ref <team>, a numeric principal ID, PUBLIC or "
            f"AUTHENTICATED_USERS, not {value!r}"
        )

    def storage_location(self, value: Any, where: str) -> Optional[str]:
        name = self.target(value, {"storage_location"}, where)
        if name or (isinstance(value, int) and not isinstance(value, bool)):
            return name
        self.reject_old_syntax(value, where)
        raise TemplateError(
            f"{where}: expected !Ref <storage_location> or a storage location ID "
            f"such as 12345, not {value!r}"
        )

    def schema(self, value: Any, where: str) -> Optional[str]:
        name = self.target(value, {"json_schema"}, where)
        if name:
            return name
        if not isinstance(value, str) or not value.strip():
            raise TemplateError(
                f"{where}: expected !Ref <json_schema> or a registered schema URI"
            )
        self.reject_old_syntax(value, where)
        return None

    def organization(self, value: Any, where: str) -> Optional[str]:
        name = self.target(value, {"schema_organization"}, where)
        if name:
            return name
        self.reject_old_syntax(value, where)
        _check_org_name(value, where)
        return None

    def grants(self, grants: Any, where: str) -> list[str]:
        """Validate a list of grants and return the teams it references."""
        if not isinstance(grants, list):
            raise TemplateError(f"{where}.grants: must be a list")
        deps = []
        for i, grant in enumerate(grants):
            gwhere = f"{where}.grants[{i}]"
            if (
                not isinstance(grant, dict)
                or "principal" not in grant
                or "access_type" not in grant
            ):
                raise TemplateError(f"{gwhere}: needs principal and access_type")
            deps.append(self.principal(grant["principal"], f"{gwhere}.principal"))
        return _optional(deps)


def _check_org_name(name: Any, where: str) -> None:
    """Synapse's rules for organization names."""
    text = str(name)
    if (
        not isinstance(name, str)
        or not 6 <= len(text) <= 250
        or "sagebionetworks" in text.lower()
        or not all(ORG_NAME_PART.match(part) for part in text.split("."))
    ):
        raise TemplateError(
            f"{where}: invalid organization name '{text}'; use 6 to 250 "
            "characters in dot-separated parts that start with a letter and "
            "contain only letters and digits (and not 'sagebionetworks')"
        )


def view_type_mask(value: Any, where: str = "view_type_mask") -> int:
    """Turn ``FILE``, ``[FILE, FOLDER]`` or an integer into a view type mask."""
    if isinstance(value, bool):
        raise TemplateError(f"{where}: expected a view type name, list or integer")
    if isinstance(value, int):
        return value
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names:
        raise TemplateError(f"{where}: expected a view type name, list or integer")
    mask = 0
    for name in names:
        try:
            mask |= ViewTypeMask[str(name).upper()].value
        except KeyError:
            valid = ", ".join(m.name for m in ViewTypeMask)
            raise TemplateError(
                f"{where}: unknown view type '{name}'; expected one of {valid}"
            ) from None
    return mask


def _string_list(value: Any, where: str, allow_empty: bool = True) -> list[str]:
    if (
        not isinstance(value, list)
        or not all(isinstance(v, str) and v for v in value)
        or (not allow_empty and not value)
    ):
        qualifier = "" if allow_empty else "non-empty "
        raise TemplateError(f"{where}: must be a {qualifier}list of names")
    return value


def _check_bool(props: dict, key: str, where: str) -> None:
    if key in props and not isinstance(props[key], bool):
        raise TemplateError(f"{where}.{key}: must be true or false")


def _load_schema_body(props: dict, base_dir: Path, where: str) -> dict:
    if ("path" in props) == ("schema" in props):
        raise TemplateError(f"{where}: give exactly one of 'path' or 'schema'")
    if "schema" in props:
        body = props["schema"]
    else:
        path = Path(props["path"])
        if not path.is_absolute():
            path = base_dir / path
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise TemplateError(f"{where}: schema file '{path}' not found") from None
        except json.JSONDecodeError as error:
            raise TemplateError(
                f"{where}: schema file '{path}' is not valid JSON: {error}"
            ) from None
    if not isinstance(body, dict):
        raise TemplateError(f"{where}: the schema must be a JSON object")
    try:
        json.dumps(body)
    except TypeError:
        raise TemplateError(
            f"{where}.schema: the schema must be plain JSON; !Ref is not allowed in it"
        ) from None
    return without_schema_id(body)


def _check_task(rtype: str, props: dict, where: str) -> None:
    mode = props.get("authorization_mode")
    if mode is not None and str(mode).upper() not in AUTHORIZATION_MODES:
        raise TemplateError(
            f"{where}: authorization_mode must be one of "
            f"{', '.join(sorted(AUTHORIZATION_MODES))}"
        )
    if props.get("column_order") is not None:
        _string_list(props["column_order"], f"{where}.column_order")
    if rtype == "file_based_metadata_task":
        if "view_type_mask" in props:
            view_type_mask(props["view_type_mask"], f"{where}.view_type_mask")
    else:
        _string_list(props["upsert_keys"], f"{where}.upsert_keys", allow_empty=False)


def _check_upload_task(props: dict, where: str) -> None:
    allowed = set(REQUIRED_PROPERTIES["upload_task"]) | UPLOAD_TASK_OPTIONAL
    unknown = sorted(set(props) - allowed)
    if unknown:
        raise TemplateError(f"{where}: unknown properties {unknown}")
    run_as = props["run_as_principal_id"]
    if not isinstance(run_as, int) or isinstance(run_as, bool):
        raise TemplateError(
            f"{where}.run_as_principal_id: must be a numeric principal ID"
        )
    template = props.get("next_task_template")
    if template is None:
        return
    required = {"data_type", "executor_id"}
    keys = set(template) if isinstance(template, dict) else set()
    if not required <= keys <= required | {"assignee"}:
        raise TemplateError(
            f"{where}.next_task_template: needs data_type and executor_id, and "
            "may have assignee"
        )


def parse_template(config: dict, base_dir: Optional[Path] = None) -> list[ResourceSpec]:
    """Validate a template and return its resources in dependency order.

    ``base_dir`` is where relative ``json_schema`` paths are looked up,
    normally the template's directory.
    """
    base_dir = Path(base_dir or ".")
    resources = (config or {}).get("resources")
    if not isinstance(resources, dict) or not resources:
        raise TemplateError("template must define a non-empty 'resources' mapping")
    refs = _References(
        {
            name: body.get("type") if isinstance(body, dict) else None
            for name, body in resources.items()
        }
    )

    specs: dict[str, ResourceSpec] = {}
    for name, body in resources.items():
        where = f"resources.{name}"
        if not isinstance(body, dict):
            raise TemplateError(f"{where}: must be a mapping")
        rtype = body.get("type")
        if rtype not in RESOURCE_TYPES:
            raise TemplateError(
                f"{where}: unknown type '{rtype}'; expected one of "
                f"{', '.join(sorted(RESOURCE_TYPES))}"
            )
        props = body.get("properties") or {}
        missing = [k for k in REQUIRED_PROPERTIES[rtype] if k not in props]
        if missing:
            raise TemplateError(f"{where}: missing properties {missing}")
        _check_ref_placement(rtype, props, where)
        import_id = body.get("import")
        if import_id is not None and not isinstance(import_id, str):
            raise TemplateError(f"{where}: 'import' must be an ID or name")
        if import_id and rtype not in ADOPTABLE_TYPES:
            raise TemplateError(f"{where}: 'import' is not supported for {rtype}")
        if import_id and rtype == "schema_organization" and import_id != props["name"]:
            raise TemplateError(
                f"{where}: 'import' must be the organization name, '{props['name']}'"
            )
        spec = ResourceSpec(
            logical_name=name,
            type=rtype,
            properties=props,
            import_id=import_id,
            protect=bool(body.get("protect", False)),
        )
        if rtype == "team" and not TEAM_NAME.match(str(props["name"])):
            raise TemplateError(
                f"{where}.name: invalid team name {props['name']!r}; Synapse allows "
                "only letters, numbers, spaces, '.', '-' and '_', and at least 3 "
                "characters"
            )
        if rtype == "folder":
            spec.depends_on = _optional(
                [refs.entity(props["parent"], f"{where}.parent")]
            )
        elif rtype == "acl":
            _check_bool(props, "exclusive", where)
            deps = [refs.entity(props["resource"], f"{where}.resource")]
            spec.depends_on = _optional(deps) + refs.grants(props["grants"], where)
        elif rtype == "storage_location":
            if not isinstance(props["bucket"], str) or not props["bucket"]:
                raise TemplateError(f"{where}.bucket: must be a bucket name")
            _check_bool(props, "sts_enabled", where)
            _check_bool(props, "require_entity_authorization", where)
        elif rtype == "upload_destination":
            locations = props["locations"]
            if not isinstance(locations, list) or not locations:
                raise TemplateError(f"{where}.locations: must be a non-empty list")
            deps = [refs.entity(props["resource"], f"{where}.resource")]
            deps += [
                refs.storage_location(location, f"{where}.locations[{i}]")
                for i, location in enumerate(locations)
            ]
            spec.depends_on = _optional(deps)
        elif rtype == "schema_organization":
            _check_org_name(props["name"], f"{where}.name")
            spec.depends_on = refs.grants(props.get("grants") or [], where)
        elif rtype == "json_schema":
            if (
                not SCHEMA_VERSION.match(str(props["version"]))
                or str(props["version"]) == "0.0.0"
            ):
                raise TemplateError(
                    f"{where}: version must look like 1.0.0 (0.0.1 or higher)"
                )
            spec.schema_body = _load_schema_body(props, base_dir, where)
            org = refs.organization(props["organization"], f"{where}.organization")
            spec.depends_on = _optional([org])
        elif rtype == "schema_binding":
            spec.depends_on = _optional(
                [
                    refs.entity(props["resource"], f"{where}.resource"),
                    refs.schema(props["schema"], f"{where}.schema"),
                ]
            )
        elif rtype in TASK_TYPES:
            _check_task(rtype, props, where)
            deps = [refs.entity(props["folder"], f"{where}.folder")]
            if props.get("schema") is not None:
                deps.append(refs.schema(props["schema"], f"{where}.schema"))
            if props.get("assignee") is not None:
                deps.append(refs.principal(props["assignee"], f"{where}.assignee"))
            spec.depends_on = _optional(deps)
        elif rtype == "upload_task":
            _check_upload_task(props, where)
            project = props["project"]
            deps = [
                refs.target(project, {"project"}, f"{where}.project")
                or refs.entity(project, f"{where}.project"),
                refs.storage_location(
                    props["data_storage_location"], f"{where}.data_storage_location"
                ),
            ]
            for key in ["data_folder", "submissions_folder", "report_folder"]:
                deps.append(refs.entity(props[key], f"{where}.{key}"))
            template = props.get("next_task_template") or {}
            for key, principal in [
                ("assignee", props.get("assignee")),
                ("next_task_template.assignee", template.get("assignee")),
            ]:
                if principal is not None:
                    deps.append(refs.principal(principal, f"{where}.{key}"))
            spec.depends_on = _optional(deps)
        spec.depends_on += _explicit_depends_on(body, refs.types, where)
        specs[name] = spec

    return _topological_order(specs)


def _explicit_depends_on(body: dict, names: dict[str, Any], where: str) -> list[str]:
    """The resources listed in a resource's ``depends_on``."""
    if "depends_on" not in body:
        return []
    deps = _string_list(body["depends_on"], f"{where}.depends_on")
    for dep in deps:
        if dep not in names:
            raise TemplateError(
                f"{where}.depends_on: {dep} is not a resource in this template"
            )
    return deps


def _check_ref_placement(rtype: str, props: dict, where: str) -> None:
    """Allow ``!Ref`` only in properties that point at another resource."""
    allowed = REF_PROPERTIES.get(rtype, set())
    for key, value in props.items():
        if rtype == "json_schema" and key == "schema":
            continue  # the schema document itself; checked when it is loaded
        for path in _ref_paths(value, str(key)):
            if re.sub(r"\[\d+\]", "[]", path) not in allowed:
                fields = ", ".join(sorted(allowed)) or "no properties"
                raise TemplateError(
                    f"{where}.{path}: a {rtype} can only use !Ref in {fields}"
                )


def _optional(names: list[Optional[str]]) -> list[str]:
    return [n for n in names if n]


def _topological_order(specs: dict[str, ResourceSpec]) -> list[ResourceSpec]:
    in_degree = {name: 0 for name in specs}
    children: dict[str, list[str]] = {name: [] for name in specs}
    for spec in specs.values():
        for dep in set(spec.depends_on):
            children[dep].append(spec.logical_name)
            in_degree[spec.logical_name] += 1
    queue = deque(name for name in specs if in_degree[name] == 0)
    order = []
    while queue:
        name = queue.popleft()
        order.append(specs[name])
        for child in children[name]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)
    if len(order) != len(specs):
        cycle = sorted(n for n, d in in_degree.items() if d > 0)
        raise TemplateError(f"dependency cycle between resources: {cycle}")
    return order


def build_program(
    config: dict,
    base_dir: Optional[Path] = None,
    environment: str = "production",
) -> Callable[[], dict[str, pulumi.Resource]]:
    """Return a Pulumi program function for the template.

    ``environment`` (``production``, ``staging`` or an endpoint URL) is saved
    as a stack output so the CLI can refuse to point a stack at another
    Synapse.
    """
    specs = parse_template(config, base_dir)

    def program() -> dict[str, pulumi.Resource]:
        created: dict[str, pulumi.Resource] = {}
        pulumi.export(ENVIRONMENT_OUTPUT, environment)

        def pointer(value: Any) -> Optional[pulumi.Input[str]]:
            """The ID a reference stands for, or the literal value."""
            if value is None:
                return None
            name = ref_name(value)
            return created[name].id if name else str(value)

        def principal_id(principal: Any) -> pulumi.Input[int]:
            name = ref_name(principal)
            if name:
                return created[name].id.apply(int)
            if str(principal).upper() in WELL_KNOWN_PRINCIPALS:
                return WELL_KNOWN_PRINCIPALS[str(principal).upper()]
            return int(principal)

        def grants(raw: list[dict]) -> list[dict]:
            return [
                {
                    "principal_id": principal_id(g["principal"]),
                    "access_type": list(g["access_type"]),
                }
                for g in raw or []
            ]

        def location_id(location: Any) -> pulumi.Input[int]:
            name = ref_name(location)
            return created[name].id.apply(int) if name else int(location)

        def assignee(principal: Any) -> Optional[pulumi.Input[str]]:
            if principal is None:
                return None
            return pulumi.Output.from_input(principal_id(principal)).apply(str)

        def authorization_mode(props: dict) -> Optional[str]:
            mode = props.get("authorization_mode")
            return str(mode).upper() if mode is not None else None

        for spec in specs:
            props = spec.properties
            logical = spec.logical_name
            opts = pulumi.ResourceOptions(
                protect=spec.protect,
                depends_on=[created[name] for name in spec.depends_on],
            )
            if spec.type == "team":
                resource = SynapseTeam(
                    logical,
                    name=props["name"],
                    description=props.get("description"),
                    can_public_join=bool(props.get("can_public_join", False)),
                    adopt_id=spec.import_id,
                    opts=opts,
                )
            elif spec.type == "project":
                resource = SynapseProject(
                    logical,
                    name=props["name"],
                    description=props.get("description"),
                    adopt_id=spec.import_id,
                    opts=opts,
                )
            elif spec.type == "folder":
                resource = SynapseFolder(
                    logical,
                    name=props["name"],
                    parent_id=pointer(props["parent"]),
                    description=props.get("description"),
                    adopt_id=spec.import_id,
                    opts=opts,
                )
            elif spec.type == "acl":
                resource = SynapseAcl(
                    logical,
                    entity_id=pointer(props["resource"]),
                    grants=grants(props["grants"]),
                    exclusive=bool(props.get("exclusive", False)),
                    opts=opts,
                )
            elif spec.type == "storage_location":
                resource = SynapseStorageLocation(
                    logical,
                    bucket=props["bucket"],
                    base_key=props.get("base_key"),
                    sts_enabled=bool(props.get("sts_enabled", False)),
                    require_entity_authorization=bool(
                        props.get("require_entity_authorization", False)
                    ),
                    opts=opts,
                )
            elif spec.type == "upload_destination":
                resource = SynapseUploadDestination(
                    logical,
                    entity_id=pointer(props["resource"]),
                    locations=[location_id(v) for v in props["locations"]],
                    opts=opts,
                )
            elif spec.type == "schema_organization":
                resource = SynapseSchemaOrganization(
                    logical,
                    name=props["name"],
                    grants=grants(props.get("grants")),
                    adopt=bool(spec.import_id),
                    opts=opts,
                )
            elif spec.type == "json_schema":
                resource = SynapseJsonSchema(
                    logical,
                    organization=pointer(props["organization"]),
                    name=props["name"],
                    version=str(props["version"]),
                    body=spec.schema_body,
                    opts=opts,
                )
            elif spec.type == "schema_binding":
                resource = SynapseSchemaBinding(
                    logical,
                    entity_id=pointer(props["resource"]),
                    schema_uri=pointer(props["schema"]),
                    enable_derived_annotations=bool(
                        props.get("enable_derived_annotations", False)
                    ),
                    opts=opts,
                )
            elif spec.type == "file_based_metadata_task":
                resource = FileBasedMetadataTask(
                    logical,
                    folder_id=pointer(props["folder"]),
                    curation_task_name=props["curation_task_name"],
                    instructions=props["instructions"],
                    schema_uri=pointer(props.get("schema")),
                    enable_derived_annotations=bool(
                        props.get("enable_derived_annotations", False)
                    ),
                    entity_view_name=props.get("entity_view_name", "JSON Schema view"),
                    view_type_mask=view_type_mask(props.get("view_type_mask", "FILE")),
                    column_order=props.get("column_order"),
                    assignee_principal_id=assignee(props.get("assignee")),
                    authorization_mode=authorization_mode(props),
                    opts=opts,
                )
            elif spec.type == "upload_task":
                template = props.get("next_task_template")
                next_task = None
                if template:
                    next_task = {
                        "data_type": template["data_type"],
                        "executor_id": template["executor_id"],
                        "assignee_principal_id": assignee(template.get("assignee")),
                    }
                resource = SynapseUploadTask(
                    logical,
                    project_id=pointer(props["project"]),
                    data_type=props["data_type"],
                    instructions=props["instructions"],
                    source_id=props["source_id"],
                    data_storage_location_id=location_id(
                        props["data_storage_location"]
                    ),
                    data_folder_id=pointer(props["data_folder"]),
                    submissions_folder_id=pointer(props["submissions_folder"]),
                    report_folder_id=pointer(props["report_folder"]),
                    sidecar_schema_id=props["sidecar_schema_id"],
                    report_schema_id=props.get("report_schema_id"),
                    executor_id=props["executor_id"],
                    run_as_principal_id=props["run_as_principal_id"],
                    assignee_principal_id=assignee(props.get("assignee")),
                    next_task_template=next_task,
                    opts=opts,
                )
            else:
                resource = RecordBasedMetadataTask(
                    logical,
                    folder_id=pointer(props["folder"]),
                    record_set_name=props["record_set_name"],
                    record_set_description=props["record_set_description"],
                    curation_task_name=props["curation_task_name"],
                    upsert_keys=list(props["upsert_keys"]),
                    instructions=props["instructions"],
                    schema_uri=pointer(props["schema"]),
                    bind_schema_to_record_set=bool(
                        props.get("bind_schema_to_record_set", True)
                    ),
                    enable_derived_annotations=bool(
                        props.get("enable_derived_annotations", False)
                    ),
                    assignee_principal_id=assignee(props.get("assignee")),
                    authorization_mode=authorization_mode(props),
                    column_order=props.get("column_order"),
                    opts=opts,
                )
            created[logical] = resource
            if isinstance(resource, pulumi.ComponentResource):
                pulumi.export(logical, resource.outputs)
            else:
                pulumi.export(logical, resource.id)
        return created

    return program
