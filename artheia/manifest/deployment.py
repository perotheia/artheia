"""Orthogonal ARA manifests, composed into one Deployment.

Per ``docs/autosar/manifest.md`` a runtime is described end-to-end by a small
set of *orthogonal* manifest kinds — each answering one independent question:

- **ExecutionManifest** — WHAT processes exist (lifecycle, CPU / scheduling /
  memory, which Function-Group states they run in). Consumed by Execution Mgmt.
- **ServiceManifest** — HOW they talk (interface + version + instance id,
  transport binding + endpoint, discovery, QoS). Consumed by Communication Mgmt.
- **MachineManifest** — WHERE they live (machine states + FG composition, NICs,
  OS resources, time base, resource groups). Per-machine platform settings.
- **ApplicationManifest** — the Adaptive-Application grouping (which components +
  executables + service endpoints make up a deployable app).

These are ORTHOGONAL: each composes on its own axis. A :class:`Deployment` is
the product of the four; ``combine`` folds each axis independently
(``exec ⊕ exec``, ``service ⊕ service``, …) with no cross-axis coupling — that
is what makes layering predictable. Cross-axis CONSISTENCY (a service's process
exists in execution; an execution process maps to a declared machine; a CPU
affinity references a core that machine actually has) is checked by
:meth:`Deployment._invariants` over the UNMATERIALIZED product, before
``simplify`` serializes it to JSON.

Each manifest kind is a Layer/Target pair: the ``*Layer`` carries
:class:`~artheia.manifest.algebra.ConfigField`-wrapped fields and composes; its
frozen ``*Target`` is the materialized output. ``simplify`` walks Layer → Target.

This is the clean-break successor to ``applicative.py`` + the per-kind
dataclasses; it models the manifests directly as monoids on
:mod:`artheia.manifest.algebra`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from artheia.manifest.algebra import (
    ConfigField,
    Default,
    EmptySet,
    Explicit,
    Identifiable,
    Issue,
    Layer,
    Undefined,
    empty_set,
    fold_transforms,
    identifiable_dataclass,
)


class VerifyError(Exception):
    """Raised by :meth:`DeploymentLayer.verify` when the assembled deployment
    has consistency errors. Carries the offending :class:`Issue` list and
    renders them one-per-line."""

    def __init__(self, issues: "list[Issue]") -> None:
        self.issues = issues
        body = "\n".join(f"  {i.path}: {i.message}" for i in issues)
        super().__init__(f"{len(issues)} deployment error(s):\n{body}")


# =====================================================================
# Execution axis — WHAT processes exist.
# =====================================================================

@identifiable_dataclass
class ProcessLayer(Identifiable):
    """One process Execution Management starts. Identity = ``name``."""
    name: str
    executable: ConfigField = field(default_factory=Undefined)   # bazel/binary ref
    start_cmd: ConfigField = field(default_factory=Undefined)    # e.g. "bin/<name>"
    function_group: ConfigField = field(default_factory=Undefined)  # FG it belongs to
    fg_states: object = field(default_factory=empty_set)              # FG states it runs in
    cpu_affinity: object = field(default_factory=empty_set)           # core ids (ints)
    scheduling: ConfigField = field(default_factory=lambda: Default("OTHER"))
    priority: ConfigField = field(default_factory=lambda: Default(0))
    mem_limit_bytes: ConfigField = field(default_factory=lambda: Default(None))   # address space (RLIMIT_AS)
    memory_max_bytes: ConfigField = field(default_factory=lambda: Default(None))  # real memory (control group)
    # Placement. `machine` (scalar) is the common 1:1 case — a process runs on
    # ONE machine. `machines` (a set, union-merged under the monoid like
    # fg_states) is the RELATIONAL case — the SAME logical process fanned onto
    # SEVERAL machines (a host-monitor like shwa, one per board). When `machines`
    # is non-empty the process is sliced onto EACH (the .art definition is shared;
    # addressing disambiguates per machine via the supervisor's machine_index
    # instance shift). `machine` and `machines` compose: the effective placement
    # is {machine} ∪ machines (see deployment slicing). Leave `machines` empty for
    # the ordinary single-machine process.
    # Optional scalar (Default(None), not Undefined-required): a process places
    # via `machine` OR `machines` OR both. The _invariants check enforces that at
    # least one resolves to a declared machine.
    machine: ConfigField = field(default_factory=lambda: Default(None))  # target machine name
    machines: object = field(default_factory=empty_set)         # set of machine names (fan-out)
    depends_on: object = field(default_factory=empty_set)            # process names
    # Static DATA resources baked into this FC's deb (LUTs, tables — NOT code, NOT
    # config). A DEPLOYMENT concern (declared here in the manifest, never in .art),
    # python-package style. Each descriptor is a ("<src>", "<dest>") pair: src = the
    # workspace path to the file, dest = the relative path under the FC's share dir.
    # `theia dist` stages each to /opt/theia/share/<fc>/data/<dest> in the FC's deb,
    # and the FC reads it at runtime via theia::runtime::share_dir(<fc>). A SCALAR
    # tuple (Default(()) → right-biased replace, not set-union, so a rig delta
    # overrides the whole set) — and a TUPLE (not a list/dict) so the frozen
    # ProcessTarget stays HASHABLE when it lands in the processes frozenset.
    resources: ConfigField = field(default_factory=lambda: Default(()))  # tuple[(src,dest)]
    # TEST-ONLY: a process a dev/test LAYER adds (viz's VizBridge, a probe): it is
    # staged by `theia install` but REFUSED by every production build (`theia
    # dist`, `release-swp`, `release-role`). Set it on the layer that adds the
    # process, never on the base rig.
    test_only: ConfigField = field(default_factory=lambda: Default(False))
    # The process's OWN non-Theia ports, inbound ((proto, port) pairs, e.g.
    # (("tcp", 8090),)): `theia install` writes config/fw.d/<process>.nft so the
    # fw FC's default-drop input chain lets them in. A TUPLE (hashable target),
    # right-biased replace like resources.
    ports: ConfigField = field(default_factory=lambda: Default(()))

    @property
    def _resolver(self):
        return ProcessTarget


@dataclass(frozen=True)
class ProcessTarget:
    name: str
    executable: str
    start_cmd: str
    function_group: str
    fg_states: frozenset
    cpu_affinity: frozenset
    scheduling: str
    priority: int
    mem_limit_bytes: object
    memory_max_bytes: object
    machine: str
    machines: frozenset
    depends_on: frozenset
    resources: object            # list[{src,dest}] — data files baked into the FC deb
    test_only: bool = False      # added by a dev/test layer; production builds refuse it
    ports: object = ()           # ((proto, port), ...) inbound, -> config/fw.d/<name>.nft


@identifiable_dataclass
class ExecutionLayer(Identifiable):
    """The execution axis: the set of processes. Identity = ``name`` (the
    manifest name, usually the machine or app it scopes)."""
    name: str = "execution"
    processes: object = field(default_factory=empty_set)   # set[ProcessLayer] | edits | Undefined

    @property
    def _resolver(self):
        return ExecutionTarget


@dataclass(frozen=True)
class ExecutionTarget:
    name: str
    processes: frozenset


# =====================================================================
# Service axis — HOW they talk.
# =====================================================================

@identifiable_dataclass
class ServiceInstanceLayer(Identifiable):
    """One SOA service instance. Identity = ``name``."""
    name: str
    interface: ConfigField = field(default_factory=Undefined)   # interface fqn
    version: ConfigField = field(default_factory=lambda: Default("1.0"))
    instance_id: ConfigField = field(default_factory=lambda: Default(None))
    binding: ConfigField = field(default_factory=lambda: Default("tipc"))  # tipc|someip|dds|ipc
    endpoint: ConfigField = field(default_factory=lambda: Default(None))    # transport endpoint
    provided_by: ConfigField = field(default_factory=Undefined)  # process name that offers it

    @property
    def _resolver(self):
        return ServiceInstanceTarget


@dataclass(frozen=True)
class ServiceInstanceTarget:
    name: str
    interface: str
    version: str
    instance_id: object
    binding: str
    endpoint: object
    provided_by: object


@identifiable_dataclass
class ServiceLayer(Identifiable):
    name: str = "service"
    instances: object = field(default_factory=empty_set)   # set[ServiceInstanceLayer] | edits

    @property
    def _resolver(self):
        return ServiceTarget


@dataclass(frozen=True)
class ServiceTarget:
    name: str
    instances: frozenset


# =====================================================================
# Machine axis — WHERE they live.
# =====================================================================

@identifiable_dataclass
class MachineLayer(Identifiable):
    """One ECU / VM. Identity = ``name``. ``cores`` is the set of core ids the
    Processor exposes (an Execution cpu_affinity must reference one of these)."""
    name: str
    arch: ConfigField = field(default_factory=lambda: Default("aarch64"))
    # OS / distro tag (e.g. bookworm, focal). Pairs with arch to pick the versioned
    # runtime artifact (theia-runtime/<ver>-<os>-<arch>): a board's binaries are a
    # function of (arch, os, version), nothing rig-specific. Set per-machine at
    # serialize time (--os), so ONE split rig serializes for a mixed fleet
    # (rpi4=bookworm + jetson=focal) without a duplicate rig file.
    os: ConfigField = field(default_factory=lambda: Default("linux"))
    cores: object = field(default_factory=empty_set)           # set[int] core ids
    machine_states: object = field(default_factory=empty_set)  # FG composition per state
    network_interfaces: object = field(default_factory=empty_set)
    os_packages: object = field(default_factory=empty_set)
    time_base: ConfigField = field(default_factory=lambda: Default("monotonic"))
    # Does this machine HOST the cluster's etcd? ONE per cluster (the coordinator
    # board) — a multi-machine rig puts etcd on central only; the others connect to
    # it. Provisioning (colony etcd.yml) keys off this. Default False; a single-rig
    # sets its sole machine True.
    etcd: ConfigField = field(default_factory=lambda: Default(False))
    # This machine's DEPLOYMENT ROLE — the first-class master/zone distinction the
    # Distribution binds a board to. "central" = the master: full services set +
    # etcd + the deployment-wide singletons (per/sm/phm/com/vucm) + the mender
    # gateway/proxy. "zonal" = a zone-of-responsibility worker: the minimal set
    # (ucm + shwa) + a mender agent that reaches the server via central's proxy.
    # colony keys provisioning off role (role==central → etcd/wifi/mender-gw;
    # role==zonal → ucm/agent); the GS Distribution maps role→board ($name). This
    # REPLACES the single/split rig shapes — one rig declares the roles, the
    # Distribution's roles[] selects which materialize. Defaults to the machine
    # name so a legacy single-machine "central" rig is a master with no edit.
    role: ConfigField = field(default_factory=lambda: Default(None))
    # GUI com endpoint (address, port) the supervisor-GUI opens a gRPC channel
    # to. Optional: None → the GUI manifest defaults to 127.0.0.1:7700. Carried
    # as a plain (address, port) tuple so the orthogonal axes stay decoupled.
    com_endpoint: ConfigField = field(default_factory=lambda: Default(None))

    @property
    def _resolver(self):
        return MachineTarget


@dataclass(frozen=True)
class MachineTarget:
    name: str
    arch: str
    cores: frozenset
    machine_states: frozenset
    network_interfaces: frozenset
    os_packages: frozenset
    time_base: str
    os: str = "linux"
    com_endpoint: object = None
    etcd: bool = False
    # Deployment role (central | zonal | …). None → falls back to `name` at
    # serialize time (a lone "central" is its own master). See MachineLayer.role.
    role: object = None


@identifiable_dataclass
class MachineSetLayer(Identifiable):
    name: str = "machine"
    machines: object = field(default_factory=empty_set)   # set[MachineLayer] | edits

    @property
    def _resolver(self):
        return MachineSetTarget


@dataclass(frozen=True)
class MachineSetTarget:
    name: str
    machines: frozenset


# =====================================================================
# Application axis — the AA grouping (design-time deployment unit).
# =====================================================================

@identifiable_dataclass
class ApplicationLayer(Identifiable):
    """An Adaptive Application: a named group of processes + the host it
    targets. Identity = ``name``."""
    name: str
    host_machine: ConfigField = field(default_factory=Undefined)
    processes: object = field(default_factory=empty_set)   # process names (str) it bundles

    @property
    def _resolver(self):
        return ApplicationTarget


@dataclass(frozen=True)
class ApplicationTarget:
    name: str
    host_machine: object
    processes: frozenset


@identifiable_dataclass
class ApplicationSetLayer(Identifiable):
    name: str = "application"
    applications: object = field(default_factory=empty_set)

    @property
    def _resolver(self):
        return ApplicationSetTarget


@dataclass(frozen=True)
class ApplicationSetTarget:
    name: str
    applications: frozenset


# =====================================================================
# Deployment — the orthogonal product of the four axes.
# =====================================================================

@dataclass
class DeploymentLayer(Layer):
    """The whole runtime: the product of the four orthogonal manifest axes.

    ``combine`` folds each axis independently (it inherits Layer's field-wise
    walk; every field is itself a Layer, so they recurse). ``validate`` runs the
    per-axis checks (via the algebra) PLUS the cross-axis invariants below."""
    execution: ExecutionLayer = field(default_factory=ExecutionLayer)
    service: ServiceLayer = field(default_factory=ServiceLayer)
    machines: MachineSetLayer = field(default_factory=MachineSetLayer)
    applications: ApplicationSetLayer = field(default_factory=ApplicationSetLayer)

    @property
    def _resolver(self):
        return DeploymentTarget

    # -- explicit gate a rig.py can call ------------------------------------

    def verify(self, *, strict: bool = False) -> list[Issue]:
        """Run the full validate pass over THIS (already combined) deployment
        and raise on any error — the single call a ``rig.py`` makes after it has
        assembled the product, so an assembly mistake fails at the rig with a
        readable message instead of deep in serialize/simplify.

        Returns the (non-error) issues so the caller can inspect warnings;
        raises :class:`VerifyError` listing every error. ``strict=True`` also
        treats warnings as fatal (e.g. CI that wants empty compositions to
        fail). Run AFTER all ``combine``/import deltas are folded in — the
        invariants assume the resolved product."""
        from .algebra import validate

        issues = validate(self)
        fatal = [i for i in issues
                 if i.severity == "error" or (strict and i.severity == "warning")]
        if fatal:
            raise VerifyError(fatal)
        return [i for i in issues if i.severity == "warning"]

    # -- cross-axis consistency (run on the UNMATERIALIZED product) ---------

    def _invariants(self, context: str) -> list[Issue]:
        issues: list[Issue] = []

        procs = {p.name: p for p in _members(self.execution.processes)}
        machines = {m.name: m for m in _members(self.machines.machines)}

        # 1. Every execution process maps to at least one declared machine, and
        #    its CPU affinity references cores each placed machine exposes. The
        #    effective placement is {machine} ∪ machines (a process may fan onto
        #    several boards — a host-monitor like shwa, one instance per machine).
        for pname, p in procs.items():
            placed = set()
            mscalar = _value(p.machine)
            if mscalar is not None:
                placed.add(mscalar)
            placed |= set(_members(p.machines))
            if not placed:
                issues.append(Issue(
                    f"{context}.execution.processes[{pname}].machine",
                    "process has no placement (set `machine` or `machines`)",
                ))
                continue
            for mname in sorted(placed):
                if mname not in machines:
                    issues.append(Issue(
                        f"{context}.execution.processes[{pname}].machine",
                        f"process maps to machine {mname!r} not declared in "
                        f"machines axis",
                    ))
                    continue
                cores = _members(machines[mname].cores)
                for core in _members(p.cpu_affinity):
                    if core not in cores:
                        issues.append(Issue(
                            f"{context}.execution.processes[{pname}].cpu_affinity",
                            f"affinity core {core!r} absent on machine {mname!r} "
                            f"(has {sorted(cores)})",
                        ))

        # 1c. A process's own ports are (tcp|udp, 1..65535).
        for pname, p in procs.items():
            for pp in (_value(p.ports) or ()):
                ok = (isinstance(pp, (tuple, list)) and len(pp) == 2 and pp[0] in ("tcp", "udp")
                      and isinstance(pp[1], int) and 0 < pp[1] < 65536)
                if not ok:
                    issues.append(Issue(
                        f"{context}.execution.processes[{pname}].ports",
                        f"port {pp!r} is not a (\"tcp\"|\"udp\", 1..65535) pair",
                    ))

        # 2. Every service instance is provided by a process that exists.
        for s in _members(self.service.instances):
            owner = _value(s.provided_by)
            if owner is not None and owner not in procs:
                issues.append(Issue(
                    f"{context}.service.instances[{s.name}].provided_by",
                    f"service provided by process {owner!r} not in execution axis",
                ))

        # 3. Every application's host + bundled processes resolve.
        for a in _members(self.applications.applications):
            host = _value(a.host_machine)
            if host is not None and host not in machines:
                issues.append(Issue(
                    f"{context}.applications[{a.name}].host_machine",
                    f"app host {host!r} not a declared machine",
                ))
            app_procs = _members(a.processes)
            for pn in app_procs:
                if pn not in procs:
                    issues.append(Issue(
                        f"{context}.applications[{a.name}].processes",
                        f"bundled process {pn!r} not in execution axis",
                    ))
            # 3b. An application that bundles zero processes is DEAD — its
            #     composition contributed nothing and no `import`/`combine` delta
            #     filled it. Runs on the RESOLVED product, so this is a real
            #     observation, not a mid-assembly forward-decl. WARNING (not
            #     error): the bare-supervisor bootstrap legitimately ships an
            #     empty `apps` AA (a workspace with no app yet), so we must not
            #     block it — but we surface the empty composition so a genuine
            #     "forgot to wire the process" mistake is visible. (It also
            #     documents the empty-set that used to crash simplify() with
            #     "unhashable type: 'dict'" before the gen-manifest set() fix.)
            if not app_procs:
                issues.append(Issue(
                    f"{context}.applications[{a.name}].processes",
                    f"application {a.name!r} bundles no processes — the "
                    f"composition is empty (a bare-supervisor bootstrap is fine; "
                    f"otherwise declare a process or drop the application)",
                    severity="warning",
                ))

        # 4. process depends_on references resolve.
        for pname, p in procs.items():
            for dep in _members(p.depends_on):
                if dep not in procs:
                    issues.append(Issue(
                        f"{context}.execution.processes[{pname}].depends_on",
                        f"depends on process {dep!r} not in execution axis",
                    ))

        # 5. (ERROR) No two DISTINCT providers share a TIPC endpoint. One node
        #    legitimately offers several interfaces on its single TIPC port
        #    (same endpoint, SAME provided_by — e.g. com's ComBridge/ComCtl/
        #    ProbeCtl), so a clash is only real when two DIFFERENT processes bind
        #    the same address. This is the post-assembly counterpart to the
        #    per-.art `check-addresses`: a rig that overrides a node's tipc
        #    instance per-machine can re-collide only once the axes are combined.
        by_endpoint: dict[str, str] = {}   # endpoint -> first provider seen
        for s in _members(self.service.instances):
            endpoint = _value(s.endpoint)
            owner = _value(s.provided_by)
            if not endpoint or not str(endpoint).startswith("tipc://"):
                continue  # only TIPC endpoints carry a (type,instance) address
            if owner is None:
                continue
            prev = by_endpoint.get(endpoint)
            if prev is not None and prev != owner:
                issues.append(Issue(
                    f"{context}.service.instances[{s.name}].endpoint",
                    f"TIPC endpoint {endpoint} bound by two different processes "
                    f"({prev!r} and {owner!r}) — addresses must be unique across "
                    f"the assembled deployment",
                ))
            else:
                by_endpoint.setdefault(endpoint, owner)

        # 6. (WARNING) instance_id is unique per interface. Two instances of the
        #    same interface with the same id collide in SOME/IP-style discovery.
        seen_iid: dict[tuple, str] = {}    # (interface, instance_id) -> service name
        for s in _members(self.service.instances):
            iface = _value(s.interface)
            iid = _value(s.instance_id)
            if iface is None or iid is None:
                continue
            key = (iface, iid)
            if key in seen_iid and seen_iid[key] != s.name:
                issues.append(Issue(
                    f"{context}.service.instances[{s.name}].instance_id",
                    f"interface {iface!r} already has instance_id {iid!r} on "
                    f"service {seen_iid[key]!r} — ids must be unique per interface",
                    severity="warning",
                ))
            else:
                seen_iid.setdefault(key, s.name)

        # 7. (WARNING) depends_on is acyclic. A cycle is a supervisor start-order
        #    deadlock (each waits on the other). DFS over the (resolved) graph.
        dep_graph = {pn: [d for d in _members(p.depends_on) if d in procs]
                     for pn, p in procs.items()}
        WHITE, GREY, BLACK = 0, 1, 2
        colour = {pn: WHITE for pn in dep_graph}

        def _find_cycle(node: str, stack: list) -> "list | None":
            colour[node] = GREY
            stack.append(node)
            for nxt in dep_graph.get(node, ()):
                if colour.get(nxt) == GREY:
                    return stack[stack.index(nxt):] + [nxt]
                if colour.get(nxt) == WHITE:
                    found = _find_cycle(nxt, stack)
                    if found:
                        return found
            colour[node] = BLACK
            stack.pop()
            return None

        for pn in dep_graph:
            if colour[pn] == WHITE:
                cyc = _find_cycle(pn, [])
                if cyc:
                    issues.append(Issue(
                        f"{context}.execution.processes[{cyc[0]}].depends_on",
                        f"depends_on cycle: {' -> '.join(cyc)} — a start-order "
                        f"deadlock",
                        severity="warning",
                    ))
                    break  # one cycle report is enough; the graph is suspect

        # 8. (WARNING) A process's fg_states should be declared by its machine's
        #    machine_states (the FG composition). A process asking to run in a
        #    state the machine never enters is dead. Checked against EACH placed
        #    machine ({machine} ∪ machines) — a fanned-out process (shwa on both
        #    boards) must be valid on every board it runs on. Skip a machine that
        #    declares no states (not every rig models them).
        for pname, p in procs.items():
            placed = set()
            if (mscalar := _value(p.machine)) is not None:
                placed.add(mscalar)
            placed |= set(_members(p.machines))
            for mname in sorted(placed):
                if mname not in machines:
                    continue
                mstates = _members(machines[mname].machine_states)
                if not mstates:
                    continue
                for st in _members(p.fg_states):
                    if st not in mstates:
                        issues.append(Issue(
                            f"{context}.execution.processes[{pname}].fg_states",
                            f"runs in FG state {st!r} not in machine {mname!r}'s "
                            f"machine_states {sorted(mstates)}",
                            severity="warning",
                        ))

        return issues


@dataclass(frozen=True)
class DeploymentTarget:
    execution: ExecutionTarget
    service: ServiceTarget
    machines: MachineSetTarget
    applications: ApplicationSetTarget


# =====================================================================
# helpers
# =====================================================================

def _members(value: object) -> set:
    """The plain members of a set field, folding any Append/Remove edits and
    treating EmptySet/Undefined as empty. Safe on a still-unmaterialized field."""
    if isinstance(value, (EmptySet, Undefined)):
        return set()
    if isinstance(value, (set, frozenset)):
        return fold_transforms(value)
    return set()


def _value(cf: object):
    """The concrete value behind a ConfigField (Explicit/Default), or None for
    Undefined/Defer/other — for invariant checks that must not raise."""
    if isinstance(cf, Explicit):
        return cf.value
    if isinstance(cf, Default):
        return cf.default
    return None


__all__ = [
    "VerifyError",
    "ProcessLayer", "ProcessTarget",
    "ExecutionLayer", "ExecutionTarget",
    "ServiceInstanceLayer", "ServiceInstanceTarget",
    "ServiceLayer", "ServiceTarget",
    "MachineLayer", "MachineTarget",
    "MachineSetLayer", "MachineSetTarget",
    "ApplicationLayer", "ApplicationTarget",
    "ApplicationSetLayer", "ApplicationSetTarget",
    "DeploymentLayer", "DeploymentTarget",
]
