"""Reading templates."""

from __future__ import annotations

from dataclasses import dataclass

import yaml


@dataclass(frozen=True)
class Ref:
    """A pointer to another resource in the template.

    Written ``!Ref <logical_name>`` in YAML, or ``{"Ref": "<logical_name>"}``
    in JSON, as in AWS CloudFormation. It stands for the referenced
    resource's ID (Synapse ID, team ID, schema URI or organization name).
    """

    name: str

    def __str__(self) -> str:
        return f"!Ref {self.name}"


class TemplateLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that understands ``!Ref`` and rejects duplicate keys.

    Resource names are the keys of ``resources``, so they must be unique for
    ``!Ref <name>`` to mean one thing. Plain PyYAML keeps the last of two
    duplicate keys without a word.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue  # "<<: *anchor" may override keys on purpose
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError:
                continue  # unhashable; SafeLoader reports it
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    "while reading a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}; names must be unique",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _construct_ref(loader: TemplateLoader, node: yaml.Node) -> Ref:
    if not isinstance(node, yaml.ScalarNode) or not loader.construct_scalar(node):
        raise yaml.constructor.ConstructorError(
            None,
            None,
            "!Ref takes the logical name of a resource, e.g. !Ref raw_data",
            node.start_mark,
        )
    return Ref(str(loader.construct_scalar(node)))


TemplateLoader.add_constructor("!Ref", _construct_ref)


def read_config(template_path: str) -> dict:
    """Read a YAML or JSON template.

    Args:
        template_path: Path to the template

    Returns:
        The template, with ``!Ref`` tags as :class:`Ref` objects
    """
    # JSON is valid YAML, so one loader reads both.
    with open(template_path, "r") as template_f:
        return yaml.load(template_f, Loader=TemplateLoader)
