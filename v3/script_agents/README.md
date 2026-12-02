# script_agents —— 脚本生成子系统

与 `v3/ann_agents`（训练）、`v3/ann_predict`（预测）平级的独立子系统，State 完全隔离。
设计源头是 `v3/docs_开发日志/预测与脚本智能体设计.md` **第二部分**，但已有多处决策改写
（§〇 列全），**以本文件为准**。

本文件只定稿**模块边界与对外契约**——供开发时对齐，不重复设计文档的论述。

---

## 〇、对设计文档的改写（先看这节，否则会照着过期方案做）

| 议题 | 设计文档原方案 | 现行决策 | 日期 |
|---|---|---|---|
| exe 打包 | 本地 PyInstaller 打 .exe | **否决**，改交 zip（§一） | 2026-07-30 |
| think 打字机 | 本期不做 | **要做**（intake + review 两处，§九） | 2026-08-02 |
| 意图判定 | intake LLM 直接判，不打断 | **interrupt 跟用户确认需求理解**（§四） | 2026-08-02 |
| skill | 只有静态 `script_excel_tool.md` | **每次生成任务专属 skill**（§五） | 2026-08-02 |
| 评审失败 | 只有 retry 三件套 | 修 3 次不过 → **总结教训 → 重生成 skill v3**（§六） | 2026-08-02 |
| `oneshot` / `tool` 二分 | 两种模式硬约束不同 | **取消二分**，全按 tool 标准（§三） | 2026-08-02 |
| 交付形态 | oneshot 交结果 / tool 交 zip | **统一交一个 zip**（§七） | 2026-08-02 |
| zip 内容 | .py + result/ + 运行.bat + requirements.txt + 使用说明.md（9 节长文） | **只留 result/ + .py + 说明.txt**（十几行，结果优先）（§七） | 2026-08-03 |
| 基座 skill 业务段 | 一个 `split_by_dept` 实现（=只教了"拆表"一种形状） | **四种形状骨架并列，选一个展开**（§十五） | 2026-08-05 |
| 能覆盖的需求范围 | 拆表/合表/去重/格式转换 | **+分组汇总出新表、加计算列、清洗**（§十五） | 2026-08-05 |
| 教训落盘字段 | skill / lesson / thread_id / task / created_at | **+6 个元数据字段**（为后期 RAG 埋数据，§十六） | 2026-08-05 |

---

## 一、核心原则

**LLM 生成的代码只在 Daytona 沙箱执行，宿主机永不执行。** 与 analysis / mining 同一条安全基线。

### ⛔ 已否决：PyInstaller 打 .exe（2026-07-30，用户决策）

否决理由不是"省事"，而是：**PyInstaller 依赖分析要 `import` 目标脚本 → 模块级代码在宿主机
真实执行**。这会让 script_agents 成为全项目唯一一处"LLM 生成的代码在宿主机执行"的地方
（analysis/mining 的生成代码全程只在沙箱跑，宿主机从不碰），需要三层防护才敢做。
砍掉打包，这个特例就不存在了。

若未来有人想重新引入打包，必须先解决"宿主机 import 未知代码"这一条，而不是只做静态检查
——静态检查可绕过，`__main__` 守卫也只是把风险压小、不是消除。

**已知代价**：脚本本身要求用户机器上有 Python。`说明.txt` 写明这一条并给下载地址。

但注意（2026-08-03 修正）：这个代价**只落在"以后自己重复跑"上**，不落在本次交付上
—— zip 里的 `result/` 是这次真实数据跑出来的结果，零依赖、打开就能看。原先的
`使用说明.md` 把装 Python 摆成整个交付物的前提，那是**呈现问题不是能力问题**，
已在 §七 修正。彻底去掉依赖的路径（自带便携 Python）也记在 §七。

---

## 二、流程（2026-08-02 定稿）

```
script_intake      需求结构化（LLM + think）→ interrupt 跟用户确认理解
  → script_plan    输入输出规格 / 处理步骤 / 依赖白名单（LLM）
  → script_skill_gen  生成任务专属 skill（LLM，注入历史教训）
  → script_codegen 生成脚本（LLM，注入 skill + 教训 + 重试反馈）
  → static_review  ★确定性：语法 / 黑名单 / 白名单 / __main__ 守卫 / argparse 契约
  → sandbox_verify 沙箱执行 3 遍：真实 / 缺列变体 / 空表变体
  → script_review  评审（LLM + think）：结果对不对、合不合需求、够不够鲁健
  → deliver        确定性组装 zip（脚本 + 结果 + 说明）
  → script_memory  沉淀教训
```

回边（§六 详述）：
- `static_review` / `sandbox_verify` 失败 → `script_codegen`（`code_retry`）
- `script_review` 打回 → `script_codegen`（`review_retry`）
- 任一计数超限且本次还没重生成过 skill → **`script_skill_gen` 出 v3**，计数归零
- skill 已重生成过仍不过 → `global_iteration` 兜底（§六 末的降级/终止分流）

### 目录结构

```
v3/script_agents/
  __init__.py
  README.md                本文件（边界与契约）
  state.py                 ScriptState（TypedDict, total=False）
  config.py                script_config（对齐 ann_agents/config.py 的 @property 风格）
  models.py                ScriptSpec / VerifyResult / ScriptReviewVerdict / DeliverResult
  agents/
    script_intake.py       需求结构化（LLM，structured output）+ think + interrupt 确认
    script_plan.py         输入输出规格 / 处理步骤 / 依赖白名单（LLM）
    script_skill_gen.py    生成任务专属 skill（LLM，注入 memory/lessons）
    script_codegen.py      生成脚本（LLM，注入 skill + 教训 + 重试反馈）
    static_review.py     ★确定性检查（本子系统的安全闸）
    sandbox_verify.py      沙箱执行 3 遍（真实 / 缺列 / 空表）
    script_review.py       LLM 看 stdout + 产物（含鲁健性维度）+ think
    deliver.py             确定性组装 zip
    script_memory.py       沉淀教训（确定性，对齐 mining_memory）
  graph/script_graph.py    编译图（create_script_agent）

v3/skills/script_excel_tool.md   基座 skill（通用失败模式，供 script_skill_gen 参考）
```

`deliver.py` 是纯确定性组装（取回沙箱产物 / 写 .bat / 打 zip），不调 LLM。
**没有 script_packager.py** —— 打包已否决（§一）。

---

## 三、⛔ 已取消：`oneshot` / `tool` 二分（2026-08-02，用户决策）

设计文档与本文件旧版把 `script_mode` 定成**硬约束差异**（输入路径 / 验证遍数 / 评审维度 /
交付主体四处不同）。**已取消，`ScriptSpec` 里不要有 `script_mode` 字段。**

取消的直接原因：统一交 zip 后，用户换文件重复跑靠命令行传路径
（`python xxx.py 你的文件.xlsx`），**只有脚本是 argparse + `sys.argv[1]` 时才有意义**。
而旧契约让 oneshot 用"沙箱内固定路径常量"—— 两者直接冲突。
（2026-08-03 交付物精简掉了 `运行.bat`，这条理由不受影响：入口从"拖到 bat 上"
变成"命令行传参"，对 argparse 的依赖没变。）

现行统一标准（原 tool 标准）：

| 项 | 统一要求 |
|---|---|
| 输入路径 | **必须 argparse + 拖拽兜底（`sys.argv[1]`）** |
| 沙箱验证 | **3 遍**：真实文件 / 缺列变体 / 空表变体 |
| 评审维度 | 结果对不对 + 合不合需求 + **鲁健性** |
| `__main__` 守卫 | 必须（§八③） |
| 交付 | 统一 zip（§七） |

**为什么不是"保留二分只影响验证严格度"**：少一个分支 = 少一半测试组合，
也少掉一堆"这需求该判哪种模式"的边界判断。多跑两遍沙箱对脚本是几秒的事
（不是训练那种分钟级开销），省不出什么。

**三遍验证是本子系统最有价值的验证增量**：用户之后会喂**从没见过的文件**，
"沙箱里用当前这个文件跑通"证明不了下个月的文件也能跑通。

变体合成是**确定性**的（不调 LLM）：
- 缺列变体：删掉 `ScriptSpec.required_columns` 的首列
- 空表变体：只保留表头，0 行数据

判定标准不是"跑成功"，而是**优雅报错**：可读中文提示 + 非零退出码，
不能是裸 traceback，也不能静默产出错误结果。

---

## 四、需求确认 interrupt（新增第 5 种 kind）

`script_intake` 把需求结构化后**不直接往下跑**，而是把理解摊开给用户确认。

**确认的是结构化的需求理解**（不是"你要 oneshot 还是 tool"——二分已取消）：
输入列、处理步骤、输出形态、依赖。让用户看见"我以为你要的是这个"。

**为什么是 interrupt 而不是 clarify**：clarify 是无状态重来（适用于"连文件都没传"）；
这里文件已上传、已画像，重来要用户重传，故必须原地暂停。
判据沿用 `docs_开发日志/中断与终止设计.md` §一：昂贵工作开始前能判定的用 clarify，
已经跑到一半的用 interrupt。

事件契约（对齐已跑通的 `missing_target` / `pick_model`）：

```
kind        confirm_requirement
question    给用户看的话术（可直接显示）
summary     结构化需求理解（前端渲染成可读清单/表格）
              { input_columns[], steps[], output_desc, deps[] }
thread_id   resume 必须原样带回
intent      "script"
resumable   true
```

resume_value 二选一：
```json
{"action":"confirm"}
{"action":"revise","feedback":"用户的修正意见（自然语言）"}
```

`revise` 后回 `script_intake` 重新结构化（带上 feedback），**循环上限 3 次**
（沿用 `confirm_target` 的 `_MAX_CONFIRM_ROUNDS` 做法），超限则按最后一版理解继续
并发一条 `progress` 说明。

> ⚠️ 这是全项目第 5 种 interrupt kind（前四种：`ambiguous_intent` / `missing_target` /
> `pick_model` / `invalid_input`）。`main.py` 的 `_resumable_agent` 要加 `"script"`
> 映射，否则 resume 找不到图。

---

## 五、任务专属 skill（2026-08-02 决策：每次都生成）

`script_skill_gen` **每次任务都生成一个专属 skill**，不做"先查有没有能复用的"。

### 落盘与命名

```
skills/generated/script/{date}_{short_tid}/{skill_name}.md
```

- 复用 `skill_gen_agent` 的日期+thread 子目录惯例
- **不写进 `skills/_registry.json`**：注册表是给 `skill_loader` 做动态发现与**复用**的，
  而任务专属 skill 定义上不复用，登记进去只会让注册表膨胀成一堆一次性文件。
- 重生成版本（§六）在同目录递增 `_v2`，可复用 `skill_gen_agent._next_version_name` 的
  版本号推导，但**版本递增是 thread 内的事**，不跨任务。

### ★ 跨任务学习只剩 `memory/lessons/` 这一条通道

skill 不复用带来一个必须正视的后果：**上一个任务踩的坑，不会通过 skill 复用传到下一个任务。**
唯一的传递通道是 `memory/lessons/` —— `script_skill_gen` 生成时注入
`get_lessons_for_stage("script_codegen")`，`script_memory` 结束时往里写。

所以在本子系统里，**lessons 的质量比在 analysis 侧重要得多**（那边还有共享 skill 兜底，
这边没有）。`script_memory` 要写的是可迁移的教训（"合并单元格要先 ffill"），
不是本次任务的流水账（"本次拆了 12 个 sheet"）。

> `memory/` 是**运行时目录**（`MEMORY_DIR = Path("memory")`，相对 cwd = `analysis_agent/`，
> 且已 gitignore），首次写入时才创建 —— 仓库里找不到它是正常的，不是漏了。
> 读侧 `get_lessons_for_stage` 对目录不存在有兜底（返回空列表），冷启动第一个任务
> 拿不到教训是预期行为。

基座 `skills/script_excel_tool.md` **尚不存在，需在 S2 写**（`script_skill_gen` 之前）。
它是 `script_skill_gen` 的参考素材（通用失败模式：路径 / 编码 / dtype / 合并单元格 /
日期解析 / 异常处理规范 / argparse 骨架），不是被复用的模板本身。

内容来源不要凭空编：优先照抄 `ann_classification.md` 的**结构**（章节 + 代码块铁律的写法），
失败模式条目从 `memory/lessons/` 与设计文档 §2.5 的清单起步。

---

## 六、重试与 skill 重生成（用户流程的核心）

两个计数器，分别对应两类失败（沿用 ANN 侧 `code_retry` / `review_retry` 的分法，
因为**修复提示词不同**：一个是"代码崩了看 traceback"，一个是"能跑但结果不对"）：

| 计数器 | 触发来源 | 上限 |
|---|---|---|
| `code_retry` | `static_review` 不过 / `sandbox_verify` 报错 | `SCRIPT_MAX_CODE_RETRY`=3 |
| `review_retry` | `script_review` 打回 | `SCRIPT_MAX_REVIEW_RETRY`=2 |

**任一计数器超限，且本次还没重生成过 skill（`skill_revised` 标志）**
→ 总结本轮失败教训（写 `memory/lessons/`）→ 回 `script_skill_gen` 出 `_v2`
→ 计数器归零，重新走 codegen。

这一条直接对齐 ANN 侧 `after_train_router` 的 `skill_fix` 逻辑
（"反复同错强烈暗示不是随机的代码生成问题，而是 skill 模板对某类数据有缺陷"），
可照搬其触发条件写法。**一次性**：`skill_revised` 置位后不再重生成，避免
"改 skill → 还是错 → 再改 skill"的无限升级。

### skill 已重生成过仍不过 → 按失败性质分流（★ 不要合并成一种处理）

| 失败性质 | 动作 | 理由 |
|---|---|---|
| `static_review` 始终没过 | **硬终止，绝不交付** | 这是安全闸。黑名单拦下的脚本要交到用户手上跑，交出去等于把闸门当没有 |
| 仅 `script_review` 质量不过（脚本能跑、静态检查通过） | **降级交付 + 留痕** | 用户可能明知不完美也想要个起点 |

降级交付必须留痕：`说明.txt` **开头**写"未通过完整评审的已知问题：…"，
且 `script_delivered` 事件带 `review_passed: false`。
两处都要 —— 事件关掉聊天窗口就没了，zip 才是长期留在用户硬盘上的那份。

> 留痕这条对齐预测侧 `invalid_input` 的 `force` 分支决策：
> 允许用户在有问题时继续，但**产物里必须看得出有问题**，否则这份东西流传出去看不出来。

死循环总兜底沿用 `global_iteration`（第三件套）。

---

## 七、交付契约（`agents/deliver.py`）

**统一交一个 zip**（2026-08-02 决策，取消 oneshot/tool 的交付差异）。
确定性组装，LLM 不参与。产物落 `output/{thread_id}/script/`：

```
output/{tid}/script/
  {脚本名}.py           生成的脚本
  result/               沙箱跑真实文件产出的结果文件（可能多个）
  {脚本名}.zip          ★ 主交付物，内容见下
```

zip 内容：

```
{脚本名}.zip
  result/                本次真实文件跑出的结果（既是交付物，也是"它确实跑通了"的证据）
                         ★ 零依赖：不装任何东西就能打开
  {脚本名}.py            主脚本（argparse：python xxx.py 你的文件.xlsx）——给重复跑用的
  说明.txt               十几行纯文本：结果在哪 → 想重复跑需要什么 → 降级留痕（§六）
```

### ★ 2026-08-03 精简（用户决策，别加回来）

原先还有 `运行.bat`、`requirements.txt`，以及一份九小节的 `使用说明.md`。砍掉的理由
**不是嫌多，是信息顺序错了**：老 `使用说明.md` 第三节就是"⚠️ 运行前提：需要本机安装
Python"，而"你的结果在 result/ 里"排在倒数第二节。用户一打开就以为整个交付物都得先
配环境才能用 —— 而事实相反，`result/` 零依赖，Python 只是"以后自己重复跑"才需要。

- `运行.bat` 一并砍掉：不自带便携 Python 的话，它里面必然要有 `where python` 检查 +
  首次 `pip install`，那是同一个问题的另一种形态（把配环境摆在最前面）。
- `requirements.txt` 就 pandas/openpyxl 两行，并进 `说明.txt` 的一行 pip 命令。
- `说明.txt` 用 **`utf-8-sig`（带 BOM）** 写：Windows 记事本按本地代码页猜编码，
  无 BOM 的 UTF-8 中文会显示成乱码。`.txt` 不像 `.md` 有编辑器兜底，用户多半就是
  双击用记事本打开。**读侧（`GET /script/artifact`）必须同样用 `utf-8-sig`**，
  否则 `readme_text` 开头多个不可见的 `﻿`。
- **降级警告块必须在 `说明.txt` 开头**：`script_delivered` 事件也带 `degraded`，
  但聊天窗口一关就没了，zip 才是长期留在用户硬盘上的那份。放末尾等于没写。
- **`argparse` 硬检查照旧必查**：换文件的入口从"拖到 bat 上"变成"命令行传参"，
  对 argparse 的依赖没变，只是理由换了说法。

如果哪天要做**真零依赖**，唯一可行的路是"沙箱下载 Windows embeddable Python +
`pip download --platform win_amd64` 的 wheel，装进 zip"—— 只下载解压、不执行任何
Windows 二进制也不执行 LLM 代码，绕开 exe 打包被否决的安全问题（§一）。
代价：zip 从几十 KB 涨到约 40MB。两个未验证前提：Daytona 沙箱能否访问 python.org
与 PyPI 的 win_amd64 wheel；embeddable Python 跑 pandas 要改 `python._pth`。

- 结果文件从沙箱取回：复用 `sandbox.run_code` + base64 中转，同 `sandbox_train._fetch_file_b64`
- 失败降级：zip 打不出来，至少把 `.py` 和结果文件单独交出去，别啥都不给
- **前端展示顺序：results 在前、zip/script 在后**（对接文档 §8.3①）

`GET /script/artifact/{tid}` 返回这些产物的 URL 清单（对齐 `GET /mining/model/{tid}` 的形态）。

**时序硬要求**：`deliver` 必须在 `script_review` 之后（含降级分支），不得为省时间前置——
行为已知才交付。

---

## 八、安全边界与脚本契约

打包否决后（§一），宿主机不再执行生成代码，安全面回到 analysis/mining 同一水平。
但下面三条**仍然要做**，只是归类变了 —— 前两条是真安全，第三条降为纯契约。

### ① 危险调用黑名单（真安全价值，**不要因为砍了 exe 就删**）

用户最终还是会在**自己机器上**跑这个脚本，而且现在统一是"可反复运行的工具"（§三），
运行次数只会更多。区别只是：风险从"我们在打包时静默执行"变成"用户主动执行、
且拿到的是可读源码"。**风险是延后 + 可审阅，不是消失。**

一个删库脚本在沙箱里跑通、评审说"符合需求"、然后交给用户双击 —— 这条链条必须被黑名单挡住。
它同时是 §六 "static_review 没过就绝不交付"那条硬终止的依据。

### ② import 白名单（依赖可控）

砍掉打包后不再为体积服务，改为保证：用户装得上、装得少、`说明.txt` 里那行
`pip install` 可信（照抄就能装上）。
超白名单的需求由评审打回，并在生成提示词里前置约束。

### ③ `if __name__ == "__main__":` 守卫（降级为工程契约）

**不再是安全措施**（没有宿主机 import 了），而是"给人跑的脚本要有正经 CLI"的工程契约：
被 import 时不该自己动起来，业务逻辑在 `main()` 内。

仍落两处：生成提示词 + `static_review` 硬检查（AST 查模块级语句类型）。提示词只是
"大概率遵守"，硬检查才是保证。

### ④ 检查实现细节（两条黑白名单）

**白名单**（模块粒度）：
`pandas` `numpy` `openpyxl` `xlsxwriter` `matplotlib` `datetime` `os` `sys` `json` `re`
`pathlib` `argparse` `math` `collections` `csv` `decimal` `itertools`

**黑名单**（调用粒度）：
`subprocess` `socket` `requests` `urllib` `shutil.rmtree` `eval` `exec` `compile`
`ctypes` `importlib` `pickle.loads` `__import__`

**注意粒度不同**：`os` 在白名单（脚本要 `os.path`），但 `os.system` / `os.remove` 在黑名单
——**按调用路径查，不是按模块查**。`syntax_checker.ast_syntax_check` 已有这套"点号路径匹配
而非子串包含"的写法（它靠这个避免了 `model.eval()` 与 `eval()` 的误伤），照它扩。

### ⑤ argparse 契约检查（原 tool 模式独有，现统一必查）

`static_review` 硬查：有 `argparse` 用法 + 有 `sys.argv` 兜底路径。
缺了它用户就只能改源码里的路径常量才能换文件（§三），属于交付物级别的失效，
不能只靠提示词。2026-08-03 砍掉 `运行.bat` 后**这条照旧必查**，只是理由从
"拖拽入口失效"换成"命令行传参失效"。

---

## 九、think 打字机（2026-08-02：要做）

两处，都有足够素材：

| 节点 | `stage` | 内容 |
|---|---|---|
| `script_intake` | `script_intake` | "我怎么理解你的需求" —— **在 interrupt 之前发完**，用户看完思考再确认（§四） |
| `script_review` | `script_review` | "观察产物 → 反思问题 → 决策通过还是打回" |

复用 `infra/streaming.py:stream_think(writer, text, stage)`。
调用它的节点**必须是 `async def`**（内部 `asyncio.sleep` 让出事件循环）。

⚠️ 顺序要求：`script_intake` 的 `think` → `think_done` 必须在 `interrupt()` **之前**完成。
前端"思考气泡"靠 `think_done` 收束，若先 interrupt，气泡会卡在"思考中"等到 resume——
这个坑前端侧已经踩过一次（见 memory `excel_addin_interrupt_think`）。

`static_review` 是纯静态规则检查，**明确不做 think**（同 `inner_review` 的既定判断，勿反复）。

---

## 十、复用清单（不要重写）

| 复用件 | 位置 | 用途 |
|---|---|---|
| `check_code` | `tools/syntax_checker.py` | AST 语法 + 危险调用基线（本子系统在其上加白名单/守卫/argparse 检查） |
| `DaytonaSandboxManager` | `infra/sandbox.py` | 沙箱建/传/跑（`run_code` 带超时保护） |
| `strip_code_fences` | `tools/code_sanitize.py` | 代码块提取 + dedent + 非 ASCII 兜底净化（**已提升，见下**） |
| `create_stage_agent` | `agents/stage_agent.py` | deepagent + skill 注入的 codegen 工厂 |
| `get_lessons_for_stage` | `agents/memory_agent.py` | 历史教训查阅（§五 的跨任务通道） |
| `_next_version_name` | `agents/skill_gen_agent.py` | skill 版本号递增（§六 的 `_v2`） |
| `safe_stream_writer` | `ann_agents/_util.py` | 脱离 runnable 上下文不抛错，支持独立单测 |
| `stream_think` | `infra/streaming.py` | think 打字机（§九） |
| `_fetch_file_b64` 做法 | `ann_agents/agents/sandbox_train.py` | 从沙箱取回二进制产物（§七 的结果文件） |

### ✅ 已完成：代码净化提升到 `tools/code_sanitize.py`（2026-07-30）

原本在 `ann_agents/agents/train_codegen.py` 里。直接 import 会形成
`script_agents → ann_agents` 的跨子系统耦合（`ann_predict → ann_agents` 那条反向依赖是
**刻意**的，有"冒烟测试必须走真实推理路径"的硬理由；这里没有同等理由），故提升到 `tools/`
两边共用（同 `infra/streaming.py` 抽 `stream_think` 的先例）。

**为什么必须单一事实源、不能复制一份**：这套实现是踩了
顿号 → 箭头 → 除号 → markdown 缩进块 → 说明文字混入 **五轮真机 bug** 才稳定下来的。
复制一份意味着下次踩坑只修一边，而"下次踩坑"在这个项目里是必然事件（黑名单补不全，
所以最终改成了"代码区非 ASCII 一律清空格"的兜底策略）。

对外用无下划线名（`strip_code_fences` / `fix_fullwidth_punct` / `fix_line_fullwidth` /
`FULLWIDTH_MAP`）；`train_codegen` 保留下划线别名向后兼容。
`v3/tools/verify_code_sanitize.py`（30/0）把五轮历史 bug 场景逐个复现锁住行为，
含两条关键边界：**字符串字面量内的中文必须保留**、**能解析的代码一字不动（不误伤）**。

---

## 十一、配置项（`.env` + `config.py`）

```
SCRIPT_MAX_CODE_RETRY     3    静态检查/沙箱执行失败重试上限（超限触发 skill 重生成）
SCRIPT_MAX_REVIEW_RETRY   2    评审打回重试上限（超限触发 skill 重生成）
SCRIPT_MAX_GLOBAL_ITER    3    总迭代兜底（防节点间互踢）
SCRIPT_VERIFY_TIMEOUT     120  单遍沙箱执行超时（秒）
SCRIPT_MAX_CONFIRM_ROUNDS 3    需求确认 interrupt 循环上限（§四）
```

同步落 `.env` + `.env.example`（对齐现有 ANN 段的写法：值后跟 `#` 中文注释）。
`PACKAGE_TIMEOUT` / `PACKAGE_FALLBACK_ZIP` 随打包否决一并取消，**不要加**。

---

## 十二、对外暴露与接入点

```python
# 供 main.py / supervisor.py 使用
from .graph.script_graph import create_script_agent    # 编译图（带自己的 MemorySaver）
```

接入清单（**本子系统自身开发完再动，避免半成品挂上主图**）：

| 文件 | 改动 |
|---|---|
| `agents/router_agent.py` | `ROUTE_INTENTS` 加 `script`；prompt 加判据；`_rule_based_route` 同步 |
| `graph/supervisor.py` | 加 `script` 包装节点（复用 `_drive_subgraph`）+ `route_dispatch` 分支 |
| `graph/script_subagent.py` | 薄封装 re-export（对齐 `ann_subagent.py` / `web_subagent.py` 的四入口惯例） |
| `main.py` | `_SCRIPT_SSE_EVENTS` 并入 `_ROUTE_SSE_EVENTS`；`_resumable_agent` 加 `"script"`；新增 `GET /script/artifact/{tid}` |
| `docs_开发日志/对接文档.txt` | 新 intent / 新事件 / 新 interrupt kind / 新 GET |

新增 SSE 事件：`script_intake_done` / `script_verified` / `script_delivered`
（`think` / `think_done` / `code_token` / `code_done` / `error` / `progress` 复用现有白名单）。
原设计的 `package_done` 随打包否决取消。

> ⚠️ 事件不入 `_ROUTE_SSE_EVENTS` 白名单会被**静默降级成 `progress`**，前端收不到原名。
> 预测侧的 `_doc_selftest.py` 有一条三方校验（文档 = 代码 writer = main 白名单）专门守这个，
> 本子系统接入时照抄。

---

## 十三、里程碑

| | 内容 | 验收 |
|---|---|---|
| **S1 ✅** | 骨架：`state` / `config` / `models` / `static_review` + `verify_s1` | **已完成 2026-08-02，97/0**（见下） |
| **S2 ✅** | 主循环：intake(+think+interrupt) → plan → skill_gen → codegen → static_review → sandbox_verify → review → memory | **已完成 2026-08-02，113/0**（见下） |
| **S3 ✅** | 交付：`deliver.py`（统一 zip）+ `GET /script/artifact/{tid}` | **已完成 2026-08-02，78/0**（2026-08-03 精简交付物后重验） |
| **S4 ✅** | 接入主图 + 对接文档 | **已完成 2026-08-03，91/0** |
| **S5 ✅** | 真机端到端 + 修真机暴露的 3 个 bug | **已完成 2026-08-03，真机 34/0**（见下） |
| **S6 ✅** | 交付物精简为 `result/` + `.py` + `说明.txt`（§七） | **已完成 2026-08-03，本机 393/0；真机未重跑** |

编号用 S 前缀而非 M，避免与 ANN 训练侧的 M1–M5、预测侧的 M1–M3 混淆
（这个项目已经有两套 M 编号了，第三套只会让"M4 过了没"变成歧义句）。

与 ANN 预测（M1–M3，已完成）**无耦合**。

### S1 完成记录（2026-08-02，`verify_s1` 97 PASS / 0 FAIL）

已建：`state.py`（ScriptState，**无 `script_mode`**）/ `config.py`（script_config，5 项）/
`models.py`（枚举 + 7 个 TypedDict）/ `_util.py`（safe_stream_writer）/
`agents/static_review.py` / `verify_s1.py`；`.env` + `.env.example` 加 `SCRIPT_` 段。

**★ 开发中实测抓到的真漏洞：黑名单被三种写法完全绕过。**
初版按 ANN 侧 `syntax_checker` 的写法只做**字面点号路径**匹配，实测漏过：

| 绕过写法 | 为什么漏 |
|---|---|
| `from os import system` → `system(...)` | 裸名字调用，点号匹配看不见 |
| `import os as o` → `o.system(...)` | 路径头是 `o`，匹配不上 `os.system` |
| `getattr(os, "system")(...)` | 动态取属性，静态路径匹配天然无能 |

`os` 就在 import 白名单里（脚本要 `os.path`），所以第一条是**完全无遮挡**的洞 ——
一个 `from os import system` 的删库脚本能通过全部检查交到用户手上。

当时 `shutil.rmtree` 那条看着"被拦住了"，其实只是碰巧被 import 白名单挡住
（`shutil` 不在白名单），**黑名单根本没起作用**。这是本次最值得记的一点：
测了十几条黑名单正向用例全绿，给出的是虚假的安全感。

修法：`_collect_import_aliases` + `_resolve_path` 先把别名还原成真实模块路径再匹配，
外加 `_check_getattr_bypass`（字面量查具体属性名、非字面量则按"取谁的属性"拦敏感模块）。
8 条绕过用例固化在 `verify_s1` §2b。

**误拦同样致命，所以配了 15 条不误伤用例**（§3）：漏拦是安全事故，误拦是 codegen
永远改不好一个本来就对的地方 —— 表现成死循环而不是报错，更难排查。
`_DESTRUCTIVE_METHODS` 刻意不含 `rename`/`replace`/`move`/`load`
（`df.rename` / `df.replace` / `json.load` 是日常写法）。

### S2 完成记录（2026-08-02，`verify_s2` 113 PASS / 0 FAIL）

已建全部 8 个节点 + 编图，四套自测共 283 项全绿：

| 自测 | 覆盖 | 结果 |
|---|---|---|
| `verify_s1` | static_review 五类检查 + 8 条绕过 + 15 条不误伤 | 97/0 |
| `verify_s2` | 图结构 + 路由分流穷举 + 循环收敛 + state 契约 | 113/0 |
| `_skill_selftest` | 基座 skill **真跑** 6 场景 + 净化不改坏代码 | 35/0 |
| `_verify_selftest` | 三遍验证 harness **本机真跑** + 5 类坏脚本必须被抓 | 38/0 |

**几处偏离原设计的实现决策（都有硬理由，别"改回去"）：**

1. **`script_intake` 拆成两个节点**（`script_intake` + `confirm_spec`）。
   含 `interrupt()` 的节点 resume 时**从函数头部重跑**，所以 LLM 调用和 think
   必须在**另一个**节点里 —— 否则重复计费 + 前端 think 气泡重放。
   照抄 mining 侧 `mining_insight` / `confirm_target` 的拆法，这不是风格选择。

2. **`sandbox_verify` 用 subprocess 起脚本，不用 `run_code(源码)`。**
   脚本的硬契约是 argparse + `sys.argv`，而 `run_code` 在解释器里执行代码字符串 ——
   **没有 argv、没有退出码**，`sys.exit(1)` 根本测不出来。那样等于没验到交付时
   真正要走的路径。注意 subprocess 跑的是**我们自己写的 harness**（在沙箱内），
   LLM 生成的脚本始终只在沙箱跑，安全基线（§一）未破。

3. **codegen 不用 `create_stage_agent`。** 那个工厂按 skill **名字**从注册表加载内容，
   而专属 skill 刻意不进注册表（§五）。直接注入 skill 内容，
   不引入"为了用工厂而必须注册"的倒挂依赖。

4. **路由函数写成模块级纯函数，不是闭包。** 它们决定"重试/升级 skill/硬终止/降级交付"，
   判错两头都很重（放行危险脚本=安全事故；该降级时却终止=用户空手而归）。
   闭包只能靠真机端到端才碰得到，纯函数可以穷举全部组合 —— `verify_s2` §4 就是拿
   `skill_revised × global_iteration × code_retry × review_retry` 全组合穷举，
   确认**危险调用永不路由到 verify**（通往交付的唯一入口）。

5. **`block` 也连 `script_memory`。** 失败的教训比成功的更值得沉淀，
   而这个子系统里 lessons 是唯一的跨任务通道（§五）。

**LLM 失败一律降级不抛异常**：intake/plan 降级规则模式、skill_gen 降级用基座、
review 降级放行（机械验证已过）。理由统一：宁可给个粗糙结果让用户判断，
也不要让用户空手而归 —— 但降级都留痕（notes / suggestion / `说明.txt` 开头的警告块）。

### S5 完成记录（2026-08-03，真机 34 PASS / 0 FAIL）

`_realmachine_test.py`：真 LLM + 真 Daytona 跑完整流程（建箱 → 理解需求 → interrupt
确认 → 规划 → 生成专属 skill → 写脚本 → 静态检查 → 沙箱三遍 → 评审 → 打 zip → 沉淀教训），
最后把交付的 zip 解压、用一份**没见过的**数据真跑。约 4 分钟一次。

**★★ S1–S4 共 451 项自测全绿之后，真机跑了 5 次、暴露 4 个真 bug。**
没有一个是边角情况，都会直接损害用户。这是本子系统最重要的一条经验：

| | bug | 为什么本机测不出 |
|---|---|---|
| 1 | **ID 列被静默写坏** | 三道关卡都不查数据保真 |
| 2 | **重试轮误判"没产出"** | 单轮跑不会积累状态 |
| 3 | **基础设施故障当成代码问题** | 本机不会 WebSocket 掉线 |
| 4 | **教训通道被流水账污染** | 要跑过几次、有真实 LLM 评审意见才看得出 |

**bug1（最严重）**：LLM 用裸 `pd.read_excel`，于是
`110101199003078888 → 110101199003078896`（float64 尾数 53 位，18 位数字必被改末位）、
`0012345 → 12345`（前导零丢失）。static_review 只查语法/安全；三遍验证判"跑不跑通、
报错优不优雅"、**不判数据保真**；LLM 评审看 stdout 和文件清单、看不见单元格里的值变了。
用户拿到就用，错误一路流到下游 —— **静默比崩掉坏得多**。
基座 skill 里其实写了 `dtype=str`，但措辞是"**只在**需要时用"（在警告别乱用），
没说**什么时候必须用**。
修法四处：新建 `id_columns.py` 做确定性识别 → codegen prompt 注入（带具体损坏例子，
抽象规则 LLM 记不住）→ plan 的 error_handling 基线加一条 →
**`sandbox_verify` 加数据保真检查**（比对 ID 列值集合）。基座 skill 改成正向规则
`ID_COLUMNS = [...]` + 写明"硬要求不是可选项"。

> ⚠️ 写保真检查时又踩一次同类坑：`fidelity_check_snippet` 第一版产出**缩进**代码，
> 而 harness 在模块级插入 → IndentationError → **被调用处的 try/except 当"检查出错"吞掉**
> → 检查看着在跑、实际永远 `ok=True`（等于没这道关卡）。
> **兜底 except 会把"功能根本没生效"伪装成"没问题"** —— 所以必须配负向用例。

**bug2**：harness 的 case 目录跨轮复用（沙箱在多轮之间是同一个），上一轮产出还在，
`snapshot` 的 `after - before` 差集为空 → 一个**完全正确**的脚本被判"跑完了但没产出"。
真机实测第 1 轮通过、第 2~4 轮全误判，白耗重试预算还触发了 skill 重生成。
修法：每轮 `rmtree` 再建。用例保留了"去掉修复行能复现 bug"的反向断言。

**bug3（设计层面）**：Daytona WebSocket 掉线被当成代码问题 —— `code_retry` 照加、
加到超限**升级重生成 skill**，拿一个正确的脚本反复"修"一个根本不在脚本里的问题。
修法：`_prepare_sandbox` 加 3 次重试+退避；连续失败**不计 `code_retry`**、
置 `blocked` 走终止，如实告诉用户"环境异常请重试"。
`after_verify_router` 里 `blocked` 判断**必须排在** `should_upgrade_skill` /
`global_exhausted` 之前 —— 否则白升一次 skill，或"全局耗尽转评审"把一个
**从未验证过**的脚本交付出去。

**bug4：教训通道被流水账污染**（真机第 5 次跑后发现）。
沉淀的 4 条里 3 条是本次任务的流水账 —— 因为**评审意见天然是"针对这一版代码"的**
（提函数名 `write_region_files`、提具体文件名 `处理结果.xlsx`、说"当前脚本"），
第一版 `_is_transferable` 太松、全都收了进去。
在别处这只是噪音，在这里代价明确：lessons 是**唯一**的跨任务通道（skill 每次重生成、
不复用），且注入有条数上限 —— 收进一条垃圾就挤掉一条真有用的。
判据收紧到三类：具体计数/指代词/反引号引用/具体文件名、自定义 snake_case 函数名、超长整段。

> ⚠️ 收紧时连踩两个坑，都由"内置模板教训一条都不能被误滤"这条反向断言抓出来：
> ① 把 `sys.exit(1)` 当成"某个函数调用"→ 误滤掉自己内置的教训
> （**判据反噬了自己的知识库**）。故加通用 API 白名单。
> ② 正则要求函数名后跟括号 `\s*\(` → 漏掉最常见的裸写形态
> （"`write_region_files` 的异常分支被截断"）。

**顺带确认在真机上生效的东西**：`with_ml=False` 建箱、interrupt/resume 续程、
zip 中文文件名、`skill_gen` 的 `_fallback_base` 降级、`script_plan`/`script_review` 的
LLM 502 降级（跑第 3 次时真的遇到了 Cloudflare 502，两处都按设计降级、没中断流程）、
跨任务教训累积（第 5 次跑时 `lessons=4` 被注入 skill 生成）。

**结论（写给下一个子系统）**：纯规则/桩测/本机真跑能覆盖逻辑与契约，
**但覆盖不到** LLM 实际会写出什么、真实基础设施会怎么抽风、多轮复用会积累什么状态。
这三类只有真机能验。**verify 全绿只是起点。**

### S6 完成记录（2026-08-03，交付物精简，本机 393/0）

**起因是用户的一句质疑**："为啥最后交付的不是最终产物而是脚本让用户去执行？"
—— 前半句是误解（`result/` 里本来就有真实结果，`sandbox_verify` 的 `real` 那遍跑出来、
base64 取回、`deliver` 还原进 zip），**后半句是真问题**：`使用说明.md` 把
"⚠️ 运行前提：需要本机安装 Python"放在第三节，而"你的结果在 result/ 里"在倒数第二节。
**能力没问题，呈现顺序错了** —— 用户一打开就以为整个交付物都得先配环境。

改法见 §七。要点：`运行.bat`、`requirements.txt`、九节的 `使用说明.md` 全砍，
换成十几行的 `说明.txt`，顺序是**结果在哪 → 想以后自己重复跑再看依赖**。

**顺手确认了"为什么不在沙箱里打 zip"**（同一轮的另一个疑问）：`说明.txt` 要拼评审结论
与降级警告、结果文件无论如何都要落到宿主机（`output/` 是静态挂载的，前端要能单独预览
每个 `result/*.xlsx`）。在沙箱打包 = 把说明传进去 → 打包 → 传出 zip → 结果文件再传一次，
多两趟往返换一个一模一样的产物。

真正能去掉 Python 依赖的路只有"自带便携 Python"（§七末尾），未做。

四处连带修改（漏一处就有洞）：
1. `main.py` 的 `GET /script/artifact` 改读 `说明.txt`，且**必须 `utf-8-sig`** ——
   写侧带 BOM，读侧不带就会在 `readme_text` 开头留个不可见的 `﻿`。
2. `static_review` / `script_skill_gen` / `script_plan` / `script_memory` / `router_agent`
   里所有"靠 运行.bat 传拖拽路径"的措辞改成"命令行传参"。**`argparse` 硬检查不动** ——
   依赖没变，只是理由换了说法。
3. `verify_s3` 加**反向断言**：zip 里不能有 `运行.bat` / `requirements.txt` /
   `使用说明.md`，且条目数恰好是 4。光断言"该有的有"抓不到"顺手又加回来了"。
4. `verify_s4` 原有一条"文档必须写明需要装 Python"，已**反转**成"文档要求前端先展示
   结果、脚本在后"。

**pip 那条断言改了写法**：原先想写成"全文里不含 os/sys/argparse"，但全文别处提到
`os` 也算通过 = 没测到。改成先定位到含 `pip install` 的**那一行**，再对包名集合求交集。
（本子系统第四次栽在"断言落在文本表示而非真实生效对象上"，见 §末。）

**未覆盖**：真机没重跑（`_realmachine_test` 的断言已同步改，但没花那 4 分钟真跑）。
zip 内容变了、真机那条路走的是同一个 `deliver`，本机 `verify_s3` 已解压真跑过，
风险不高但确实没验。

### S4 完成记录（2026-08-03，`verify_s4` 91 PASS / 0 FAIL）

接入点全部打通：`ROUTE_INTENTS` 加 `script` + prompt 判据 + `_SCRIPT_KWS` 规则兜底；
`graph/script_subagent.py` 薄封装；supervisor 加 `script` 节点 + `route_dispatch` 分支 +
`route_interrupt` 的第四个选项；`main.py` 惰性构建 `script_agent`、
`_resumable_agent` 加 `"script"`、`/health` 加就绪字段；对接文档补第八节 + 3.9 + 6.2c。

**真机端到端已跑通**（见 S5 完成记录）。**前端联调仍未做** —— 后端契约已由
`verify_s4` 的三方一致性校验锁住（文档 = 代码发出 = SSE 白名单），但前端实际怎么渲染
`confirm_requirement` 中断、`script_verified` 的三遍结论、`degraded` 的警告，还没对过。

**路由的关键取舍**：`_SCRIPT_KWS` **刻意不含"处理"**（"帮我处理下这个表"对
analysis/script 中立，收进来会把分析需求全吞掉），而 `hit_script` **刻意排在
`hit_analysis` 之前**判 —— 因为"写个脚本分析这表"里两类词同现，用户要的是脚本；
反过来排会让所有带"分析"的脚本需求都被 analysis 抢走。两条都有用例锁住。

顺带修了一个**先前就存在**的漂移：router prompt 写"五个子智能体"却列了 6 个
（加 script 之前就已脱节）。改成不带计数，并加断言"prompt 列举的意图 == `ROUTE_INTENTS`"。

**`verify_s4` 自己也踩了三次"断言写在文本表示上"**（这次是在测试代码里）：
反向扫事件的正则匹配到了 `script_memory` 落盘 entry 的 `type` 字段（那不是 SSE 事件）；
按上下文措辞 split 提取 prompt 列表，措辞一改就废；按 `^- xxx：` 提取又混进了
RouteDecision 的字段说明行。三次都是同一个教训的变体，最终都改成锚定结构而非措辞。

### S3 完成记录（2026-08-02，`verify_s3` 78 PASS / 0 FAIL）

> 2026-08-03 交付物精简后重验（原 80 项，删掉查 `运行.bat` / `requirements.txt` 的、
> 加上反向断言与信息顺序断言）。下面的记录是当时的原始内容。

`agents/deliver.py`（确定性组装）+ `GET /script/artifact/{tid}` + `_SCRIPT_SSE_EVENTS`
并入 `_ROUTE_SSE_EVENTS`。图里的 S3 占位节点已换成真实实现。

**核心验收是"解压出来真能跑"，不是"文件齐全"**：`verify_s3` §5 把 zip 解压到全新目录、
用一份**交付时没见过的**数据（不同部门、含合并单元格）真跑，确认产出正确、
缺列时仍优雅报错、`--help` 可用。只数 zip 里有几个文件的话，内容全错的 zip 也能通过。

几处实现细节（都有理由）：

1. **`说明.txt` 用 `utf-8-sig`（带 BOM）写盘**。Windows 记事本按本地代码页猜编码，
   无 BOM 的 UTF-8 中文会显示成乱码，而 `.txt` 不像 `.md` 有编辑器兜底 —— 用户多半
   就是双击用记事本打开。**读侧（`GET /script/artifact`）必须同样 `utf-8-sig`**，
   否则 `readme_text` 开头多个不可见的 `﻿`，前端渲染出怪字符、降级判定也可能被错开。
   （原先的 `运行.bat` 是 GBK 写盘 —— cmd.exe 按本地代码页解析 .bat 文件本身，
   bat 里的 `chcp 65001` 只管输出不管解析。文件已砍，这条记着以防有人加回来。）
2. **pip 依赖剔掉标准库**。`ScriptSpec.deps` 里可能有 `os`/`sys`/`argparse`，
   进了 `说明.txt` 的那行 `pip install` 会让照抄的用户直接报错找不到包。
   `verify_s3` 的断言落在**那一行的实际内容**上，不是"全文里有没有出现 os"。
3. **`result_files` 还原时拒绝含 `..` 的路径**。沙箱回传的相对路径理论上可信，
   但这个保险很便宜，而写穿到 `output/` 之外的后果不便宜。
4. **zip 打包失败被捕获并降级**（`zip_failed=True`），至少把 `.py`、结果文件、
   说明单独交出去 —— 别啥都不给。
5. **没有结果文件时不能沿用"结果在 result/ 里"的说法**（降级路径会出现），
   否则用户按说明去找一个不存在的目录。`说明.txt` 走另一句话。

**`script_delivered` 当时真的没登记进 SSE 白名单**，是 `verify_s3` §10 抓出来的
（正是 §十二 那条 ⚠️ 警告的情形：不登记就被静默降级成 `progress`，前端收不到原名）。
⚠️ 这条断言最初写成"在 main.py 源码里搜字符串"，而注释里出现同名字符串也能让它通过——
**改成查 `_ROUTE_SSE_EVENTS` 真实集合后才暴露事件确实没登记**。
同一个教训的第三次出现（前两次见 §S1 的"虚假的安全感"、S2 的 `_sanitize`；
第四次在 S6：pip 依赖那条断言想写成"全文里不含 os"，而全文别处提到 `os` 也算通过）：
**断言要落在真实生效的对象上，不是它的文本表示。**
写断言前问一句："这条断言能不能在功能实际坏掉的情况下通过？"

**`_sanitize` 踩过一次真 bug（已锁进 `_skill_selftest` §3b）**：
两个现成净化函数都不能直接用于 skill 的 .md ——
`fix_line_fullwidth` 会把代码块里的**中文注释清成空格**（那些注释要交到用户手上）；
而 `skill_rewrite._sanitize_code_blocks` 那种整块 `str.replace` **不区分字符串字面量**，
把 `print(f"结果在「{x}」目录下")` 里的 `「」` 换成 ASCII 引号 → **SyntaxError**。
故本子系统自己写了字符串感知 + 保中文的 `_sanitize_code_line`。
⚠️ `skill_rewrite._UNICODE_FIX` 里有同样的 `"「": '"'` 隐患，只是 ANN 的两个 skill
代码块里目前没有全角字符，**休眠中**。

---

## 十四、开发纪律（沿用训练侧与预测侧的教训）

1. **验证脚本先行**：每个里程碑配 `verify_s*.py` 纯规则验证（不调 LLM / 不建沙箱），
   对齐 `ann_agents/verify_m1..m5.py`。图编译 + 节点桩测都要覆盖。
2. **图编译绿 ≠ 能跑**：训练侧的坑几乎全是"真机 + 真实数据"才暴露的
   （见 `docs_开发日志/7.30工作流程.txt` 四）。verify 全绿只是起点，真机跑一次才算完。
3. **LLM 生成代码的字符坑已有答案**：`tools/code_sanitize.py`（§十）。不要重新踩
   顿号/箭头/除号/缩进块/说明文字混入那五轮。
4. **负向用例是本子系统的重点**：脚本最终要交到用户手上、在用户机器上跑。
   每条黑白名单检查都必须有"故意写危险代码应被拦"的用例，
   光测"正常代码能过"不算覆盖（§八① 那条硬终止全靠它）。
5. **skill 里的参考代码要真的跑一遍**：预测侧靠 `_skill_selftest.py`（本地 exec skill 的
   代码块）抓到过"分类泄露排行归一化错致每次都误报"的真 bug。skill 是 markdown 文本、
   平时只当提示词，写完没验过。
6. **事件字段契约要固化成测试**：预测侧 `model_selected` 有三处发出点，其中一处漏发
   `metrics` → 前端按固定字段读会直接抛错。多发出点的事件必须有"字段集合一致"的断言。

---

## 十五、能力放宽：业务逻辑的四种形状（2026-08-05，A1+A2）

规划见 `docs_开发日志/8.5开发流程.txt`（A 任务）。

### 问题不是"举例单一"，是把一种形状当成了唯一形状

`script_skill_gen` 的工作方式是【在基座上改】（prompt 里明写"以基座为底，不要从头写"）。
而基座 `script_excel_tool.md` 的 `process()` 形状是"groupby → 循环 → 每组写一个文件"。
要做"按地区汇总成一张表"时，LLM 必须**先把这个结构拆掉再重建** ——
比给它一个空白骨架更容易残留循环写文件的痕迹。

### 改法：基座拆成两层

**第一层 · 脚手架（照抄不改，所有任务都一样）**
`parse_args` / `load_excel` / `main` + `## 常见失败模式` 整节。
⚠️ 这部分是 S5 真机四个 bug 换来的（`dtype=str` 的 `ID_COLUMNS`、合并单元格 `ffill`、
文件名清洗），**改它就是拿真机代价换重构爽感**。

**第二层 · `process()`（因任务而异，四种形状选一个）**

| 形状 | 产出 | 该形状特有的坑（骨架注释里的 ★） |
|---|---|---|
| ① 逐组输出多文件 | 一个分类一个文件 | 分组前 `ffill`、文件名清洗、空分组名兜底 |
| ② 汇总成一张表 | 每分类一行 | 多级索引要摊平 + `reset_index`；聚合列必须先 `to_numeric` |
| ③ 原表加计算列 | 原表 + 几列 | **分母 0 要 `mask` 不能 `replace(0, pd.NA)`**；新列名冲突 |
| ④ 过滤清洗后输出 | 原表 - 若干行 | **`drop_duplicates` 必须显式给 `subset`**；必须打印删了多少行 |

**四种形状是互斥的选项清单**，不是要拼在一起的模块。判据是"用户最后想拿到什么"：
多个文件→①；一张比原表短的汇总表→②；行数不变但多了列→③；列不变但少了行→④。

### 配套三处改动（漏一处这节就白做）

1. **`_SYSTEM_PROMPT` 加"第一步先判断形状"**：不说这句，LLM 面对四个骨架会全抄或混着写。
2. **`_validate` 加多形状检查**（`_mixed_shapes`）：拦"没做选择"。
   原有四条硬检查（argparse/sys.argv/`__main__`/sys.exit）查的是**脚手架**，
   业务段混用它们一条都拦不住 —— 代码照样能跑，只是既拆了一堆文件又生成一张汇总表。
3. **`_SCRIPT_KWS` 扩表 + router prompt 判据**（见下）。

### ⚠️ `_mixed_shapes` 的判据踩过两个坑（别改回去）

**坑① 形状③ 不能用单条正则 `df["x"] = ...` 判**
那个写法在**每一种**形状里都有，因为原地清洗长得一模一样：
`df["部门"] = df["部门"].ffill()` 是形状① 必须做的，
`df["日期"] = pd.to_datetime(df["日期"])` 是形状④ 必须做的。
第一版就这么写的，结果**基座自己的形状①④ 骨架全被误判成"混用了形状③"**。
→ 改成语义判据（`_adds_new_column`）：**赋值目标是否出现在右侧**。
出现=拿这列自己算自己（原地清洗）；不出现=凭别的列算出新列（形状③）。

**坑② 形状① 不能光看 `groupby`**
形状②③④ 也会用 `groupby` 做聚合。必须"循环里写文件"两个条件同时成立。

判据整体刻意**保守（宁可漏报不误报）**：误报会把一份能跑的 skill 打回重做、
白烧一轮 LLM 还可能连续失败触发升级；漏报只是这版产出略怪，
后面还有沙箱验证和评审两道关。

### A2：`_SCRIPT_KWS` 扩表

扩表前只有"去重"能进 script，**"汇总/透视/算一列"全被 `_ANALYSIS_KWS` 抢走**
（注意 `统计` 就在 analysis 词表里）。所以 A1 做完了不扩词，
用户说"帮我按地区汇总"照样进不来。

新增按四种形态分组：`汇总/透视/分组统计/求和/计数/排序`（②）、
`加一列/算一列/新增列/计算列/增加列/补一列`（③）、
`清洗/补全/填充/替换/去空`（④）、`拆列/合列/分表/按列分`（列级整形）。

**★ 什么词不能收（判据，别放宽）**：
`处理`（"处理下这个表"两义）、`统计`（"统计各部门情况"两义，且它在 analysis 词表里，
只收"分组统计"这种**复合词**）、`计算`（"计算增长率"可能只是想知道数值）。
判断标准：**这个词单独出现时是否已指明"产出是一张新表"**。
`verify_s4` 有断言守着"两个词表无交集" —— 同一个词在两边，
意味着分流靠判断顺序碰运气，改一行顺序行为就翻。

### ★ 顺带补上一个先前就存在的洞

硬防线①（LLM 误判 chat 时的确定性纠偏，`create_router` 内）**原先只查
mining/analysis/predict 三个词表**。于是"帮我按地区汇总"这类纯加工需求
被 LLM 误判 chat 后**无人纠偏** —— 那三个词表都不含"汇总/透视/去重"，
纠偏条件不成立，一路留在 chat 里。已加 `hit_script` 分支。

⚠️ 顺序：`hit_mining and hit_analysis`（真歧义）**必须排在 `hit_script` 之前** ——
"模型分析"这种二义要让用户选，不能因为句里恰好还有个"汇总"就擅自归到 script。
`verify_s4` 有断言锁这个顺序。

### 基座里的措辞漂移一并修了

S6 已砍掉 `运行.bat`，但基座 skill 里还有两处写着"拖到 运行.bat 上"。
LLM 会照抄进 docstring，用户拿到的脚本里就写着一个压缩包里**根本不存在的文件**。
`_skill_selftest` 加了断言：基座不得再出现 `运行.bat`。

---

## 十六、教训元数据（2026-08-05，A3 —— 为后期 RAG 埋数据）

### 为什么现在做（而不是等要建向量库时）

写教训的那一刻，state 里躺着 `data_profile`（表结构/列名/行数）、
`script_spec`、`verify_result`、`script_review`；但落盘只存了 5 个字段，其余全丢。
**这是不可逆的损失** —— 以后想给历史教训补元数据，已经没地方补了，
只能从零重新积累。成本只有"改一个 dict 加几个 key"。

### `tools/lesson_meta.py`（单一事实源）

三处写侧（`script_memory` / `mining_memory` / `analysis_gen_code_subagent`）
字段必须**同名同义**，否则将来按 `file_fingerprint` 或 `intent` 检索时三个子系统
的记录对不上号 —— 那等于三个互不相通的池子。

新增 6 个字段：`file_fingerprint`（列名+dtype 哈希，"相同文件"靠它）/
`table_shape` / `user_intent`（**用户原话，不是 LLM 转写的 task_summary**）/
`stage`（教训来自哪个环节）/ `error_digest` / `intent`。

**★ 两处刻意设计**：
- 指纹**排序后再哈希**：列顺序不同但结构相同视为同一份（下个月导出的表列序可能变）。
- 空画像返回**空串**而不是"空表的哈希"：否则所有没画像的记录挤在同一指纹下互相污染。

### ★★ 读侧向后兼容是硬要求

`memory/lessons/` 里已经躺着旧格式记录。读侧一旦要求新字段就会崩，
表现成"历史教训突然全没了" —— 而这个故障**没有任何报错**：
`get_lessons_for_stage` 有 try/except 兜底，坏记录被静默跳过，看起来只是"池子空了"。

匹配键仍是 `record["skill"]`（不是新加的 `stage`，那只是元数据）。
`verify_lesson_meta.py` 造真实 json 文件让读侧去读，锁住三条：
旧格式照样读得出 / 新格式读得出 / 坏记录跳过不崩。

### `stage` 与 `LESSON_STAGE` 是两回事（别混）

`LESSON_STAGE`（`"script_codegen"`）是**读侧匹配键**，写死不能动；
`stage` 是**元数据**，说明这条教训是在哪一步踩出来的
（`static_review` / `sandbox_verify` / `script_review`）。

---

## 十七、A 任务完成记录（2026-08-05，本机 606/0）

| | 内容 | 结果 |
|---|---|---|
| A3 | 教训元数据（`tools/lesson_meta.py` + 三处写侧 + 读侧兼容） | `verify_lesson_meta` 39/0 |
| A1 | 基座四形状 + prompt + `_validate` 多形状检查 | `verify_s2` **150**/0（原 128）、`_skill_selftest` **79**/0（原 39） |
| A2 | `_SCRIPT_KWS` 扩表 + router prompt + 硬防线① 补 script | `verify_s4` **113**/0（原 91） |

本子系统：`verify_s1` 97 / `verify_s2` 150 / `verify_s3` 78 / `verify_s4` 113 /
`_skill_selftest` 79 / `_verify_selftest` 50 = **467/0**
其他：`verify_lesson_meta` 39 / `verify_sub_agents` 38 / `verify_code_sanitize` 30 /
ann_predict 五套 190 / ann_agents M1-M5 143 = **440/0**

**★ `_skill_selftest` 新增 [3c]：四种形状各自真跑**
把每个骨架拼进脚手架（替换 `process()`）跑真数据，判据仍是三遍验证那套。
原来只测了形状①（=参考案例），另外三个是新加的、一行都没跑过。

**这一节立刻抓到一个真 bug**：形状③ 骨架里 `den.replace(0, pd.NA)`
会把列变成 object dtype，之后 `.round(4)` 直接
`TypeError: Expected numeric dtype, got object instead`。
写在 md 里看着完全正常 —— 这正是"skill 参考代码平时只当提示词、从不本地执行"
（§十四.5）的第二次实证。已改用 `den.mask(den == 0)`。

### ⚠️ 真机未跑（下一步）

按 §十四.2 与 S5 的结论，**verify 全绿只是起点**。要用同一份数据跑四类需求：
① 按地区拆成多个文件（已验过）② 按地区汇总销售额和订单数（新）
③ 加一列利润率 = 利润/销售额（新，盯除以 0）
④ 按客户身份证号去重保留最新一条（新，盯 `subset` 是否显式、是否打印删除行数、ID 列保真）

---

## 十八、真机复盘：评审第一轮总打回的根因（2026-08-06）

**现象**：两次真机（"按类别汇总满意度""删除年龄列"）**第一轮都被打回**，
最终一次靠重生成 skill 通过、一次降级交付。用户问是不是 skill 的问题。

**不是 skill 的问题**。查 `logs/agent_2026-08-06.log` 与 `memory/entries/2026-08-06/`：
每一轮 `static_review` 与 `sandbox_verify` **三遍全过**（`verify_passed=True`），
被打回的全是 `script_review`（语义评审），且 `lessons=0`（历史教训一条没注入，
两次的 skill 都是从同一基座新生成的，无累积污染）。
如果是 skill 的问题，症状会是"代码结构不对、静态检查或沙箱挂"——实际正相反。

**根因：评审拿不到判断所需的证据，于是"疑罪从有"。** 两处证据缺陷：

### ① `_looks_graceful` 摘的是 stdout 首行 —— 而首行通常是进度打印

脚本几乎总是先打一句 `正在读取 Excel 文件: xxx` 再做校验。原先
`return True, f"优雅报错：{msg.splitlines()[0]}"` 取首行，于是 `verify_summary`
写成"优雅报错：正在读取 Excel 文件: ..."——**看起来像是脚本除了这句什么都没说**。
评审读到这个摘要，合理地推断"报错提示无法指导用户"，把一份**其实正确**的脚本
判成 robustness 有实质问题。

修法：`_error_message()` 先滤掉进度行（`_PROGRESS_PREFIXES`），再取剩下的**最前面两条**。
- ⚠️ **不要从后往前取**：我第一版这么写，结果摘到"文件里实际有这些列：..."
  却**丢了主句"缺少必需的列：年龄"** —— 评审知道有哪些列却不知道缺了哪列，
  跟原先摘进度行是同一类错误（证据不完整 → 下游按错的证据判断）。
  错误主句总在前，补充说明（"该怎么办"）跟在后，所以取前两条。
- 附带收益：**只有进度打印时现在判不合格**。原先摘首行会写成
  "优雅报错：正在读取 ..."，把"脚本非零退出但没说为什么"这个真缺陷**盖住**。

### ② 评审只拿到产出文件名，判不了"结果对不对"

原先 prompt 里 `real_files` 只有文件名清单。评审判"删除年龄列"做没做成，
需要**产出文件的列名**。于是它写出"没有展示产出文件的列名、列数、行数，
无法据此证明核心删除结果正确"——它抱怨的是**证据不足**，不是脚本有错。

修法：harness 新增 `describe_outputs_safe()`，在沙箱里读产出表的**表头与形状**
（只读结构不读数据，不会把整张表塞进 prompt），`_format_output_shapes()`
把源表列名与产出列名**并排渲染**：

```
源表列名（4 列）：用户编号、姓名、年龄、城市
  - 结果.xlsx [sheet: Sheet1]：100 行 × 3 列
      列名：用户编号、姓名、城市
      源表有但产出里没有的列：年龄      ← 删列类任务的直接证据
      产出里新增的列：金额_sum          ← 汇总/加列类的直接证据
```

⚠️ 读不到时输出"（未能读取产出结构，此项无从核对 —— 不要因此判定结果有误）"，
**不能写"（无）"** —— 后者会被评审读成"产出是空的"，反而诱发一次错误打回。

### ③ 评审 prompt 补一条"证据不足 ≠ 有问题"

`_SYSTEM_PROMPT` 原先只写了"不要吹毛求疵"，但没说**证据不足时该怎么办**。
补上：无法从现有证据判断的事项写进 `suggestion`（`passed` 仍可 true），
**不要反推"所以它可能是错的"然后打回**；机械验证已确定的事项不要因为
"摘要里没展示细节"而重新怀疑。只有证据**明确显示**出错时才判 false。
另加一条：robustness 看**报错原文**而非只看摘要（摘要是节选）。

### 顺带记一个独立问题（未修）

第二次真机第 2 轮出现 `static_review: syntax` 不过，而评审第一条 issue 正是
"代码区不要用全角标点"——说明 **codegen 按评审意见改写时引入了全角字符**，
`code_sanitize` 没全兜住。这与本节的证据问题无关，属另一条线。

### 验收（本机 665/0）

`_verify_selftest` 50 → **79**：新增 [3b] 错误提示摘取（含"只有进度打印必须判不合格"、
"多行进度夹中间要摘主句"）、[3c] 产出结构证据（harness 函数**本地真跑** xlsx+csv、
渲染文本断言、prompt 契约）。
其余 s1 97 / s2 150 / s3 78 / s4 113 / `_skill_selftest` 79 /
`lesson_meta` 39 / `code_sanitize` 30 / `sub_agents` 38 全绿。

⚠️ **真机未复验** —— 这两处修的是"评审看到什么证据"，
效果要在真机上看第一轮能不能直接过。

---

## 十九、真机第三轮：四个故障，只有一个是我们的代码（2026-08-06 晚）

用户报两个现象：一次**跑完没产出 result**，一次**卡死在数据感知**。查日志
（`logs/agent_2026-08-06.log` + `logs/structured/errors_2026-08-06.jsonl`）后发现是
**四个独立问题**，其中三个是"外部依赖抖动时流程处理不当"，一个是我们自己引入的误报。

### ① 上游 API 挂了，却被当成"代码有语法错误"（最严重）

那几分钟里 `xcode.best` 连续返回 502/503：`script_plan` 降级规则模式、
`script_skill_gen` 降级基座、`script_codegen` **四轮全部拿不到代码**。

问题在于 codegen 失败后返回空 `script_code`，而**空代码进 static_review 会被判
`syntax` 错误** → 流程走"代码写错了 → 重试 → 重生成 skill → 全局迭代耗尽 → 无产出"。
白烧四轮，而且报给用户的原因（语法不通过）**与真实原因完全无关**。

修法两层：
1. **当场退避重试**（`_util.call_llm_with_retry`，照 `create_sandbox` 的先例）。
   ★ 必须当场重试，不能让它变成"下一轮 codegen"—— 后者会消耗 `code_retry` 预算、
   还可能触发 skill 重生成，而问题既不在 skill 也不在代码里。
2. 重试仍失败 → 标 `blocked`，新增 `after_codegen_router` 直接走 `block`。
   与 `after_verify_router` 的环境故障分支同一个判断：**不是脚本的问题，
   就不要拿脚本去顶。**

`is_transient_api_error` 的判据只认明确信号（502/503/504/429/timeout/连接重置…），
**宁可漏判**：漏判退回原有降级路径（不会更坏），误判会把真正的配置问题
（鉴权失败、提示词过长）也说成"稍后重试"，掩盖真实原因。

★ 三个 LLM 节点（plan / skill_gen / codegen）必须用**同一套判定** ——
否则同一次抖动在三处表现不同（一处降级、一处重试、一处当代码错误），排查时对不上。
`verify_s2` 有断言守这条。

### ② `_adds_new_column` 误报形状②（我们自己引入的）

真机 `按类别汇总投诉` 被判"混用形状②+③"，降级用了基座 skill。

形状②的正常实现里常有**中间辅助列**：
```python
df["是否近一年"] = df["日期"] >= cutoff   # 只为下一行筛选
sub = df[df["是否近一年"]]
agg = sub.groupby("品类").agg({"投诉次数": "sum"})
```
原判据只有"赋值目标不出现在右侧"，这行完全符合 → 判成形状③ → 与 `agg` 一起被判混用。

**形状③ 的本质是"产出里多了这一列"**，中间辅助列只是过程变量。故加第 2 条判据：
**这一列必须进最终产出**（赋值给的变量之后有 `to_excel/to_csv`）。

同时收窄 `_FRAME_VARS` 到**原表变量**（`df` / `data` / `table`…），
刻意**不含** `agg`/`pivot`/`summary`：
`agg["占比"] = agg["金额"] / agg["金额"].sum()` 是在汇总表上加派生列，
语义上仍是形状②。第一版把 agg 算进来，"汇总 + 算占比"这种极常见写法就被判混用。

⚠️ 改判据时**旧夹具也要跟着改**：`verify_s2` 里三个夹具缺 `df.to_excel(...)`，
按新判据本就不该算形状③ —— 那是夹具不完整，不是判据错。补全夹具而不是放宽判据。

### ③ 规则与 LLM 分歧时，没人调解（用户直接问到的那个）

"按主力品类汇总每个品类所有用户的近一年投诉总次数" → 走了 analysis。
用户问为什么，因为"汇总"明明在 `_SCRIPT_KWS` 里。

**根因不是词表**：LLM 判 `analysis`（conf=0.97），规则兜底判 `script`（命中"汇总"），
**两者矛盾但当时无任何机制调解** ——
- 硬防线① 只在 `intent in ("chat","web_search")` 时才跑，所以 `hit_script` 根本没参与
- 规则兜底只在 LLM **抛异常**时才用

于是 LLM 高置信直接赢。而这句话**确实是真歧义**（没有任何交付物信号，
既可以要报告也可以要一张表），本该走 `route_interrupt` 让用户选。

新增**硬防线②b**：有文件 + LLM 判 analysis/script + 规则判另一个 → `needs_clarify=True`。
- 判据只收在 **analysis↔script 这一对**：只有这一对是"同样输入、同样加工、
  只有交付物不同"，分歧本身就是歧义的证据（mining↔analysis 另有硬防线①）
- **不看置信度**：LLM 对这类歧义天然给高分，拿 confidence 当门槛等于形同不设
- `intent` 保持 LLM 的判断不改写（interrupt 里用户可以选）

### ④ 建沙箱无超时保护 → 卡死在数据感知

analysis 日志停在"开始数据感知..."就再无下一行。查 `create_sandbox`：
`wait_for_sandbox_start()` 和两个初始化 `run_code()` 都是**裸 SDK 调用、零超时**，
网络层卡住会无限等 —— 前端不报错也不结束，用户看到的就是"卡死"。
讽刺的是 `run_code()` 方法本身早有线程+超时保护，唯独建沙箱这段漏了。

加 `_call_with_timeout()` 包住那四步，超时抛 `TimeoutError` 并**走既有的三次重试**
（`except (Exception, TimeoutError)`）。三个超时可用 `.env` 调
（`SANDBOX_CREATE_TIMEOUT` / `SANDBOX_START_TIMEOUT` / `SANDBOX_INIT_TIMEOUT`，默认 180s）。

⚠️ daemon 线程超时后不强杀（Python 没法安全杀线程），但调用方能**立刻**拿到
TimeoutError 去重试，不再无限挂着。

### 验收（本机 694 + 47 + ann 侧全绿）

`verify_s2` 150 → **171**（codegen 服务故障分流 + 瞬时故障判定穷举 + 重试语义 +
三节点同源断言 + 形状②误报的正反用例）
`verify_s4` 113 → **121**（规则/LLM 分歧触发澄清，含 mining 不掺和、无文件不掺和、
下游真会 interrupt）
`verify_sub_agents` 38 → **47**（建沙箱四步超时 + 卡死真的会抛错 + 内部异常不被吞）

⚠️ **真机未复验**：①④ 要等下次上游抖动/网络卡顿才验得到，
②③ 下次跑"汇总"类需求就能看到（②看 skill 不再降级，③看是否弹出选择）。
