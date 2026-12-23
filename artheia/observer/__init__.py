"""artheia.observer — subscribe to the log[trace] firehose, yield decoded records.

The OTP dbg:tracer shape for Theia. See TraceObserver. All internal TIPC, no
gRPC; decode via libprotobuf (the probe Codec) + JSON. Collector addresses are
resolved from the parsed log .art (generic).
"""
from .observer import TraceObserver, TraceRec
from .log_observer import LogObserver, LogRec, LEVEL_CODES

__all__ = [
    "TraceObserver", "TraceRec",
    "LogObserver", "LogRec", "LEVEL_CODES",
]
