"""The cameras spec (#1261), agreed before its handlers: its paths are not in openapi.yaml (the served contract is exactly
its routes) until they are served, so this file holds the path files and their examples together."""
from __future__ import annotations

import re
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from tests import openapi_spec as oas

V1 = Path(oas.__file__).resolve().parents[1] / "api" / "openapi" / "v1"
PENDING = {
    "/api/v1/cameras/{id}/still": "camera-still",
    "/api/v1/cameras/{id}/live": "camera-live",
    "/api/v1/video/{ticket}/{name}": "video-file",
}


def load(path: Path):
    return yaml.safe_load(path.read_text())


def schema(name: str) -> dict:
    """A schema file with its $refs to sibling schema files put in."""
    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(load(V1 / "schemas" / Path(node["$ref"]).name))
            return {k: walk(v) for k, v in node.items()}
        return [walk(v) for v in node] if isinstance(node, list) else node
    return walk(load(V1 / "schemas" / f"{name}.yaml"))


def errors(name: str, obj) -> list[str]:
    return [e.message for e in Draft202012Validator(schema(name)).iter_errors(obj)]


def test_the_pending_paths_are_read_only_and_their_refs_exist():
    served = load(V1 / "openapi.yaml")["paths"]
    for path, stem in PENDING.items():
        assert path not in served, f"{path} is served: take it out of PENDING"
        item = load(V1 / "paths" / f"{stem}.yaml")
        assert list(item) == ["get"]                                       # the app may only read
        for ref in re.findall(r"\$ref: (\S+)", (V1 / "paths" / f"{stem}.yaml").read_text()):
            assert (V1 / "paths" / ref).resolve().is_file(), ref
        for name in re.findall(r"{(\w+)}", path):
            assert any(p.get("name") == name for p in item["get"]["parameters"]), (path, name)


def test_the_examples_conform_and_link_only_to_the_specified_paths():
    near, live = load(V1 / "examples" / "CamerasNear.yaml"), load(V1 / "examples" / "CameraLive.yaml")
    assert not errors("CamerasNear", near) and not errors("CameraLive", live)
    links = [c[k] for c in near["items"] for k in ("still", "live") if c[k]] + [live["url"]]
    shapes = [re.compile("^" + re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(p)) + "$") for p in PENDING]
    for link in links:
        assert link.startswith("/api/v1/") and any(s.match(link) for s in shapes), link      # a path on the hub


def test_every_part_of_a_camera_is_required_and_a_down_one_has_no_state_to_say():
    near = load(V1 / "examples" / "CamerasNear.yaml")
    cam = near["items"][0]
    for key in cam:
        assert errors("CameraNear", {k: v for k, v in cam.items() if k != key}), key
    assert errors("CameraNear", {**cam, "state": "offline"})
    assert errors("CamerasNear", {**near, "items": [cam] * 5})
