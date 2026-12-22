"""Wrong or lost wiring is reported, never dropped in silence."""
from __future__ import annotations

import pytest
from click.testing import CliRunner
from textx import TextXSemanticError

from artheia.cli import main
from artheia.model import parse_string

_MSGS = """
message Ask { uint32 q = 1 }
message Told { uint32 a = 1 }
interface clientServer Asking { operation Do(in a: Ask) returns Told }
"""
_SERVER = "node atomic Server { tipc type=0xd0495a01 instance=0 ports { server s provides Asking } }\n"
_CLIENT = "node atomic Client { tipc type=0xd0495a02 instance=0 ports { client c requires Asking } }\n"
_WIRE = """
composition SP { prototype %s srv }
composition CP { prototype Client cli }
cluster Both {
    composition SP sp
    composition CP cp
    connect %s to %s
}
"""


def _one(wire, nodes=_SERVER + _CLIENT):
    return parse_string("package system.one\n" + _MSGS + nodes + wire)


def test_cluster_connect_is_accepted():
    _one(_WIRE % ("Server", "cli.c", "srv.s"))


@pytest.mark.parametrize("src,dst,msg", [
    ("cli.nope", "srv.s", "cluster Both: prototype 'cli' has no port 'nope'"),
    ("cli.c", "srv.nope", "cluster Both: prototype 'srv' has no port 'nope'"),
    ("cli.c", "cli.c", "both ports are 'in'"),
])
def test_wrong_cluster_connect_is_an_error(src, dst, msg):
    with pytest.raises(TextXSemanticError, match=msg):
        _one(_WIRE % ("Server", src, dst))


def test_connect_to_an_inherited_port():
    derived = "node atomic Derived prototype Server { tipc type=0xd0495a03 instance=0 }\n"
    _one(_WIRE % ("Derived", "cli.c", "srv.s"), _SERVER + _CLIENT + derived)


def _run(tmp_path, monkeypatch, files, *args):
    for name, text in files.items():
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(main, list(args))
    assert r.exit_code == 0, r.output
    return r.output


def test_route_between_packages(tmp_path, monkeypatch):
    """gen-fc dropped the route when the nodes were declared in other packages."""
    _run(tmp_path, monkeypatch, {
        "system/a/package.art": "package system.a\n" + _MSGS + _SERVER,
        "system/b/package.art": "package system.b\nimport system.a.*\n" + _CLIENT,
        "system/wire/component.art": "package system.wire\nimport system.a.*\nimport system.b.*\n"
                                     + _WIRE % ("Server", "cli.c", "srv.s"),
    }, "gen-fc", "system/wire/component.art", "--out", "o", "--proto-out", "p")
    assert "0xd0495a01u" in (tmp_path / "o/CP/lib/Client_netgraph.hh").read_text()


def test_two_operations_with_one_request_type_warn(tmp_path, monkeypatch, capfd):
    two = _MSGS.replace("returns Told }", "returns Told operation Other(in a: Ask) returns Told }")
    out = _run(tmp_path, monkeypatch, {
        "system/one/component.art": "package system.one\n" + two + _SERVER + "composition SP { prototype Server srv }\n",
    }, "gen-fc", "system/one/component.art", "--out", "o", "--proto-out", "p")
    assert "operations Do, Other share the request type Ask" in out + capfd.readouterr().err


def test_two_prototypes_of_one_node_warn(tmp_path, monkeypatch):
    out = _run(tmp_path, monkeypatch, {
        "system/one/component.art": "package system.one\n" + _MSGS + _SERVER
                                    + "composition SP { prototype Server a prototype Server b }\n",
    }, "check-addresses", "system/one/component.art")
    assert "prototypes a, b of node Server share one TIPC address" in out
