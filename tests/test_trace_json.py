"""A trace record as JSON: messages inside the message, repeated fields and bytes."""
import json

import pytest

pytest.importorskip("grpc_tools")
from artheia.gen_server.probe.codec import Codec  # noqa: E402
from artheia.observer.observer import TraceRec  # noqa: E402


def test_nested_repeated_and_bytes(tmp_path, monkeypatch):
    monkeypatch.delenv("THEIA_ROOT", raising=False)
    f = tmp_path / "trj/app/app.proto"
    f.parent.mkdir(parents=True)
    f.write_text("""syntax = "proto3";
package trj_app;
message Stamp { string start = 1; uint64 revision = 2; bytes raw = 3; }
message State { Stamp stamp = 1; repeated Stamp old = 2; repeated uint32 ids = 3; string name = 4; }
""")
    codec = Codec(tmp_path)
    cls = codec.class_of("trj_app_State")
    stamp = dict(start="a1", revision=7, raw=b"\x01\xff")
    wire = cls(stamp=stamp, old=[stamp], ids=[3, 4], name="x").SerializeToString()
    msg = cls.FromString(wire)
    fields = {d.name: getattr(msg, d.name) for d in cls.DESCRIPTOR.fields}       # as decode() gives them
    rec = TraceRec(src="n", dst="", msg_type="trj_app_State", corr_id=0, ts_ns=1, payload=wire,
                   json="", content=fields, data=fields, kind="CAST_IN")
    out = json.loads(json.dumps(rec.to_dict()))
    want = {"stamp": {"start": "a1", "revision": 7, "raw": "01ff"},
            "old": [{"start": "a1", "revision": 7, "raw": "01ff"}], "ids": [3, 4], "name": "x"}
    assert out["content"] == want and out["data"] == want
