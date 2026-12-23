"""LogObserver — follow the log[logging] firehose, yield decoded log lines.

The LOG analogue of TraceObserver (observer.py). Where TraceObserver follows the
dispatcher EXECUTION records, this follows the node LOG LINES that LogStreamPump
tails off each node's sink and re-hoses. Same shape: join the LogRecord process
group, receive the LogRecords the pump multicasts, each decoded (libprotobuf via the probe Codec) into a LogRec.

    from artheia.observer import LogObserver
    obs = LogObserver.from_log_art("services/log/system/log/component.art",
                                   proto_root="platform/proto")
    obs.start()                       # join the group (spins up the tailer)
    for rec in obs.records(timeout=5):# stream decoded LogRecords
        print(rec.node, rec.level, rec.line)
    obs.stop()                        # leave (winds the tailer down)

The adb-style <tag-glob>:<level> filter is applied subscriber-side by the caller
(tdb/rtdb) — the hose stays dumb. This observer just decodes + yields.
"""
from __future__ import annotations

import queue
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from artheia.gen_server.probe.codec import Codec
from artheia.gen_server.probe.context import ArtheiaContext
from artheia.gen_server.probe.pg import PgProbe

_LOG_PKG = "system.services.log"
_RECORD = "system_services_log_LogRecord"

# LogLevel ordinals (system_services_log.LogLevel) ↔ single-letter codes, the
# adb vocabulary the filter DSL uses. Index = ordinal.
LEVEL_CODES = ["V", "D", "I", "W", "E", "F"]


@dataclass
class LogRec:
    """One decoded log line: the parsed header fields + the verbatim text."""
    node: str           # emitting FC node (= supervised worker name)
    tag: str            # the app/syslog tag the line carries
    level: str          # LogLevel enum NAME (e.g. "INFO"); "" if unset
    level_ord: int      # the ordinal (0=VERBOSE … 5=FATAL) for >= filtering
    ts_ns: int          # wall time the line was emitted (epoch ns); 0 if unknown
    line: str           # the verbatim log text (no trailing newline)

    @property
    def level_code(self) -> str:
        """Single-letter level code (V/D/I/W/E/F) for the adb-style render."""
        return LEVEL_CODES[self.level_ord] if 0 <= self.level_ord < len(LEVEL_CODES) else "?"

    def to_dict(self, *, ts: "Optional[str]" = None) -> dict:
        out: dict = {}
        if ts is not None:
            out["ts"] = ts
        else:
            out["ts_ns"] = self.ts_ns
        out.update({
            "node": self.node,
            "tag": self.tag,
            "level": self.level,
            "line": self.line,
        })
        return out


class LogObserver:
    def __init__(self, ctx: ArtheiaContext, *,
                 level_min: int = 0, tag_filter: str = "",
                 sup_instance: "int | None" = None):
        self.ctx = ctx
        self.codec: Codec = ctx.codec
        # Client-side filters: the group is unfiltered, every member gets every line.
        self._level_min = level_min
        self._tag_filter = tag_filter
        # A started probe backs the PgProbe (its join CALL, its codec), as in
        # TraceObserver. sup_instance: the supervisor (stack) to join through.
        self._probe = ctx.probe("LogStreamPump").start()
        self._pg = PgProbe(self._probe, node_name="log-observer",
                           sup_instance_=sup_instance)
        self._q: "queue.Queue[LogRec]" = queue.Queue()

    @classmethod
    def from_log_art(cls, log_art: str | Path, *, proto_root: str | Path,
                     **kw) -> "LogObserver":
        ctx = ArtheiaContext(str(log_art), proto_root)
        return cls(ctx, **kw)

    # ---- lifecycle --------------------------------------------------------
    def start(self, timeout: float = 3.0) -> "LogObserver":
        """Join the LogRecord group. The first member starts the pump's tailer."""
        rep = self._pg.join(_RECORD, on_cast=self._on_rec)
        if int(rep.get("status", 1)) != 0:
            self._probe.stop()
            raise ConnectionError(f"LogObserver: joining the LogRecord group failed ({rep})")
        self._pg.start_keepalive(period_s=1.0)
        return self

    def stop(self) -> None:
        self._pg.shutdown()       # leave: without members the pump stops tailing
        self._probe.stop()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ---- inbound (PG recv thread) -----------------------------------------
    def _on_rec(self, fields: dict) -> None:
        raw = fields.get("_raw")
        rec = self._decode(raw) if raw is not None else None
        if (rec is not None and rec.level_ord >= self._level_min
                and self._tag_filter in ("", rec.tag)):
            self._q.put(rec)

    def _decode(self, payload: bytes) -> Optional[LogRec]:
        cls = self.codec._message_class(_LOG_PKG, _RECORD)  # cached _pb2 class
        msg = cls()
        msg.ParseFromString(payload)
        # level is the LogLevel enum (field 3) — resolve its symbolic name.
        # gen-proto prefixes enum members with the enum name (nanopb compat),
        # so values_by_number gives "LogLevel_INFO" — strip the prefix.
        try:
            level_name = msg.DESCRIPTOR.fields_by_name["level"].enum_type \
                .values_by_number[msg.level].name
            if level_name.startswith("LogLevel_"):
                level_name = level_name[len("LogLevel_"):]
        except Exception:
            level_name = str(getattr(msg, "level", "") or "")
        return LogRec(
            node=msg.node, tag=msg.tag,
            level=level_name, level_ord=int(getattr(msg, "level", 0) or 0),
            ts_ns=int(getattr(msg, "ts_ns", 0) or 0),
            line=msg.line,
        )

    # ---- record stream ----------------------------------------------------
    def records(self, timeout: float = 5.0) -> Iterator[LogRec]:
        """Yield decoded log records as they arrive, until `timeout` of silence."""
        while True:
            try:
                yield self._q.get(timeout=timeout)
            except queue.Empty:
                return

    def next_record(self, timeout: float = 5.0) -> Optional[LogRec]:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None
