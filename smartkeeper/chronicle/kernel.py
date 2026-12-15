"""在本进程里跑叙事内核（内嵌 V8，不起子进程）。"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from py_mini_racer import JSEvalException, MiniRacer
from pydantic import JsonValue

from smartkeeper.contracts import ChronicleError, JsonDict, LedgerEntry

KERNEL = Path(__file__).with_name("canon_kernel.js")

_CALL = """
function __call(op, world, entries, args) {
  try {
    const K = CanonKernel;
    const s = K.reduce(K.createWorld(JSON.parse(world)), JSON.parse(entries));
    const [ns, name] = op.split('.');
    const f = ns === 'query' ? K.query[name] : ns === 'read' || ns === 'foresee' || ns === 'deliberate' || ns === 'touch' ? K[ns][name] : undefined;
    if (typeof f !== 'function') return JSON.stringify({ error: { code: 'invalid_input', message: 'unknown op ' + op } });
    const out = f(s, ...JSON.parse(args));
    return JSON.stringify({ ok: out === undefined ? null : out });
  } catch (e) {
    return JSON.stringify({ error: { code: (e && e.kind) || 'internal', message: String((e && e.message) || e) } });
  }
}
"""


class KernelChronicle:
    """Chronicle 的实现。内核是纯的（条目进、答案出，不联网、不存东西），测试里直接用它。"""

    def __init__(self) -> None:
        self._js = MiniRacer()
        self._js.eval(KERNEL.read_text(encoding="utf-8"))
        self._js.eval(_CALL)
        self.api_version = str(self._js.eval("CanonKernel.API_VERSION"))
        self._lock = threading.Lock()  # 一个 V8 上下文同一时刻只跑一个调用

    def call(
        self, op: str, world: JsonDict, entries: Sequence[LedgerEntry], args: Sequence[JsonValue]
    ) -> JsonValue:
        with self._lock:
            try:
                raw = self._js.call(
                    "__call", op, _dump(world), _dump(list(entries)), _dump(list(args))
                )
            except JSEvalException as e:  # 内核自己的错误都在上面接住了；到这里是内核的 bug
                raise ChronicleError("internal", str(e)[:500]) from e
        out = cast(dict[str, JsonValue], json.loads(str(raw)))
        err = out.get("error")
        if isinstance(err, dict):
            raise ChronicleError(str(err.get("code")), str(err.get("message")))
        return out.get("ok")


def _dump(x: JsonValue) -> str:
    return json.dumps(x, ensure_ascii=False)
