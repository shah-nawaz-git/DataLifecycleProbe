from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import make_contract, write_contract

from data_lifecycle_probe.config.loader import load_contract
from data_lifecycle_probe.errors import ContractError


def test_loader_rejects_top_level_version_duplicates_and_non_mapping(tmp_path: Path) -> None:
    path = write_contract(tmp_path, make_contract())
    data = yaml.safe_load(path.read_text())
    data["unknown"] = True
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ContractError, match="unknown"):
        load_contract(path)
    data = yaml.safe_load(path.read_text())
    data.pop("unknown", None)
    data["version"] = 2
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ContractError, match="version"):
        load_contract(path)
    data = yaml.safe_load(path.read_text())
    data["version"] = 1
    data["steps"].append(data["steps"][0])
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ContractError, match="duplicate"):
        load_contract(path)
    path.write_text("- a\n")
    with pytest.raises(ContractError, match="mapping"):
        load_contract(path)
    path.write_text("not: [valid\n")
    with pytest.raises(ContractError, match="invalid YAML"):
        load_contract(path)


@pytest.mark.parametrize("capture", ["Bad", "a-b", "run_id"])
def test_loader_capture_names_and_step_id_placeholders(tmp_path: Path, capture: str) -> None:
    data = make_contract()
    data["variables"] = {"taken": "x"}
    data["steps"][0]["capture"] = {capture: "value"}
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError):
        load_contract(path)
    data = make_contract(
        steps=[
            {
                "id": "first",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost/{{ later }}"},
                "expect_status": 200,
            },
            {
                "id": "later",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
                "capture": {"later": "id"},
            },
        ]
    )
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError, match="later"):
        load_contract(path)
    data["steps"][0]["request"]["url"] = "http://localhost/{{ first }}"
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError, match="first"):
        load_contract(path)


def test_capture_collisions_with_declared_and_builtins(tmp_path: Path) -> None:
    for name in ("taken", "run_id"):
        data = make_contract()
        data["variables"] = {"taken": "x"}
        data["steps"][0]["capture"] = {name: "value"}
        with pytest.raises(ContractError, match="collides"):
            load_contract(write_contract(tmp_path, data))


def test_loader_environment_variable_and_nested_placeholder_validation(tmp_path: Path) -> None:
    data = make_contract()
    data["variables"] = {"bad": "${lower}", "nested": "{{ other }}"}
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError):
        load_contract(path)
    data["variables"] = {}
    data["steps"][0]["request"]["url"] = "http://localhost/${lower}"
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError):
        load_contract(path)


@pytest.mark.parametrize("entry", ["*.local", "host/path", "host:99999"])
def test_loader_allowed_host_syntax(tmp_path: Path, entry: str) -> None:
    data = make_contract()
    data["safety"]["allowed_hosts"] = [entry]
    with pytest.raises(ContractError):
        load_contract(write_contract(tmp_path, data))


def test_loader_multipart_paths_and_contract_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = make_contract()
    data["steps"][0]["request"]["multipart"] = {"file": str(tmp_path / "file.txt")}
    path = write_contract(tmp_path, data)
    with pytest.raises(ContractError, match="absolute"):
        load_contract(path)
    data["steps"][0]["request"]["multipart"] = {"file": "missing.txt"}
    with pytest.raises(ContractError, match="exist"):
        load_contract(write_contract(tmp_path, data))
    fixture = tmp_path / "file.txt"
    fixture.write_bytes(b"123")
    data["steps"][0]["request"]["multipart"] = {"file": "file.txt"}
    monkeypatch.setattr("data_lifecycle_probe.config.loader.MULTIPART_MAX_BYTES", 2)
    with pytest.raises(ContractError, match="10 MiB"):
        load_contract(write_contract(tmp_path, data))
    huge = tmp_path / "huge.yml"
    huge.write_text("#" + ("x" * (1024 * 1024)) + "\n")
    with pytest.raises(ContractError, match="1 MiB"):
        load_contract(huge)


def test_loader_json_body_alias_and_query_validation(tmp_path: Path) -> None:
    data = make_contract()
    data["steps"][0]["request"]["json_body"] = {"x": 1}
    with pytest.raises(ContractError, match="json_body"):
        load_contract(write_contract(tmp_path, data))
    data = make_contract()
    data["steps"][0]["request"]["methd"] = "GET"
    with pytest.raises(ContractError, match="request.methd"):
        load_contract(write_contract(tmp_path, data))
    data = make_contract()
    data["steps"][0] = {
        "id": "query",
        "type": "postgres_assert",
        "connection": "postgresql://localhost/db",
        "query": "UPDATE users SET x=1",
        "expect": {"path": "0.x", "equals": 1},
    }
    with pytest.raises(ContractError):
        load_contract(write_contract(tmp_path, data))
