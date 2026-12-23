"""gen-fc-lib --vendored finds Theia's runtime wherever Artheia lies."""
from click.testing import CliRunner
import pytest

from artheia.cli import main
from artheia.generators import lib_app


def _checkout(root):
    (root / "platform/runtime/include").mkdir(parents=True)
    return root


def _artheia_at(monkeypatch, root):
    monkeypatch.setattr(lib_app, "__file__", str(root / "artheia/artheia/generators/lib_app.py"))


def test_submodule_sibling_and_theia_root(tmp_path, monkeypatch):
    monkeypatch.delenv("THEIA_ROOT", raising=False)
    sub = _checkout(tmp_path / "sub")
    _artheia_at(monkeypatch, sub)
    assert lib_app._workspace_root() == sub

    beside = _checkout(tmp_path / "beside/theia")
    _artheia_at(monkeypatch, tmp_path / "beside")
    assert lib_app._workspace_root() == beside

    named = _checkout(tmp_path / "named")
    monkeypatch.setenv("THEIA_ROOT", str(named))
    assert lib_app._workspace_root() == named


def test_no_theia_is_an_error_that_says_so(tmp_path, monkeypatch):
    monkeypatch.delenv("THEIA_ROOT", raising=False)
    _artheia_at(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="THEIA_ROOT"):
        lib_app._workspace_root()

    art = tmp_path / "package.art"
    art.write_text("package system.x\nnode atomic N { tipc type=0xd0495a01 instance=0 }\n"
                   "composition C { prototype N n }\n")
    r = CliRunner().invoke(main, ["gen-fc-lib", "--vendored", str(art), "--out", str(tmp_path / "o")])
    assert r.exit_code == 2 and "THEIA_ROOT" in r.output, r.output
