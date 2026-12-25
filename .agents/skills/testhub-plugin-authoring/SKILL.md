---
name: testhub-plugin-authoring
description: >-
  Authoring standard for TestHub (scptest) built-in and standalone external plugins.
  Use whenever creating, refactoring, splitting, or reviewing StepPlugin, ResourcePlugin,
  ImporterPlugin, ResultListener, or entry_points plugin packages for TestHub.
---

# TestHub 插件开发规范

本规范适用于所有 TestHub（`scptest`）插件——包括核心仓库内置通用插件，以及通过 Python `entry_points` 挂载的任意独立业务/硬件插件包。

---

## 1. 插件放在哪里（先决定归属）

| 插件类型 | 存放位置 | 注册方式 |
|---|---|---|
| **通用基础插件**（与具体产品、型号、客户无关，如 HTTP / Shell / 网络 / 探测 / 性能 / 拟人操作 / 桌面 / 浏览器 / 报告） | `scptest/plugins/<name>/` | `PluginRegistry.discover_package("scptest.plugins")` 自动发现 |
| **专用 / 硬件 / 业务插件**（如某型号读码器、私有二进制协议、某上位机 EXE、客户专属系统） | **任意独立目录或独立仓库**（如 `testhub-plugin-xxx/`） | 在插件自己的 `pyproject.toml` 声明 `entry_points`，安装进运行环境（如 `pip install -e <路径>`） |

> **铁律**：严禁把具体产品名、固件型号、私有协议、实验 IP 或默认凭据写进 `scptest/` 核心仓库。

---

## 2. 注册入口与 `PACK_META` 规范

插件模块必须在顶层暴露 `register(registry: PluginRegistry) -> None`，并推荐声明 `PACK_META`（核心不再维护静态 `PLUGIN_PACKS` 表，全部动态发现）：

```python
PACK_META = {
    "id": "my_plugin",            # 唯一包 ID（小写字母/数字/下划线）
    "name": "我的插件名称",        # Web UI「插件中心」与项目开关显示名
    "description": "一句话说明",   # 能力摘要
    "locked": False,              # 仅核心必备包（control/reporters）设为 True
    "order": 50,                  # 展示排序（可选，越小越靠前）
}

def register(registry: PluginRegistry) -> None:
    registry.register_resource(MyResource)
    registry.register_step(MyStep())
    registry.register_importer(MyImporter())
    registry.register_listener_factory("my_listener", MyListener)
```

- 多个子模块需要合并到同一插件包时，让它们声明相同的 `PACK_META["id"]`，注册中心会自动合并它们的 `step_prefixes`、`resource_types`、`importer_ids`、`listener_ids`。
- 未声明 `PACK_META` 的第三方插件也会自动按模块名 / `entry_point` 名和首个步骤的 `group` 推导默认包信息。

独立插件包的 `pyproject.toml` 声明示例：

```toml
[project]
name = "testhub-plugin-example"
version = "0.1.0"
requires-python = ">=3.11"

[project.entry-points."scptest.plugins"]
example = "testhub_plugin_example:register"
```

---

## 3. 四大插件基类契约（来自 `scptest.core.contracts`）

### 3.1 `StepPlugin`（原子步骤）
- `action`：全局唯一，必须采用 **`<pack>.<verb>`** 小写命名（如 `probe.endpoint`、`http.request`）。
- `group`：中文分组名（画布左侧工具栏分组）。
- `label`：简短中文动作名。
- `description`：清晰说明用途与副作用（避免口语化和废话）。
- `ports`：默认 `["out"]`；分支节点显式声明如 `["true", "false"]`。
- `required_resource`：需要连接资源时写资源类型（如 `"http"`），否则为 `None`。
- `params_schema`：标准 JSON Schema（`type: "object"`、`properties`、`required`），**必须给每个字段写简洁中文 `title`**——Web UI 右侧表单、CLI 校验和 MCP 工具共用这一份 Schema。
- `execute(self, ctx, params) -> StepResult`：返回统一结果对象。

### 3.2 `ResourcePlugin`（被测资源/连接）
- 必须实现：`connect(config)`、`disconnect()`（引擎保证在 `finally` 中调用 `disconnect()`）。
- 强烈建议声明：`resource_type`、`display_name`、`description`、**`config_schema`**（环境管理页会根据它自动生成可视化中文表单，不再手写 JSON）。
- 建议按需覆写：
  - `exclusive = True`：单连接或有状态设备，引擎在并行分支中自动加锁串行化。
  - `identity()`：返回型号/版本/设备号或服务版本（写入运行 `manifest.json`）。
  - `snapshot()`：返回扁平键值快照，**键名统一用真实规范名**（如 `"组件名.属性名"`），不要用私有缩写别名。**若耗时较长，必须支持中断**（检查 `getattr(self, "_cancel_token", None)`）。
  - `restore(snapshot)`：按快照尽力回滚，跳过只读/动态/脉冲命令项。
  - `drain_logs()`：拉取异步上报日志。
  - `reset_on_timeout()`：步骤超时后的连接清理钩子。

### 3.3 `ImporterPlugin`（接口导入器）
- 必须实现：`importer_id`、`display_name`、`extensions`、`parse(filename, raw, **options) -> list[dict]`。
- 统一返回条目字段：`alias`、`category`（兼容 `section`）、`component`、`attr`、`type`、`default`（可选 `note`）。

### 3.4 `ResultListener`（生命周期监听器）
- 按需覆写 `on_run_start` / `on_step_start` / `on_step_end` / `on_metric` / `on_attachment` / `on_log` / `on_run_end`。

---

## 4. `StepResult` 与常用工具坑点（必读）

- **`Attachment` 参数名是 `content_type`，不是 `media_type`**：
  ```python
  Attachment(name="result.json", content_type="application/json", content=json_str)
  ```
- **`eval_condition` 参数顺序是 `(op, expect_val, actual)`，不是 `(actual, op, expect_val)`**：
  ```python
  ok, msg = eval_condition(op, expected, actual)
  ```
- **`RunContext` 构造函数没有 `plan_id` / `mode`**，单测构造只需 `RunContext(run_id="test_1")`（可按需传 `resources=...`、`cancel_token=...`、`env=...`）。
- **严格 Fail-Closed**：未明确验证通过的结果，一律 `passed=False` 并填写清晰 `error`；禁止捕获异常后默认返回 `passed=True`。
- **真实耗时**：记录真实墙钟 `duration_ms`，不要人为扣减 OS 调度“平均误差”。

---

## 5. 通用化与可靠性硬要求

1. **禁止硬编码业务常量**
   - 不写死设备 IP、端口、进程名、默认账号密码、组件名或 `s1.xxx` 类旧别名。
   - 连接目标优先顺序：`params` 显式值 → 已连接资源 `ctx.resources` 属性 → 缺失时返回明确 `StepResult(ok=False, passed=False, error="...")`。
2. **必须支持取消（`ctx.cancel_token`）**
   - 任何循环、扫描、批量请求、长等待、多轮参数快照，每次迭代前都检查：
     ```python
     if getattr(ctx, "cancel_token", None) is not None and ctx.cancel_token.cancelled:
         break
     ```
   - 禁止用 `time.sleep()` 死等，改用 `ctx.cancel_token.wait(seconds)`。
3. **环境变量与接口库联动**
   - 导出/写入项目 `interfaces/*.json` 时，优先写入 `env = str(params.get("env") or getattr(ctx, "env", "") or "").strip()`，以便按环境严格隔离。
   - 复用核心工具 `load_project_interface` / `save_project_interface` / `default_root_dir`，不要绕过安全路径校验（`_safe_child`）。
   - 参数/属性键名保持单一真源（如 `"组件名.属性名"`），不要同时输出两套互相打架的别名。
4. **对原生 Flow 友好（清晰分工）**
   - **Flow 负责**：循环（`for_each` / `loop` / `while`）、条件分支（`control.branch`）、断言、失败策略、钩子（`setup` / `teardown`）、状态快照与回滚。
   - **插件负责**：底层协议收发、异步日志解析、并发/采样、复杂多源 diff。
   - **`output_var` 必须结构化**：返回清晰的字典/列表（如 `{"ok": ..., "value": ..., "logs": [...]}`），方便下游节点通过 `save_as` + `{{var.field}}` 与 `control.branch` 直接引用判断。
5. **零额外重量级依赖**
   - 优先使用 Python 标准库（`socket`、`struct`、`urllib`、`json`、`concurrent.futures` 等）；确需第三方依赖时在独立插件包的 `pyproject.toml` 中声明，不要强加给微内核。
   - **Windows 路径/编码安全**：文本读写显式指定 `encoding="utf-8"`；对接旧设备 GBK/GB18030 报文时在插件协议层完成解码。
   - **绝不泄露敏感信息**：不要在报错、返回值或附件中明文打印密码、Token 或 Cookie。

---

## 6. 交付前自检清单

在提交或启用新插件前，逐项确认：

- [ ] **目录归属正确**：通用插件在 `scptest/plugins/<name>/`；专用/硬件插件在独立包并声明 `entry_points`。
- [ ] **零硬编码**：无固定实验 IP、端口、进程名、默认密码或业务分类词。
- [ ] **动态发现零报错**：`PluginRegistry` 加载后 `load_errors == []`，出现在 `/api/plugins` 的 `packs` 与 `steps` 中。
- [ ] **Schema 完整**：每个参数与资源字段都有准确中文 `title`、`type` 与合理 `default`/`enum`。
- [ ] **取消响应**：循环/长操作已检查 `ctx.cancel_token.cancelled`。
- [ ] **结构化输出 + Fail-Closed**：`output_var` 可供下游 `control.branch` 直接引用；正反对照组都能正确判 `passed=True/False`。
- [ ] **单元测试齐全**：
  - 使用本地回环模拟服务（HTTP / TCP / UDP / Modbus Mock）验证真实收发，不只测空函数；
  - 覆盖正向通过、反向失败（状态码/内容不符/非法输入）以及 `cancel_token` 中断；
  - 若协议返回字段变更，**同步更新单测 Mock**。
- [ ] **核心与插件测试全绿**：
  - 核心：`.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"`
  - 独立插件：在插件目录或用核心 `.venv` 跑 `discover -s <plugin>/tests -p "test_*.py"`
