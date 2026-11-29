# Power Design Toolkit — Agent 执行工作流与任务手册

> 适用仓库：`power-design-toolkit` (`LLC_TOOLS`) · 基线提交：`522e75c`（v9.9.0）  
> 定位：供编码 Agent（Codex / Claude Code / Gemini 等）直接读取并按阶段执行的标准作业手册。本文档**原地维护**，不追加历史流水账；状态变更直接覆盖对应条目。

---

## 1. 工程红线（Hard Invariants，违反即驳回）

1. **单一确定性内核原则**：Desktop GUI、CLI、Web/FastAPI、MCP 与 C99 导出必须复用同一套 Python 物理/控制内核，禁止在前端、API 或导出层重写公式。
2. **精确离散控制语义**：`H(z) = (b0 + b1 z^-1 + ...) / (1 + a1 z^-1 + ...)` 系数必须原样透传至频域分析、时域仿真、会话保存与 C99 导出，禁止静默重拟合为 PI/PID 或二次 S→Z 离散化。
3. **证据分级不可混淆**（见 `docs/ENGINEERING_VALIDATION.md`）：
   - `Python 回归` ≠ `开关级仿真关联` ≠ `实机硬件验证`。
   - 任何未证实项必须保持 `UNKNOWN` / `PARTIAL` / `NOT_PROVEN` 与 `verified_for_hardware=false`，禁止通过放宽容差、删除断言或跳过用例来换取绿灯。
4. **源码归属与失效保护**：参数/拓扑/采样率/控制器变更后，必须立即作废旧结果、候选方案与导出权限；重开会话文件仅视为历史记录，必须重算后方可 Apply 或导出当前报告。
5. **跨平台与 UI 约束**：
   - 禁止将 `FigureCanvas` / 原生绘图画布直接放进整页 `QScrollArea`（已有原生重绘崩溃历史）；仅滚动参数区，画布区独立布局，并在 `1280×720` 下验证无裁剪。
   - 文本读写显式使用 `encoding="utf-8"`；路径拼接使用 `pathlib.Path`。
6. **禁止越权操作**：未经用户明确确认，禁止修改版本号、打 Git Tag、触发发布工作流、或强制 `git push`。

---

## 2. 标准 6 步 Agent 执行闭环

每个任务包（Workstream / Ticket）必须按以下 6 步闭环执行：

### Step 1：同步与上下文盘点
- 执行 `git status` 与 `git log -n 5`，确认当前分支干净且不覆盖未跟踪文件。
- 阅读目标模块源码、对应测试及 `docs/` 中的边界文档，列出受影响文件清单。

### Step 2：方案冻结（修改代码前）
- 在动手前明确 4 项内容：
  1. **目标边界**：本次要解决什么、**明确不声称解决什么**；
  2. **接口/数据契约**：新增或变更的字段、单位（SI）、异常与边界条件；
  3. **回归与反例计划**：正向用例 + 独立公式/oracle 对拍 + 至少 2 个负向反例（超量程、失稳、格式非法、过期状态拒导出等）；
  4. **风险点**：若涉及架构权衡、公开 API 破坏性变更或物理假设取舍，先暂停并向用户列出选项确认。

### Step 3：最小闭环实现
- 遵循小步修改原则，先改内核与契约，再接 UI / CLI / MCP / Web 消费者，最后补导出与会话序列化。
- 不顺手重构无关文件，不引入未批准的新第三方依赖。

### Step 4：多层次验证（必须实跑，禁止口头推理）
按改动范围执行对应门禁，并记录**精确命令、通过/跳过/失败数与当前 SHA**：

| 改动类型 | 必跑命令 |
|---|---|
| 模块单测（快速闭环） | `pytest <target_tests> -q` |
| 无头 GUI 回归 | `QT_QPA_PLATFORM=offscreen pytest <gui_tests> -q` |
| C99 导出/代码生成 | 运行对应 `power_codegen` / 拓扑 C99 测试（需真实宿主编译器编译并执行 float32 对拍） |
| MCP / Agent 接口 | `pytest power_agent/tests -q` |
| Web / FastAPI 接口 | `pytest webapp/tests backend/tests -q` |
| 开关级 SPICE 闭环 | 仅在改动 `power_sim/` 时运行 `pytest power_sim/tests -q`（需本机可用 `libngspice`） |
| 静态检查 | `ruff check <changed_files>` |

### Step 5：写-审隔离（Independent Review Pass）
- 完成实现与自测后，启动**独立审查视角**（新会话或只读审查子代理）核对 `git diff`：
  - 是否存在公式重复、单位混用、静默降级、未作废的缓存/导出权限；
  - 是否存在“用实现代码拷贝充当测试 oracle”的伪测试；
  - 边界文档是否如实标注了剩余限制。

### Step 6：收口交付
- 原地更新对应 `docs/` 与 `CHANGELOG.md`（不新建冗余日期日志）。
- 提交清晰的原子 commit（Conventional Commits 风格，如 `feat(mcp): ...` / `fix(vienna): ...`）。
- 向用户汇报：**变更文件清单 + 实测命令与结果 + 剩余已知边界**。

---

## 3. 待执行任务池（按推荐优先级排序）

> 使用方式：每次只派发 **1 个任务包** 给 Agent，完成后验收再进入下一个。

### W0：仓库整洁与 v9.9.0 文档收口（✅ 已完成）
- **结果**：
  1. 已对齐 [README.md](../README.md)、[CHANGELOG.md](../CHANGELOG.md) 与 [pyproject.toml](../pyproject.toml) 的 `v9.9.0`（`2026-10-22`，`2bf8f6e` / Run `39421045389`）发布状态表述，移除 `Unreleased` / `Release paused` / `9.9.0-dev` / `pending` 等发布前措辞，保留通用自动发版门禁暂停与全部工程边界声明；
  2. 已删除确认清理的 12 项未跟踪历史残留（会话导出 HTML、`uv.lock`、v9.5 废弃证据/漏感草案与已失效单测、早期 C2C/ChatGPT MCP 临时适配层），并将 `pi-session-*.html` 加入 `.gitignore`。

### W1：MCP / Agent 工具集全量扩展（预计 2–3 天，高杠杆）
- **背景**：当前 `power_agent/mcp_server.py` 仅覆盖 LLC 及通用 FRA/C99，桌面端已完备的 PSD、PFC、DAB、磁件库与多谐波 PR 尚未对 Agent 开放。
- **目标（按子阶段拆分）**：
  - **W1.1 Power Stage Designer MCP**：暴露拓扑列表、稳态分析、参数建议与环路分析（直接调用 `power_stage_design` 内核）。
  - **W1.2 PFC / DAB MCP**：暴露 TTPL、Vienna、三相两电平 dq 与 DAB TPS/SPS 的稳态与小信号环路分析接口。
  - **W1.3 磁件库与多谐波 PR MCP**：暴露 TDK 磁芯/骨架检索、CSC 粉芯检索与多谐波准 PR 离散系数/C99 导出。
- **验收标准**：
  - 每个工具均附带 Pydantic 严格入参校验、SI 单位说明与显式 `verified_for_hardware=false`；
  - `pytest power_agent/tests -q` 全绿，且包含至少 1 个端到端 MCP 调用回归和非法入参反例；
  - 同步更新 `docs/AGENT_MCP.md`。

### W2：控制工作区物理与建模缺口补齐（按拓扑独立拆分）
- **W2.1 Vienna PFC 物理一致性与 lifted 模型**（参考 `docs/VIENNA_LOOP_WORKSPACE.md`）：
  - 将时域工频求解器的母线更新与小信号模型的铜损/电感储能链对齐，并同步 Bode 计算/PWM 延时；
  - 补齐母线外环 lifted 多速率模型与参考前馈；
  - （可选独立子项）新增 Vienna `dq` 控制器与调制运行时。
- **W2.2 DAB 双向功率、ZVS 判据与采样链升级**（参考 `docs/DAB_CONTROL_WORKSPACE.md`）：
  - 支持负向功率指令（双向能量流）与可选原始相移/电流内环；
  - 补齐基于 `Coss`/死区电荷平衡的 ZVS 边界判据；
  - 对齐 LLC/TTPL 级别的模拟前端、SOC 孔径与分数拍 EOC/PWM 时序。
- **W2.3 三相两电平 PFC 弱电网 PLL 耦合分析**（参考 `docs/THREE_PHASE_DQ_WORKSPACE.md`）：
  - 扩展考虑 PLL 动态与弱电网阻抗的 dq 耦合小信号稳定性/阻抗扫描模型。
- **验收标准**：
  - 每个物理模型必须有独立数值/解析 oracle 对拍测试；
  - 对应 `QT_QPA_PLATFORM=offscreen` GUI 回归 + `1280×720` 布局无裁剪 + C99 宿主编译对拍全绿；
  - 原地更新对应 `docs/*_WORKSPACE.md` 与 `docs/CONTROL_FANOUT_MATRIX.md`。

### W3：Guided System Design 扩展与桌面体验完善
- **W3.1 Guided 拓扑适配器扩展**：按序将 DAB、Vienna、两电平 PFC 及 PSD 常用拓扑接入 8 步向导，并支持向导定义本身的持久化重开（参考 `docs/GUIDED_LOOP_VALIDATION.md`）。
- **W3.2 LLC Solution Map 布局裁剪修复**：修复 `docs/CONTROL_FANOUT_VALIDATION.md` 中记录的 `1280×720` 下 `solution_map_install.py` / `digital_loop_view.py` 预览区高度裁剪问题，并补全完整父容器可见性回归测试。
- **W3.3 Power Stage Designer 多语言（i18n）补全**：补齐 `en` / `ja` / `ko` 文案映射与切换回归测试。

### W4：Web/API 同步与 shared-ngspice 闭环扩展（中长期）
- **W4.1 Web/FastAPI 扩展**：在 `webapp/app.py` 逐步暴露 PSD、PFC、DAB 与磁件查询端点（复用内核，不重写算法）。
- **W4.2 shared-ngspice 开关级闭环**：将当前仅覆盖 LLC 与单相 TTPL 的开关级闭环验证扩展至 DAB 或三相 PFC。

---

## 4. 派发给 Agent 的标准指令模板

复制以下模板，替换 `<任务编号>` 即可直接启动 Agent：

```text
请先阅读 docs/AGENT_WORKFLOW.md，严格遵守其中的工程红线与 6 步闭环流程。
本次执行任务：<任务编号，例如 W1.1 或 W3.2>。

要求：
1. 先输出你的【Step 2 方案冻结】（目标边界、接口契约、正反例验证计划、待确认权衡项），等待我确认后再改代码；
2. 若无需要决策的歧义项，直接按最小闭环完成实现、实跑对应 pytest 与静态检查；
3. 完成后执行一次独立审查视角自检，列出：变更文件清单、实测命令与通过数据、以及尚未覆盖的明确边界；
4. 未经我同意，不要修改版本号、打 tag 或 push。
```
