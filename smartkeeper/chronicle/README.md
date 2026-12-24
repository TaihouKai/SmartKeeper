# `chronicle`

故事账本：发生过的事和它们的因果、谁知道什么、地点和东西的状况、将要发生的后果。用 CanonEngine 的通用叙事内核（`canon_kernel.js`，普通脚本版），在本进程里用内嵌 V8（`mini-racer`）跑，不起子进程。

- 依赖：`contracts`
- 接口：`KernelChronicle()` 实现 `contracts.Chronicle`。`call(op, world, entries, args)`：`op` 是 `query.<名字>`、`read.prepare`、`read.accept`、`foresee.prepare`、`foresee.accept`、`deliberate.prepare`、`deliberate.accept`、`touch.prepare`、`touch.accept`、`touch.prepareAll`、`touch.acceptAll`、`touch.settle`；每次调用都由条目重新归并出状态，模块里不存任何东西。内核拒绝的输入抛 `ChronicleError`。
- 条目、查询和答案的形状：CanonEngine 的 `docs/ENGINE_API_ZH.md`（接口 0.22）。
- 内核是纯的（不联网、不存东西），所以没有另写假实现，别的模块的测试直接用它。
- 单独测试：`uv run pytest tests/chronicle`

## 内核文件的来源

`canon_kernel.js` 是 CanonEngine 构建出来的 `dist/canon-kernel.js`，不要手改。现在这份：CanonEngine `dcfc302`（引擎 1.93.0，接口 `0.22.2`）。更新时整份替换，跑全部检查。
