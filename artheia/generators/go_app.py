"""`artheia gen-go`: a Go process from an .art, on the Go runtime (theia/go).

The Go twin of `gen-fc`, from the same model view. Per composition (= one process):

  <out>/<Comp>/lib/     one file per node: the handler interface, what the node may
                        send, its peers. Regenerated.
  <out>/<Comp>/impl/    one file per node: its state and handlers. Written once.
  <out>/<Comp>/main/    main.go. Regenerated.
  <out>/msgs/…          the message packages (protoc-gen-go), with the fixed sizes of
                        the C++ structs, so that a value a C++ node cannot decode is an
                        error at the sender. Regenerated.

Messages of framework packages (system.supervisor, system.services.*) are not
generated again: they come with the runtime module.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

RUNTIME = "github.com/perotheia/theia/go"
# protoc's Go plugin; the runtime's go.mod requires the same protobuf version.
PROTOC_GEN_GO = "google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.12"


# ---- messages ----------------------------------------------------------------

_IMPORT = re.compile(r'^import (?:public )?"([^"]+)";', re.M)
_FIELD = re.compile(r"^\s*(repeated\s+)?([\w.]+)\s+(\w+)\s*=\s*\d+\s*(?:\[[^\]]*\])?;")
_PACKAGE = re.compile(r"^package\s+([\w.]+);", re.M)


def _fields(proto: str) -> dict[str, str]:
    """"<package>.<Message>.<field>" → its type, for the flat protos Artheia writes."""
    m = _PACKAGE.search(proto)
    package, out, message = m.group(1) if m else "", {}, None
    # `message X { T a = 1; T b = 2; }` on one line is split first.
    text = re.sub(r"//[^\n]*", "", proto)
    for line in re.sub(r"([{;}])", r"\1\n", text).splitlines():
        if m := re.match(r"\s*message\s+(\w+)\s*{", line):
            message = m.group(1)
        elif re.match(r"\s*}", line) or re.match(r"\s*enum\b", line):
            message = None
        elif message and (m := _FIELD.match(line)):
            out[f"{package}.{message}.{m.group(3)}"] = m.group(2)
    return out


def _limits(proto: Path) -> dict[str, tuple[int, int]]:
    """field → (size, count) from the nanopb .options beside the .proto; 0 = no limit,
    -1 = nothing allowed."""
    options = proto.with_suffix(".options")
    if not options.is_file():
        return {}
    types, out = _fields(proto.read_text()), {}
    for line in options.read_text().splitlines():
        name, _, opts = line.split("#")[0].strip().partition(" ")
        kind = types.get(name)
        kv = dict(re.findall(r"(max_\w+):(\d+)", opts))
        if kind is None or not kv:
            continue
        size = count = 0
        if "max_size" in kv and kind in ("string", "bytes"):
            size = int(kv["max_size"]) - (kind == "string") or -1    # a string's NUL
        elif "max_length" in kv and kind == "string":
            size = int(kv["max_length"]) or -1
        if "max_count" in kv:
            count = int(kv["max_count"]) or -1
        if size or count:
            out[name] = (size, count)
    return out


def _protoc() -> list[str]:
    if exe := shutil.which("protoc"):
        return [exe]
    try:
        import grpc_tools.protoc  # noqa: F401
    except ImportError:
        raise ValueError("gen-go needs protoc: install it, or pip install 'artheia[probe]'")
    return [sys.executable, "-m", "grpc_tools.protoc"]


def _run(cmd: list[str], env: dict | None = None) -> None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        raise ValueError(f"gen-go needs `{cmd[0]}` on PATH")
    if r.returncode:
        raise ValueError(f"{' '.join(cmd[:3])} … failed:\n{r.stderr.strip()}")


def generate_messages(proto_root: Path, protos: Iterable[str], out_dir: Path,
                      import_base: str, extern: dict[str, str] | None = None,
                      include: Iterable[Path] = ()) -> list[str]:
    """protoc-gen-go over `protos` (paths relative to proto_root), one Go package per
    file at <out_dir>/<dir of the proto>. `extern` maps the other protos they import to
    Go packages."""
    protos = sorted(set(protos))
    if not protos:
        return []
    go_package = {p: _go_path(import_base, Path(p).parent.as_posix()) for p in protos}
    wrote: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        _run(["go", "install", PROTOC_GEN_GO],
             env={**os.environ, "GOBIN": tmp, "GOFLAGS": "-mod=mod"})
        cmd = _protoc() + [f"--plugin=protoc-gen-go={tmp}/protoc-gen-go",
                           "-I", str(proto_root), *(f"-I{i}" for i in include),
                           f"--go_out={tmp}/out", f"--go_opt=module={import_base}"]
        cmd += [f"--go_opt=M{p}={g}" for p, g in {**(extern or {}), **go_package}.items()]
        (Path(tmp) / "out").mkdir()
        _run(cmd + protos)
        for p in protos:
            rel = Path(p).with_suffix(".pb.go")
            text = (Path(tmp) / "out" / rel.parent / rel.name).read_text()
            # The protoc version would make the output depend on the machine.
            text = re.sub(r"^// (?:- |\t)protoc +.*\n", "", text, flags=re.M)
            wrote.append(_put(out_dir / rel, text))
            lim = _limits(proto_root / p)
            f = out_dir / rel.parent / "limits.go"
            if lim:
                rows = "".join(
                    f'\t\t"{k}": {{{", ".join(s for s in (f"Size: {v[0]}" if v[0] else "", f"Count: {v[1]}" if v[1] else "") if s)}}},\n'
                    for k, v in sorted(lim.items()))
                wrote.append(_put(f, _gofmt(
                    f"// Code generated by artheia gen-go from {Path(p).with_suffix('.options').name}. DO NOT EDIT.\n\n"
                    f"package {_ident((rel.parent.name or import_base.rsplit('/', 1)[-1]))}\n\nimport \"{RUNTIME}/limits\"\n\n"
                    f"func init() {{\n\tlimits.Set(map[string]limits.Field{{\n{rows}\t}})\n}}\n")))
            elif f.exists():
                f.unlink()
    return wrote


def _imports_of(proto: Path) -> list[str]:
    return _IMPORT.findall(proto.read_text())


def _ident(s: str) -> str:
    return re.sub(r"\W", "_", s)


def _go_path(base: str, sub: str) -> str:
    return base if sub in ("", ".") else f"{base}/{sub}"


def _camel(s: str) -> str:
    """protoc-gen-go's GoCamelCase, for message names."""
    out, i = "", 0
    while i < len(s):
        c = s[i]
        if c == "_" and i == 0:
            out += "X"
        elif c == "_" and i + 1 < len(s) and s[i + 1].islower():
            pass
        elif c.isdigit():
            out += c
        else:
            out += c.upper()
            while i + 1 < len(s) and s[i + 1].islower():
                i += 1
                out += s[i]
        i += 1
    return out


def _gofmt(src: str) -> str:
    try:
        r = subprocess.run(["gofmt"], input=src, capture_output=True, text=True)
    except FileNotFoundError:
        raise ValueError("gen-go needs the Go toolchain (gofmt) on PATH")
    if r.returncode:
        raise ValueError(f"gen-go produced Go that does not parse: {r.stderr}\n{src}")
    return r.stdout


def _put(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


# ---- the process -------------------------------------------------------------

def _go_module(out_dir: Path) -> tuple[str, Path]:
    d = out_dir.resolve()
    for cand in (d, *d.parents):
        if (cand / "go.mod").is_file():
            m = re.search(r"^module\s+(\S+)", (cand / "go.mod").read_text(), re.M)
            if m:
                return m.group(1), cand
    raise ValueError(f"no go.mod above {out_dir}: run `go mod init <module>` in the "
                     f"workspace and `go get {RUNTIME}` first")


def _framework_protos() -> Optional[Path]:
    root = os.environ.get("THEIA_ROOT")
    if root and (Path(root) / "platform/proto").is_dir():
        return Path(root) / "platform/proto"
    for p in (Path.cwd(), *Path.cwd().parents):
        if (p / "platform/proto/system/supervisor").is_dir():
            return p / "platform/proto"
    return None


def _check(nv) -> None:
    """What the Go runtime does not have, and what the wire cannot tell apart."""
    def no(why: str):
        raise ValueError(f"node {nv.name}: {why}")
    if nv.statem is not None:
        no("state machines are not in the Go runtime yet")
    if nv.prebuilt:
        no("`node prebuilt` wraps a foreign binary; keep it in a C++ process")
    if nv.requires_rds:
        no("requires_rds (shared memory) is C++ only")
    if nv.imported:
        no("nodes of imported packages are not supported yet; declare it in this .art")
    ports: dict[str, str] = {}
    for p in nv.ports:
        for d in p.data if p.kind == "receiver" else []:
            if ports.setdefault(d.msg, p.name) != p.name:
                no(f"{d.msg} comes in on two ports, {ports[d.msg]} and {p.name}; a frame "
                   f"carries its type only, so give one of them a type of its own")
    reqs: dict[str, tuple] = {}
    for op in nv.unique_handler_ops():
        if op.rep_msg is None:
            no(f"operation {op.name} has no reply type")
        if reqs.setdefault(op.req_msg, (op.name, op.rep_msg)) != (op.name, op.rep_msg):
            no(f"operations {reqs[op.req_msg][0]} and {op.name} have the same request type "
               f"{op.req_msg}; give one of them a type of its own")


class _Imports:
    def __init__(self, go_package):
        self._go_package, self.used = go_package, {}

    def type(self, name: str, subpath: str, leaf: str) -> str:
        path = self._go_package(subpath, leaf)
        alias = _ident(subpath.rsplit("/", 1)[-1]).replace("_", "") + "pb"
        while self.used.get(alias, path) != path:
            alias += "x"
        self.used[alias] = path
        return f"*{alias}.{_camel(name)}"

    def lines(self, types: Iterable[str] | None = None) -> str:
        """The import lines; with `types`, only those that these types need."""
        only = None if types is None else {t.lstrip("*").split(".")[0] for t in types}
        return "".join(f'\t{a} "{p}"\n' for a, p in sorted(self.used.items(), key=lambda x: x[1])
                       if only is None or a in only)


def _view(nv, go_package) -> dict:
    """What the templates need of one node, with Go types."""
    im = _Imports(go_package)
    data = lambda d: {"msg": _camel(d.msg), "type": im.type(d.msg, d.proto_subpath, d.proto_leaf),
                      "latest": d.conflate}
    peers, to = [], {}
    for s in nv.signals:
        for d in s.destinations if s.direction == "out" else []:
            to.setdefault(s.msg, d.node)
            if d.node not in [x["node"] for x in peers]:
                peers.append({"node": d.node, "field": "To" + _camel(d.node), "name": d.node_snake,
                              "tipc_type": d.tipc_type, "tipc_instance": d.tipc_instance})
    v = {
        "casts": [data(d) for d in nv.unique_receiver_data()],
        "calls": [{"op": _camel(o.name),
                   "req": im.type(o.req_msg, o.req_subpath, o.req_leaf),
                   "rep": im.type(o.rep_msg, o.rep_subpath, o.rep_leaf)}
                  for o in nv.unique_handler_ops()],
        "sends": [data(d) for d in nv.unique_sender_data()],
        "peers": peers,
        "config": nv.config and im.type("ConfigUpdated", "platform/runtime", "runtime"),
        "asks": [{"op": _camel(o.name), "to": "To" + _camel(to[o.req_msg]),
                  "req": im.type(o.req_msg, o.req_subpath, o.req_leaf),
                  "rep": im.type(o.rep_msg, o.rep_subpath, o.rep_leaf)}
                 for p in nv.ports if p.kind == "client"
                 for o in p.ops if o.rep_msg and o.req_msg in to],
    }
    twice = [k for k, n in Counter(a["op"] for a in v["asks"]).items() if n > 1]
    if twice:
        raise ValueError(f"node {nv.name}: two client operations named {twice[0]}")
    v["imports"] = im
    v["impl_imports"] = im.lines([d["type"] for d in v["casts"]] + ([v["config"]] if v["config"] else [])
                                 + [t for c in v["calls"] for t in (c["req"], c["rep"])])
    return v


def _harvest(mv) -> set[tuple[str, str]]:
    """(subpath, leaf) of every message package the process touches."""
    out = set()
    for nv in mv.nodes:
        if nv.config:
            out.add(("platform/runtime", "runtime"))
        for p in nv.ports:
            out |= {(d.proto_subpath, d.proto_leaf) for d in p.data}
            for o in p.ops:
                out.add((o.req_subpath, o.req_leaf))
                if o.rep_msg:
                    out.add((o.rep_subpath, o.rep_leaf))
    return out


def generate_go(art_path: str | Path, out_dir: str | Path, *, proto_out: str | Path = "proto",
                composition: Optional[str] = None, force: bool = False) -> dict[str, list[str]]:
    from .fc_app import _art_compositions, _build_model_view, _env, _write
    from .proto_package import generate_package_proto

    art_path, out_dir, proto_out = Path(art_path), Path(out_dir), Path(proto_out)
    comps = _art_compositions(art_path)
    if composition is not None:
        comps = [composition]
    if not comps:
        raise ValueError(f"{art_path}: no composition; one composition is one process")
    module, module_root = _go_module(out_dir)
    base = _go_path(module, out_dir.resolve().relative_to(module_root).as_posix())
    framework = _framework_protos()

    views = [_build_model_view(art_path, composition=c) for c in comps]
    for mv in views:
        for nv in mv.nodes:
            _check(nv)

    results: dict[str, list[str]] = {"wrote": [], "overwrote": [], "skipped-exists": []}
    results["wrote"].append(str(generate_package_proto(art_path, proto_out)))

    # Which protos are ours and which come with the runtime module.
    ours: set[str] = set()
    extern: dict[str, str] = {}

    def need(rel: str) -> None:
        if rel in ours or rel in extern:
            return
        if rel.startswith("platform_runtime/"):    # always in the runtime module
            extern[rel] = f"{RUNTIME}/msgs/platform_runtime"
        elif (proto_out / rel).is_file():
            ours.add(rel)
            for i in _imports_of(proto_out / rel):
                need(i)
        elif framework and (framework / rel).is_file():
            extern[rel] = f"{RUNTIME}/msgs/{Path(rel).parent.as_posix()}"
            for i in _imports_of(framework / rel):
                need(i)
        else:
            raise ValueError(f"{rel} is neither under {proto_out} nor in the framework "
                             f"(THEIA_ROOT): run `artheia gen-proto-package` for its package")

    def proto_of(sub: str, leaf: str) -> str:
        # The runtime's control messages: package platform.runtime, file platform_runtime/.
        return "platform_runtime/runtime.proto" if sub == "platform/runtime" else f"{sub}/{leaf}.proto"

    for mv in views:
        for sub, leaf in sorted(_harvest(mv)):
            need(proto_of(sub, leaf))
    results["wrote"] += generate_messages(proto_out, ours, out_dir / "msgs", f"{base}/msgs",
                                          extern, [framework] if framework else [])

    def go_package(sub: str, leaf: str) -> str:
        rel = proto_of(sub, leaf)
        return extern.get(rel) or f"{base}/msgs/{Path(rel).parent.as_posix()}"

    env = _env()
    bazel = _Bazel(module_root, module)
    put = lambda p, t, over=True: results[_write(p, t, overwrite=over)].append(str(p))
    for rel in sorted(ours):
        d = out_dir / "msgs" / Path(rel).parent
        bazel.library(put, d, _imports_in(module, d), generated=True)
    for comp, mv in zip(comps, views):
        app = out_dir / comp
        ctx = {"model": mv, "source_file": str(art_path), "runtime": RUNTIME,
               "lib": f"{base}/{comp}/lib", "impl": f"{base}/{comp}/impl"}
        for nv in mv.nodes:
            v = _view(nv, go_package)
            node = {**ctx, "node": nv, "v": v, "camel": _camel(nv.name)}
            put(app / "lib" / f"{nv.snake}.go", _gofmt(env.get_template("go_lib.go.j2").render(**node)))
            put(app / "impl" / f"{nv.snake}.go", _gofmt(env.get_template("go_impl.go.j2").render(**node)), force)
        put(app / "main" / "main.go", _gofmt(env.get_template("go_main.go.j2").render(**ctx, camel=_camel)))
        bazel.library(put, app / "lib", _imports_in(module, app / "lib"), generated=True)
        bazel.library(put, app / "impl", _imports_in(module, app / "impl"), generated=False)
        bazel.binary(put, app / "main", mv.fc_short, _imports_in(module, app / "main"))
    return results


def generate_message_builds(protos: Iterable[str], out_dir: Path) -> list[str]:
    from .fc_app import _write
    module, root = _go_module(out_dir)
    wrote: list[str] = []

    def put(p: Path, text: str, over: bool = True) -> None:
        _write(p, text, overwrite=over)
        wrote.append(str(p))
    for d in sorted({out_dir / Path(p).parent for p in protos}):
        _Bazel(root, module).library(put, d, _imports_in(module, d), generated=True)
    return wrote


def _imports_in(module: str, d: Path) -> set[str]:
    out: set[str] = set()
    for f in d.glob("*.go"):
        if f.name.endswith("_test.go"):
            continue
        head = re.search(r"^import \((.*?)^\)", f.read_text(), re.M | re.S)
        out |= set(re.findall(r'"([^"]+)"', head.group(1))) if head else set()
        out |= set(re.findall(r'^import (?:\w+ )?"([^"]+)"', f.read_text(), re.M))
    return {i for i in out if "." in i.split("/")[0] or i.startswith(module + "/")}


class _Bazel:
    """BUILD files, when the Go module lies in a Bazel module."""

    def __init__(self, root: Path, module: str):
        self.root, self.module = root, module
        ws = next((d for d in (root, *root.parents) if (d / "MODULE.bazel").is_file()), None)
        self.on = ws is not None
        self.prefix = "" if ws in (None, root) else root.relative_to(ws).as_posix()
        self.theia = f"//{self.prefix}" if module == RUNTIME else "@pero_theia//go"

    def _label(self, path: str) -> str:
        if path == RUNTIME or path.startswith(RUNTIME + "/"):
            return self.theia + path[len(RUNTIME):]
        if path == self.module or path.startswith(self.module + "/"):
            return "//" + "/".join(x for x in (self.prefix, path[len(self.module) + 1:]) if x)
        # gazelle's name for a module: host reversed, then the path.
        for mod in ("google.golang.org/protobuf", "golang.org/x/sys"):
            if path.startswith(mod + "/"):
                host, _, rest = mod.partition("/")
                repo = "_".join([*reversed(host.split(".")), *re.split(r"[/.-]", rest)])
                return f"@{repo}//{path[len(mod) + 1:]}"
        raise ValueError(f"no Bazel label for {path}")

    def _file(self, rule: str, name: str, imports: set[str], extra: str, head: str) -> str:
        deps = "".join(f'        "{x}",\n' for x in sorted(map(self._label, imports)))
        defs = f"{self.theia}:defs.bzl" if rule == "go_process" else "@rules_go//go:def.bzl"
        return (f'{head}load("{defs}", "{rule}")\n\n{rule}(\n    name = "{name}",\n'
                f'    srcs = glob(\n        ["*.go"],\n        exclude = ["*_test.go"],\n    ),\n'
                f'{extra}    visibility = ["//visibility:public"],\n    deps = [\n{deps}    ],\n)\n')

    def library(self, put, d: Path, imports: set[str], generated: bool) -> None:
        if self.on:
            path = _go_path(self.module, d.resolve().relative_to(self.root).as_posix())
            head = "# AUTO-GENERATED by `artheia gen-go`. DO NOT EDIT.\n" if generated else \
                "# Yours: `artheia gen-go` writes this file once.\n"
            put(d / "BUILD.bazel", self._file("go_library", d.name, imports,
                                              f'    importpath = "{path}",\n', head), generated)

    def binary(self, put, d: Path, name: str, imports: set[str]) -> None:
        if self.on:
            put(d / "BUILD.bazel", self._file("go_process", name, imports, "",
                                              "# AUTO-GENERATED by `artheia gen-go`. DO NOT EDIT.\n"))
