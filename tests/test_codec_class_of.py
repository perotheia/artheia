"""Codec.class_of: a traced message is found by its wire name alone, also in a package
whose name has an underscore and in one that came after the codec was made."""
import pytest

pytest.importorskip("grpc_tools")
from artheia.gen_server.probe.codec import Codec  # noqa: E402


def put(root, path, text):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('syntax = "proto3";\n' + text)


@pytest.fixture
def codec(tmp_path, monkeypatch):
    monkeypatch.setenv("THEIA_PROTO_PATH", f"{tmp_path/'second'}:{tmp_path/'later'}")
    monkeypatch.delenv("THEIA_ROOT", raising=False)
    put(tmp_path / "first", "cot/app/app.proto", "package cot_app;\nmessage My_Reply { uint32 n = 1; }\n")
    put(tmp_path / "second", "cot/app_radio/app_radio.proto",
        'package cot_app_radio;\nimport "cot/app/app.proto";\n'
        "message Station { string name = 1; cot_app.My_Reply last = 2; }\n")
    return Codec(tmp_path / "first")


def test_found_by_the_package_line(codec):
    station = codec.class_of("cot_app_radio_Station")
    assert station(name="FIP").name == "FIP"
    assert [f.name for f in station.DESCRIPTOR.fields] == ["name", "last"]
    assert codec.class_of("cot_app_My_Reply")(n=7).n == 7
    assert codec.class_of("cot_app_radio_Nothing") is None


def test_a_package_that_came_later(codec, tmp_path, monkeypatch):
    assert codec.class_of("cot_late_one_Event") is None
    put(tmp_path / "later", "cot/late_one/late_one.proto", "package cot_late_one;\nmessage Event { bool up = 1; }\n")
    assert codec.class_of("cot_late_one_Event") is None     # not read again within the second
    codec._indexed_at -= 1.0
    assert codec.class_of("cot_late_one_Event")(up=True).up
