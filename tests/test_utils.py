"""Test utility functions"""

import json
from unittest import mock

import pytest
import yaml

from synapseformation import utils


def test_read_config_yaml():
    """Test reading in yaml configuration"""
    test_yaml = "Test:\n  name: foo\n  test: bar"
    expected = {"Test": {"name": "foo", "test": "bar"}}
    mock_open = mock.mock_open(read_data=test_yaml)
    with mock.patch("builtins.open", mock_open):
        yaml_dict = utils.read_config("file")
        assert yaml_dict == expected


def test_read_config_json():
    """Test JSON config can be read with yaml.safe_load"""
    expected = {"Test": {"name": "foo", "test": "bar"}}
    mock_open = mock.mock_open(read_data=json.dumps(expected))
    with mock.patch("builtins.open", mock_open):
        json_dict = utils.read_config("file")
        assert json_dict == expected


def read_text(tmp_path, text, suffix=".yaml"):
    path = tmp_path / f"template{suffix}"
    path.write_text(text)
    return utils.read_config(str(path))


def test_ref_tag(tmp_path):
    config = read_text(
        tmp_path, "parent: !Ref raw_data\nflow: {parent: !Ref imaging}\n"
    )
    assert config == {
        "parent": utils.Ref("raw_data"),
        "flow": {"parent": utils.Ref("imaging")},
    }
    assert str(config["parent"]) == "!Ref raw_data"


def test_ref_tag_needs_a_name(tmp_path):
    with pytest.raises(yaml.YAMLError, match="logical name"):
        read_text(tmp_path, "parent: !Ref {name: x}\n")
    with pytest.raises(yaml.YAMLError, match="logical name"):
        read_text(tmp_path, "parent: !Ref\n")


def test_duplicate_keys_are_rejected(tmp_path):
    with pytest.raises(yaml.YAMLError, match="duplicate key 'raw_data'"):
        read_text(
            tmp_path,
            "resources:\n  raw_data: {type: folder}\n  raw_data: {type: team}\n",
        )
    with pytest.raises(yaml.YAMLError, match="duplicate key 'a'"):
        read_text(tmp_path, '{"resources": {"a": {}, "a": {}}}', suffix=".json")


def test_merge_keys_can_override(tmp_path):
    config = read_text(
        tmp_path,
        "base: &base {type: folder, name: A}\nother:\n  <<: *base\n  name: B\n",
    )
    assert config["other"] == {"type": "folder", "name": "B"}
