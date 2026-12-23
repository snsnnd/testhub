# AGENTS.md — `scptest` CLI 调用规范

当你（AI Agent）被要求测试 MS1000 / SCP 读码器、新增回归用例或分析失败原因时，请遵循：

1. **一律加 `--json` 调用**：
   - `uv run scptest probe [--ip <IP> | --mock] --json`
   - `uv run scptest params check [--ip <IP> | --mock] --json`
   - `uv run scptest flow run flows/<name>.yaml [--ip <IP> | --mock] --json`
   - `uv run scptest stress run --count N --interval MS [--ip <IP> | --mock] --json`
   - `uv run scptest fuzz run suites/dirty_params.yaml [--ip <IP> | --mock] --json`
   - `uv run scptest persist run [--ip <IP> | --mock] --json`
   - `uv run scptest kpi run --baseline <name> [--ip <IP> | --mock] --json`
   - `uv run scptest matrix run suites/coupling_matrix.yaml [--ip <IP> | --mock] --json`
2. **退出码契约**：
   - `0` = PASS
   - `1` = FAIL / KPI REGRESSION（读 JSON 返回的 `repro_dir` 深入定位）
   - `2` = ENV / CONNECTION / ARGS ERROR
3. **失败定位流程**：打开 `repro_dir` 下的 `summary.json`、`config_diff.json`、`steps.jsonl`、`device_logs.log` 与 `extra_data.json`，结合证据输出 6 要素 Bug 单（标题/环境版本/复现率/步骤/期望vs实际/证据路径）。
4. **新增链路测试**：直接编写或修改 `flows/*.yaml`（不要修改引擎代码），再执行 `scptest flow run`。
