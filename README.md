# scptest — 接口导入 · 方案配置 · 完整测试记录 · 标准 Agent CLI

围绕 3 个极其清爽的核心概念设计（外加 08 人工走查）：
1. **接口库 (`interfaces/`)**：**零写死**！直接导入固件 `.zip`（如 `bin_arm7V2-8-25-t-c.zip`）、`.xml`、`.json` 或 `.xlsx`，支持两版本接口差异对比。
2. **测试方案 (`profiles/`)**：`01~07` 全部测试类型都以可读 YAML 方案管理，记录**测试方式、目标、接口版本、阈值门限与步骤/用例**（02/05 支持积木步骤流）。
3. **测试记录 (`runs/<id>/`)**：**不只是保存结果数据**，而是永久封存：
   - `profile_snapshot.yaml`（本次完整的测试方式、目标与阈值）
   - `interface_snapshot.json`（本次使用的导入接口定义）
   - `manifest.json` + `summary.json` + `config_diff.json` + `steps.jsonl` + `device_logs.log` + `timeseries.csv` + `report.html`（离线 SVG 数据图）

## 启动前端工作台

双击 [start_ui.bat](start_ui.bat)，或运行：

```powershell
uv run scptest ui --host 127.0.0.1 --port 8766
```

打开浏览器：**http://127.0.0.1:8766**

## 标准 CLI（给 Agent / CI / 脚本使用，与前端共享同一套文件）

```powershell
uv run scptest interface import "d:\vision_work\测试\bin_arm7V2-8-25-t-c.zip" --name FW_V2.8.25-t-c --json
uv run scptest interface list --json
uv run scptest interface diff <base> <target> --json

uv run scptest profile list --json
uv run scptest profile run p01_params_full --mock --json
uv run scptest profile run p03_stress_led_mem --mock --mock-bug led_stuck --json
uv run scptest profile run p06_kpi_zm_regress --mock --mock-bug zm_regress --json

uv run scptest report list --json
uv run scptest report open <run_id>
```
