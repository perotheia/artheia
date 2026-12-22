"""artheia gen-go: what it writes, what it refuses, and that the result compiles."""
import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from artheia.generators.go_app import _camel, _fields, _limits, generate_go

ART = """package system.demo
message Note {{ uint32 seq string text [max_size:16] }}
message Tick {{ uint32 seq }}
message Ask {{ uint32 seq }}
message Empty {{ }}
interface senderReceiver Notes {{ data Note n }}
interface senderReceiver Ticks {{ data Tick t }}
interface clientServer Ctl {{ operation Status(in p: Empty) returns Tick }}
interface clientServer Query {{ operation Lookup(in q: Ask) returns Note }}
node atomic Src {{ tipc type=0xD0010011 instance=0 ports {{
  receiver in requires Notes receiver tick requires Ticks conflate
  server ctl provides Ctl client q requires Query {src} }} }}
node atomic Dst {{ tipc type=0xD0010012 instance=0 reporting = false config Tick ports {{ sender out provides Notes server q provides Query }} }}
node runnable Pump {{ tipc type=0xD0010013 instance=0 ports {{ sender tick provides Ticks }} }}
composition SrcP {{ prototype Src src prototype Pump pump }}
composition DstP {{ prototype Dst dst }}
cluster Applications {{
  composition SrcP srcp
  composition DstP dstp
  connect src.q to dst.q
}}
"""


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "go.mod").write_text("module demo\n\ngo 1.26.0\n")
    (tmp_path / "MODULE.bazel").write_text('module(name = "demo")\n')

    def gen(src="", **kw):
        art = tmp_path / "system/demo/package.art"
        art.parent.mkdir(parents=True, exist_ok=True)
        art.write_text(ART.format(src=src))
        return generate_go(art, tmp_path / "apps", proto_out=tmp_path / "proto", **kw)
    gen.root = tmp_path
    return gen


PROTOC = shutil.which("protoc") or importlib.util.find_spec("grpc_tools")
needs_go = pytest.mark.skipif(not (shutil.which("go") and PROTOC), reason="needs go and protoc")


def _files(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


@needs_go
def test_generates_the_same_again_and_keeps_impl(ws):
    ws()
    first = _files(ws.root / "apps")
    assert {f for f in first if f.startswith("SrcP")} == {
        "SrcP/lib/src.go", "SrcP/lib/pump.go", "SrcP/lib/BUILD.bazel",
        "SrcP/impl/src.go", "SrcP/impl/pump.go", "SrcP/impl/BUILD.bazel",
        "SrcP/main/main.go", "SrcP/main/BUILD.bazel"}
    lib = first["SrcP/lib/src.go"]
    for want in ("theia.OnCast(n.Node, h.OnNote)", "theia.OnLatest(n.Node, h.OnTick)",
                 "HandleStatus(req *demopb.Empty) (*demopb.Tick, error)",
                 "CallLookup(ctx context.Context, req *demopb.Ask) (*demopb.Note, error)",
                 'theia.Peer("dst", theia.Addr{Type: 0xD0010012, Instance: 0})'):
        assert want in lib
    dst = first["DstP/lib/dst.go"]
    assert "n.Silent = true" in dst and "n.Silent" not in lib
    assert "OnConfigUpdated(m *runtimepb.ConfigUpdated)" in dst
    assert '"system_demo.Note.text": {Size: 15}' in first["msgs/system/demo/limits.go"]
    assert '"//apps/SrcP/impl"' in first["SrcP/main/BUILD.bazel"]
    assert 'name = "demo"' in first["SrcP/main/BUILD.bazel"]

    mine = ws.root / "apps/SrcP/impl/src.go"
    mine.write_text("package impl // mine\n")
    ws()
    assert mine.read_text() == "package impl // mine\n"
    ws(force=True)
    assert _files(ws.root / "apps") == first


@needs_go
def test_one_composition_only(ws):
    ws(composition="DstP")
    assert not (ws.root / "apps/SrcP").exists() and (ws.root / "apps/DstP/main/main.go").is_file()


@needs_go
def test_the_result_compiles(ws):
    runtime = next((p / "go" for p in Path(__file__).resolve().parents
                    if (p / "go/msgs/platform_runtime").is_dir()), None)
    if runtime is None:
        pytest.skip("no theia checkout with the Go runtime around this artheia")
    ws()
    (ws.root / "go.mod").write_text(
        "module demo\n\ngo 1.26.0\n\nrequire (\n\tgithub.com/perotheia/theia/go v0.0.0\n"
        "\tgoogle.golang.org/protobuf v1.36.12\n\tgolang.org/x/sys v0.50.0\n)\n\n"
        f"replace github.com/perotheia/theia/go => {runtime}\n")
    shutil.copy(runtime / "go.sum", ws.root / "go.sum")
    r = subprocess.run(["go", "vet", "-mod=mod", "./..."], cwd=ws.root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("src, why", [
    ("receiver again requires Notes", "Note comes in on two ports, in and again"),
])
def test_refuses_what_the_wire_cannot_tell_apart(ws, src, why):
    with pytest.raises(ValueError, match=re.escape(why)):
        ws(src=src)


def test_needs_a_go_module(ws):
    (ws.root / "go.mod").unlink()
    with pytest.raises(ValueError, match="go mod init"):
        ws()


def test_unknown_composition(ws):
    with pytest.raises(ValueError):
        ws(composition="Nope")


def test_names_as_protoc_gen_go_writes_them():
    assert [_camel(s) for s in ("Note", "EML_01", "my_msg", "_x", "A_b", "PgMember")] == \
        ["Note", "EML_01", "MyMsg", "XX", "AB", "PgMember"]


def test_limits_follow_nanopb(tmp_path):
    p = tmp_path / "x.proto"
    p.write_text('syntax = "proto3";\npackage a_b;\n'
                 "message M { string s = 1; bytes b = 2; repeated uint32 r = 3; repeated string t = 4; // string no = 9;\n"
                 "}\nmessage N { repeated M m = 1; string l = 2; }\n")
    (tmp_path / "x.options").write_text(
        "# c\na_b.M.s max_size:16\na_b.M.b max_size:16\na_b.M.r max_count:4 \n"
        "a_b.M.t max_size:8 max_count:2\na_b.N.m max_count:0\na_b.N.l max_length:5\n")
    assert _fields(p.read_text())["a_b.N.m"] == "M"
    assert _limits(p) == {"a_b.M.s": (15, 0), "a_b.M.b": (16, 0), "a_b.M.r": (0, 4),
                          "a_b.M.t": (7, 2), "a_b.N.m": (0, -1), "a_b.N.l": (5, 0)}
