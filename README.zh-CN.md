# Agent Workflow Orchestrator (AWO)

[English](README.md) | 中文

让多个 AI 一起写代码或做科研时，最怕三件事：没经同意就乱改文件、干活的 AI 自己说“完成了”其实没测过、任务一多状态全乱。**AWO 是一套本地多智能体工作流编排与验收引擎**：让一个 AI 负责规划，另一个负责执行，再由独立的审核者对照证据盖章验收——**流程和权限约束都由本地脚本与状态记录控制，不依赖模型自觉遵守**。

> AWO 可以完全独立使用，也可以搭配 [MAID](https://github.com/cgy0071/MAID) 这类项目秘书一起用。

## 核心工作流

![从请求到独立审核](docs/images/workflow-overview.zh-CN.svg)

你只需定好目标和允许修改的范围。**Planner（规划者）**把需求拆成清晰的任务书，向 **Executor（执行者）**只派发一次；后台脚本低成本盯住交付进度；交付完成后，**Reviewer（审核者）**独立检查测试与证据，给出**通过、返工或拒绝**的结论。互不依赖的任务可以并行，有先后依赖的步骤必须等前置审核通过才会启动。

## 让 AI 帮你一键部署与体验

不用自己手动敲命令。把下面这段话直接发给你的本地 AI 助手（Codex、Claude Code、Antigravity CLI (agy) 或 Cursor），1 分钟跑通离线演示（不耗任何模型额度）：

~~~text
请按 agent-workflow-orchestrator 仓库里的 docs/setup.zh-CN.md 帮我部署并体验。
先检查本机的 Git、Python 3.10+ 和已安装的 AI 客户端；问清楚我要装在哪个目录，只在新子目录里使用手册指定的正式版本。
装完后只运行 demo_scheduler.py 和 workflow_control.py status 跑一遍离线演示（把演示状态写到新的临时目录）。
不要改动我现有的项目、账号或密钥，不要发起付费模型调用或真实派工。
最后告诉我演示结果和下一步该怎么接管我自己的项目，等我决定。
~~~

## 架构与可选模块

![客户端、知识授权、状态面板和通知分别接在哪里](docs/images/integrations-overview.zh-CN.svg)

AWO 的各个模块围绕核心台账解耦设计，你可以按项目需要逐步启用：

### 1. 多角色编排与独立审核
把规划、执行和审核拆成独立职责，支持单任务、串行依赖和并行任务图（DAG），从机制上杜绝“执行者自己给自己验收”。在 Codex 中输入 `$agent-workflow-orchestrator`（或在 Claude Code 中输入 `/agent-workflow-orchestrator`），用自然语言给出目标和范围即可启动：

```text
给本仓库的 /users 接口加分页，只能修改该接口和相关测试。
可以派发一项任务、监控并审核证据；审核后停下，不要推送。
```

### 2. 隔离工作区与本地合并队列
每项代码任务在独立的 Git worktree 中运行，多任务并行互不踩踏。审核通过的改动进入本地合并队列，严格区分**“已验收”**和**“已合并”**，遇到冲突或目标分支变化会明确拦截，不会悄悄覆盖你的工作区。

![从并行修改到本地合并](docs/images/workspace-merge.zh-CN.svg)

### 3. 低成本后台监控与可视化状态面板
后台监控脚本只读取本地回执，不让大模型反复重读聊天记录，几乎不消耗额度。想看全局进度时，直接让 Planner 打开状态面板，或双击根目录下的 `dashboard.cmd`（Windows）/ `dashboard.command`（macOS）；默认只读，按需可加 `--allow-manage` 开启带二次确认的管理台。

![本地面板显示任务与审核状态](docs/images/dashboard-overview.png)

### 4. 多客户端适配（角色与工具解耦）
Planner、Executor 和 Reviewer 可以自由混搭不同客户端（如 Codex、Claude、Pi、OMP 或可选 Herdr 分屏），不用为了协作被迫全换成同一个工具。每个客户端的能力按实际版本核验，详见[适配器说明](references/harness-adapters.zh-CN.md)。

### 5. 项目知识库、免 ID 主题检索与术语表约束
支持只读提取本地 Markdown / Obsidian 笔记和文本型 PDF（保留原位置与页码，绝不改动源文件）；无需记住文档编号，直接按主题模糊搜索获准资料。支持中英双语扩展、项目级专业术语表与易混词拦截，也支持接入兼容 `/v1/embeddings` 的本地或在线向量服务；**权限过滤永远先于排序，撤权后立即拒读**：

```powershell
python -B scripts/awo_project.py materials --state <状态目录> --project-root <项目目录> --token-file <凭据> --query "想了解推理吞吐量" --top-k 3 --strict-glossary
```

![按主题找片段，凭出处核对](docs/images/knowledge-search.zh-CN.svg)

### 6. 外部收件箱与主动提醒
外部聊天渠道可通过 `owner_intake.py` 把签名请求送入收件箱供 Planner 审阅；当执行者遇到权限弹窗、卡住或交付待审核时，可通过 `owner_notify.py` 按授权主动向文件、Webhook 或命令推送提醒。

## 直接跟 AI 怎么说

学习和选段使用 MAID 的学习入口；其他操作可直接使用 AWO。

| 我想做什么 | 可以直接这样说 |
|---|---|
| 找到本机工具 | 帮我扫描本机的原生 CLI，生成一份私用的 `lanes.json`。如果文件已存在，就列出可用通道，不要覆盖。 |
| 只学习，不派工 | 单独打开知识库。我已懂缓存命中，想学什么时候该淘汰缓存项。把有出处的原文和你的解释分开，最后出一道自测题。不要派工。 |
| 把原文带入草案 | 用我选中的那段原文，不要用你的类比。先确认目标任务有权读取，再给我看带出处和位置的草案，先别执行。 |
| 按主题找资料并指定通道 | 帮我查有权读取的缓存性能测试报告，先让我选依据，再为我指定的执行通道起草任务。只允许修改 `src/app.py`，等我确认后再派工。 |
| 看结果，按意见返工 | 给我看结果卡：改了什么、测了什么、还差什么？是刚交付，还是已通过审核？如果审核要求返工，只为列出的问题准备新一轮，并保留上次意见供我对照。 |
| 接手中断的任务 | 先只读查看最后回执和未提交改动，告诉我原执行者还能不能写。列出现在可选的做法：继续、我手动接手，或换通道重派。等我选。 |

## 日常任务：从找资料到接手

从 AWO 仓库根目录运行。先用 `python -B scripts/awo_project.py discover-cli` 查看本机 CLI；要创建私有通道配置，加 `--write-lanes lanes.json`。这不会派工。

按主题查资料，无需文档 ID：

`python -B scripts/awo_project.py materials --state STATE --project-root PROJECT --doc-token DOC_TOKEN_FILE --kb-token TASK_TOKEN_FILE --task TASK_ID --query "inference latency" --top-k 3`

先按权限筛选，再排序并返回出处。在 [MAID](https://github.com/cgy0071/MAID) 中可用 `maid.py study` 学习并选段，或用 `request --query` 生成证据草案；普通任务可用 `request --lane` 选执行者。

以下操作接在 `python -B scripts/awo_app.py` 后；THREAD 为本次运行目录。

| 命令参数 | 何时使用 |
|---|---|
| `prepare --thread THREAD --spec spec.json` | 先准备索引中的运行；要带入引用，运行配置须有证据读取授权（`evidence_route`）。 |
| `start --thread THREAD --confirm-execute --draft draft.json --draft-digest SHA256` | 核对选段后，填入刚才看到的 `draft_sha256` 才确认派工。 |
| `status --thread THREAD` | 查看改了什么、查了什么、还剩什么；交付、审核通过、合并分别显示。 |
| `session --thread THREAD --action records` | 先找交付记录和工作区；只有绑定的会话支持时，才将 `records` 换成 `focus` 或 `resume`。 |
| `rework --thread THREAD` | 审核要求返工时，按意见准备关联尝试。用 `status --rework-attempt` 查看，用 `start --rework-attempt --confirm-execute` 派工。 |
| `recover --thread THREAD` | 中断后先查看最后回执、工作区改动和当前允许的接手动作。 |
| `recover --thread THREAD --handoff reassign --state-version VERSION --lanes lanes.json --reassign-lane LANE --recipient LANE --confirm-execute` | 使用刚查到的状态版本和可用替代通道。此步只准备接手；先用 `status --handoff-attempt` 核对，再决定是否启动。 |

## 五条不可逾越的安全底线

1. **配置不等于授权**：写进配置文件不会自动派工、发通知或连续运行，必须由你明确同意。
2. **交付不等于验收，验收不等于合并**：窗口空闲或退出码为 0 都不是完成，审核通过也不会擅自推送代码。
3. **每项任务只派发一次**：发送结果不确定时只记录异常等你排查，绝不盲目重发，也不代点权限弹窗。
4. **单一控制者，严禁自审**：切换控制窗口后旧窗口立即失效；干活的执行者绝不能审核自己的交付。
5. **外部消息只是参考资料**：外部渠道发来的消息不能直接授权开工。

## 深入阅读

### 上手与实操
- [手动安装、Windows 便携版与完整文档索引](docs/setup.zh-CN.md)
- [面向已有仓库的项目入口（准备、独立审核、本地落地与恢复）](references/project-entry.zh-CN.md)
- [第一次真实模型联动指南](references/first-real-run.zh-CN.md) ｜ [Git worktree 代码闭环](references/worktree-code-loop.zh-CN.md)
- [窗口绑定、切换控制者与异常恢复](references/setup-and-switching.zh-CN.md)

### 核心模块指南
- [角色分工](references/roles.zh-CN.md) ｜ [任务与审核模板](references/task-and-review.zh-CN.md) ｜ [任务状态机](references/task-state-machine.zh-CN.md)
- [后台监控、可视化状态面板、提醒与外部收件箱](references/monitoring.zh-CN.md)
- [多客户端适配器（Codex / Claude / Pi / OMP / Herdr）](references/harness-adapters.zh-CN.md)
- [项目知识检索、双语扩展与术语表](references/material-packets.md) ｜ [知识治理 API](references/awo-knowledge.zh-CN.md)

### 排错与版本记录
- [Windows 测试与发布排错指南](docs/troubleshooting-windows.zh-CN.md)
- [更新记录（CHANGELOG）](CHANGELOG.zh-CN.md)

对于控制器已验收的原生 V2 任务，可运行 `python -B scripts/workflow_control.py --state STATE procedure-candidate --task TASK` 输出 JSON 流程草案。命令以只读方式打开账本，核验独立评审并重新计算交付物摘要。流程依据已核验的交付文件名选择适用于源代码、Python 回归测试、文档或表格数据的预定义步骤，不含任务原文或路径，也不会安装或执行技能。

## 秘书收件与签收

秘书使用仓库命令（不要另写监听脚本）：`python scripts/awo_project.py inbox wait --dir INBOX --archive INBOX/read`。默认在本地等待一份 UTF-8 Markdown 或 JSON 简报，签收入档后返回内容，再调用即可等待下一份。收件箱和归档目录须在支持硬链接的同一文件系统。发送方用唯一文件名，从临时文件原子改名投递。退出码 0 表示已签收，1 表示超时，2 表示错误。归档可用于找回已签收但未播报的简报。
