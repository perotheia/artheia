"""gen-fc --library: one node as a shared library that a running process loads."""
import re

from click.testing import CliRunner

from artheia.cli import main

ART = """package system.p
message E { uint32 n }
message Q { }
message R { uint32 n }
interface senderReceiver Es { data E e }
interface clientServer Cs { operation Get(in q: Q) returns R }
node atomic V { tipc type=0xD0500002 instance=7 reporting = true
  ports { receiver es requires Es  client c requires Cs } }
node atomic L { tipc type=0xD0500001 instance=7 reporting = true
  ports { sender es provides Es  server c provides Cs } }
node runnable W { tipc type=0xD0500003 instance=7 }
composition View { prototype V v }
composition Two { prototype V v2  prototype L l2 }
composition Run { prototype W w }
composition Low { prototype L l }
cluster Applications { composition Low low }
"""


def _gen(tmp_path, monkeypatch, *args):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "package.art").write_text(ART)
    return CliRunner().invoke(main, ["gen-fc", "package.art", *args])


def test_emits_the_library_in_place_of_main(tmp_path, monkeypatch):
    r = _gen(tmp_path, monkeypatch, "--composition", "View", "--library")
    assert r.exit_code == 0, r.output
    d = tmp_path / "apps/View"
    assert not (d / "main").exists()
    src = (d / "library/library.cc").read_text()
    for f in ("theia_node_load", "theia_node_user", "theia_node_unload", "THEIA_NODE_LIBRARY_NOTE();"):
        assert f in src
    # A message can arrive as soon as the address is open: every handler is there by then.
    assert src.index("register_cast<system_p_E>") < src.index("mux->open(") < src.index("node.start()")
    # Nothing of the library links the runtime: the process has it.
    for b in d.rglob("BUILD.bazel"):
        assert not re.search(r"platform/runtime:runtime\"", b.read_text()), b
    assert "pg_leave_all" in (d / "lib/V.hh").read_text()
    assert "THEIA_CODEC_system_p_R" in (d / "lib/p_codecs.hh").read_text()   # a client's reply type


def test_a_process_is_generated_as_before(tmp_path, monkeypatch):
    r = _gen(tmp_path, monkeypatch, "--composition", "Low")
    assert r.exit_code == 0, r.output
    d = tmp_path / "apps/Low"
    assert (d / "main/main.cc").exists() and not (d / "library").exists()
    text = "".join(p.read_text() for p in d.rglob("*") if p.is_file())
    assert "node_library" not in text and "pg_leave_all" not in text and "gnu-unique" not in text


def test_the_hooks_are_written_once(tmp_path, monkeypatch):
    args = ("--composition", "View", "--library")
    _gen(tmp_path, monkeypatch, *args)
    hooks = tmp_path / "apps/View/impl/V_library.hh"
    hooks.write_text("// mine\n")
    (tmp_path / "apps/View/library/library.cc").write_text("old")
    _gen(tmp_path, monkeypatch, *args)
    assert hooks.read_text() == "// mine\n"
    assert (tmp_path / "apps/View/library/library.cc").read_text() != "old"


def test_refuses_what_cannot_be_loaded(tmp_path, monkeypatch):
    for args, why in ((("--library",), "--composition"),
                      (("--library", "--composition", "Two"), "exactly one node"),
                      (("--library", "--composition", "Run"), "node atomic")):
        r = _gen(tmp_path, monkeypatch, *args)
        assert r.exit_code == 2 and why in r.output, (args, r.output)
    assert not (tmp_path / "apps").exists()


def test_equal_names_from_two_packages(tmp_path, monkeypatch):
    """Two services may each have a `Req`: a client of both needs both codecs."""
    monkeypatch.chdir(tmp_path)
    for pkg, tipc in (("far", ""), ("near", """import system.far.*
node atomic C { tipc type=0xD0600002 instance=0  ports { client a requires If_near  client b requires If_far } }
composition App { prototype C c }""")):
        d = tmp_path / "system" / pkg
        d.mkdir(parents=True)
        imports, _, nodes = tipc.partition("\n")
        (d / "package.art").write_text(
            f"package system.{pkg}\n{imports}\nmessage Req {{ uint32 n }}\nmessage Rep {{ uint32 n }}\n"
            f"interface clientServer If_{pkg} {{ operation Get_{pkg}(in q: Req) returns Rep }}\n{nodes}\n")
    r = CliRunner().invoke(main, ["gen-fc", "system/near/package.art", "--composition", "App"])
    assert r.exit_code == 0, r.output
    text = next(tmp_path.rglob("near_codecs.hh")).read_text()
    for t in ("near_Req", "near_Rep", "far_Req", "far_Rep"):
        assert f"THEIA_DECLARE_REMOTE_CODEC(system_{t})" in text
