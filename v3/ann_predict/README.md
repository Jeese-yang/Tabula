# ann_predict —— ANN 预测子系统

用训练好的模型，对新数据算出预测值。与 `v3/ann_agents`（训练）平级。

> 本文档面向"接手这个目录的人"。先看第一、二节就能干活；
> 三节之后是设计取舍与踩过的坑，改代码前再看。

---

## 一、这个目录到底在干什么（一句话版）

训练完成后，磁盘上留下一堆文件（权重、标准化参数、列顺序…）。
**本目录做的事，就是把这堆文件重新拼成一个能算数的模型，然后喂新数据进去出结果。**

```
      训练侧留下的产物                    本目录                    给用户的
  output/{tid}/model/                                          
    model.pth        权重                                       
    model_arch.json  网络结构      ──▶   拼回模型 → 喂数据 ──▶   result.xlsx
    scaler.pkl       标准化参数            forward()             (原表 + 预测列)
    feature_cols.json 列顺序                                     
    label_map.json   标签名                                      
```

就这么简单。**没有 LLM 参与，没有云沙箱，全程确定性**——同样的输入必然得到同样的输出。

---

## 二、这些文件分别是什么（你问的"不懂有什么作用"）

### 2.1 核心：确定性内核（1600 行，纯函数，无 LLM）

| 文件 | 一句话 | 为什么需要它 |
|---|---|---|
| `inference.py` | **拼模型 + 算预测**。本目录的心脏 | 见下方"为什么拼模型这么麻烦" |
| `validate.py` | **查新数据能不能用** | 列不对/类别没见过就出垃圾结果，不如提前拦 |
| `registry.py` | **记账本**：有哪些模型可用、哪个适合这份数据、删模型/清残留 | 用户攒了一堆模型，没人记得该用哪个；也得能删 |
| `baseline.py` | **算"这模型值不值得用"** | r2=0.35 听着行，但线性回归能到 0.34 的话它就没意义 |
| `models.py` | 数据结构定义（TypedDict） | 光看字段名就知道有什么，不用翻实现 |
| `config.py` | 阈值配置（读 `.env`） | 各种判定阈值集中一处，不散落在代码里 |

**`inference.py` 里最重要的三个函数**：
- `load_bundle(dir)` —— 读那 6 个文件，拼出一个能用的模型
- `predict(df, bundle, record)` —— 新数据 → 预测结果
- `smoke_test(dir)` —— 交付前自检：这模型真的能推理吗？（训练侧调它）

#### 为什么"拼模型"这么麻烦

`model.pth` 里**只有一堆数字**（各层的权重矩阵），没有"这些数字怎么连起来"的信息。
神经网络代码是 LLM 在沙箱里写的，沙箱一销毁就没了。

所以要么另存结构，要么模型就是一堆废数字。这是 `model_arch.json` 存在的唯一理由。

（历史遗留：这个文件以前**不存在**，`sandbox_train.py` 里硬写着 `model_def_path=""`。
也就是说**之前交付给用户的模型压根不能用来预测**，只是没人试过所以没暴露。）

### 2.2 外壳：一张很薄的图（518 行）

| 文件 | 一句话 |
|---|---|
| `graph/predict_graph.py` | 三个节点串起来：选模型 → 查数据 → 算结果 |
| `agents/select_model.py` | 挑用哪个模型；挑不出来就**停下来问用户** |
| `agents/validate_input.py` | 数据有硬伤时**停下来问用户**：换文件还是硬算 |
| `agents/run_predict.py` | 调内核算，把结果写成 xlsx |
| `state.py` / `_util.py` | 图的状态定义 / 小工具 |

**图唯一的作用是"能停下来问用户"**（LangGraph 的 interrupt）。除此之外它什么都不做，
所有实际计算都转给内核。

### 2.3 自测（7 个文件）

不是凑数，每个覆盖不同的"自证程度"——越往下越接近真实生产：

| 文件 | 验什么 | 项数 |
|---|---|---|
| `_selftest.py` | 内核本身（用手抄的模板副本） | 46 |
| `_graph_selftest.py` | 图的路由、interrupt/resume、事件字段 | 39 |
| `_route_selftest.py` | "预测"这词的两义怎么分（见 §五） | 19 |
| `_skill_selftest.py` | **直接执行 skill 的 markdown 代码** | 19 |
| `_doc_selftest.py` | 对接文档承诺的字段代码里真的有 | 44 |
| `_e2e_selftest.py` | **用真实 skill 代码**跑训练→交付→预测全链 | 64 |
| `_realmachine_test.py` | **真 Daytona 沙箱**跑一遍（要 key、约20分钟） | 23 |

跑法：`.venv/Scripts/python.exe -m v3.ann_predict._selftest`（换文件名即可）

后三个抓到过真 bug，见 §六。

---

## 三、"预测有必要走智能体吗" —— 结论：主体不走，图只是可选外壳

**这个质疑是对的**，事实如下：

```
POST /predict  ─────────────────────▶  内核（inference/validate/registry）
                  不经过图                        ▲
                                                  │
POST /route  ──▶  主管图 ──▶ 预测图（3节点）──────┘
                              只负责"停下来问用户"
```

- `POST /predict` **完全不碰图**，直接调内核。（原先这里有一句
  `if predict_agent is None: return error` 是抄模板抄来的，实际后果是"图编译失败 →
  明明能用的预测也被拒服务"，属虚假耦合，已删。）
- `GET /models` 也不碰图。
- 只有走 `/route`（用户用自然语言说"用之前的模型预测"）才进图。

**所以你说"不如直接走两个接口"，这正是现在的实现。** 图不是必需品，它解决的是另一个问题：

| 情况 | 走接口（`/predict`） | 走图（`/route`） |
|---|---|---|
| 前端有下拉框，用户选好模型 | ✅ 直接调，秒级返回 | 绕远 |
| 有 3 个模型都能用，选哪个？ | 返回候选列表，前端自己弹窗，用户选完**再调一次** | 图停住问用户，答完**原地继续** |
| 数据有硬伤 | 返回错误，前端提示 | 图停住问"换文件还是硬算" |

差别只在**"分不清的时候谁来问"**。接口是"返回让前端问"，图是"原地暂停问"。
前端要是愿意自己处理弹窗，那 `/predict` 一个接口就够了——图纯属备选。

**要不要删掉图？** 我的建议是留着但别投入：它已经写完测完（39 项），成本已沉没；
删了会让 `/route` 说"预测"时无处可去。但**新功能优先加在内核**，图只做转发。

### 那为什么内核要写 1600 行

因为"预测"看着简单，实际有一堆边界。举几个真实的：

- 训练时 `城市` 展开成 `城市_北京`/`城市_上海` 两列；新数据只有北京 → 得补一列全 0
- 新数据出现`城市_西安`（训练时没见过）→ 模型无从判断，得告警
- 回归的预测值是标准化尺度的（约 0~1），得用 `target_scaler` 还原成"5 万元"
- 分类输出的是 `0/1/2`，得用 `label_map` 还原成 `高价值/普通/低价值`
- 新数据的`年龄`列变成了文本 `"暂无"` → 提前拦，别让它在 forward 时崩

这些都是确定性逻辑，**恰恰是不该交给 LLM 的部分**——让 LLM 生成推理代码，
只会把训练侧踩过的坑（字符编码、类型转换、pickle）原样搬过来，收益为零。

---

## 四、模型资产包契约（训练 → 预测的唯一接口）

`output/{thread_id}/model/` 下必须齐备：

| 文件 | 谁产出 | 预测时用来 |
|---|---|---|
| `model.pth` | 训练脚本 | 权重 |
| `model_arch.json` | **交付时由权重反演** | 重建网络结构 |
| `scaler.pkl` | 预处理 | 特征标准化 + 分布漂移基准 |
| `target_scaler.pkl` | 预处理（仅回归） | 把预测值还原成原始量级 |
| `feature_cols.json` | 预处理 | one-hot 后的列顺序 |
| `label_map.json` | 预处理（仅分类） | 类别索引 → 原始标签名 |
| `metrics.json` | 训练脚本 | 冒烟测试的比对基准 |
| `split_data.npz` | 预处理 | 冒烟测试 + 基线对比的数据源 |

### `model_arch.json` 从权重反演，不从 training_plan 抄

```
in_dim   = 第一个 2D 权重的 shape[1]
out_dim  = 最后一个 2D 权重的 shape[0]
hidden   = 中间各 2D 权重的 shape[0]
use_bn   = 是否存在 *.running_mean 键
```

**为什么不直接抄 plan**：plan 说"我打算训成 [128,64]"，中间隔着一次 LLM 生成代码，
它可能实际写成 [128]。从权重反演则**由构造保证一致**，物理上不可能对不上。

不可反演的只有两项：
- `dropout_p`：推理时 `model.eval()` 关闭 Dropout，**不影响输出，不需要精确值**
- `activation`：无参数、反演不出，只能取 plan 的值 —— **唯一残留漂移点**，
  由 §六 的冒烟测试兜住

`has_dropout` 必须反演（存 bool 不存 p 值）：Dropout 无参数但在 `nn.Sequential` 里
**占一个索引位**，漏掉会让 `net.4.weight` 对不上 `net.3.weight`、strict 加载直接失败。
用相邻 Linear 的**索引步长**反推：`stride = 2 + (1 if BN) + (1 if Dropout)`。

`builder_contract: "mlp_v1"` 是显式版本号，锁定重建方式
= `Linear → [BatchNorm] → 激活 → [Dropout]` 堆叠 + 末层裸 `Linear`。
将来模板换形态就升 `mlp_v2`，旧模型仍按各自 contract 加载，不会静默错配。

### 键名契约与兜底

本地用 `nn.Sequential` 重建，键名是 `net.0.weight`。若 LLM 把成员命名成 `self.layers`，
键名对不上、strict 加载失败。两层处理：
- **主路径**：`inner_review` 有静态检查，要求 `self.net = nn.Sequential(...)`（写进 skill 模板）
- **兜底**：strict 失败时按**顺序+形状**位置重映射。形状已由反演保证一致，映射必然成立。
  发生重映射时记入报告 —— 那说明模板漂移了，值得关注。

---

## 五、注册表与"预测"一词的两义

### 记账本（`registry.py`）

`memory/models/registry.json`。**匹配用 `raw_input_columns`（原始 Excel 列），
不是 `feature_cols`** —— 后者是 one-hot 展开后的产物（`城市_北京`…），
拿它去匹配用户的原始新表毫无意义。

打分（确定性算术，不调 LLM）：
```
0.5 × 原始列重叠率 + 0.3 × 目标列是否被提到 + 0.1 × 可用性 + 0.1 × 新近度
缺任何必需列 → 直接 0 分（不是"分低"，是"根本不能用"）
```

冒烟验证通过后，模型带验证评级进入预测清单。评级为 `unusable` 的模型由用户在预测管理页手动选用。

### 删除与残留清理（2026-08-02）

```
delete_model(model_id)   移出清单 + 删 output/{tid}/model/    不可逆
find_orphans()           找出"占磁盘但不在清单里"的模型目录     只报告
purge_orphans(ids=None)  批量删残留                            不可逆
```

两条红线（`_selftest` 的 `test_delete_and_orphans` 守着）：
1. 删模型只删 `output/{tid}/model/`，**不动兄弟目录 `predict/`**（历史预测结果，
   与模型是两回事，用户可能还要用）
2. 残留清理只删**不在注册表里**的，正在用的模型一个不碰

外加路径护栏 `_is_safe_model_dir()`：只允许删形如 `output/<tid>/model` 的目录。
删文件不可逆，万一 `artifacts_dir` 被污染成别的路径，这道检查能挡住。

**取消了自动裁剪**（原先每目标列只留 top3）。原因：超出的会被**静默**踢出清单，
文件却留在磁盘上变残留——用户会问"我训的模型去哪了"，而残留只能手工翻 uuid 目录删。
现在全部留在清单，由用户显式删。`MODEL_REGISTRY_KEEP_PER_TARGET` 配置已废弃。

### "预测销售额"到底是训练还是推理

这句话天然两义：可能是"训个能预测销售额的模型"（mining），
也可能是"用现成模型算出销售额"（predict）。

判据按优先级（`router_agent.py`，LLM 与规则兜底两侧同源）：
1. 明说"用已有/之前训好的模型" → predict
2. 明说"训练/重新训练" → mining
3. **看数据里有没有那个要预测的列** ← 最强判据
   - 有目标列（带答案）→ mining，有答案的数据是用来学习的
   - 没有目标列（只有特征）→ predict，没答案的数据是用来求答案的
4. 注册表为空 → mining（没模型可用，只能先训）
5. 仍分不清 → 停下来问用户

⚠️ `_PREDICT_KWS` **刻意不含裸"预测"**——它对两者中立，放进去会把训练需求全误判。

---

## 六、交付前自检（为什么要有，抓到过什么）

训练交付时（`ann_agents/agents/deliver_check.py`）会调本目录做三件事：

**1. 冒烟测试** `inference.smoke_test()` —— 一条同时验四件事：
- arch 契约没漂移（含 `activation` 那个唯一风险点）
- 模型真的能加载、能 forward
- **artifacts 三者同源**（正是反复踩过的坑：model.pth 被后续轮覆盖、metrics 与权重对不上）
- scaler / target_scaler / label_map 配套正确

做法：读 `split_data.npz` 的 val 集，本地 forward、重算主指标，与 `metrics.json` 比对。
同数据同模型的确定性推理，全对时应吻合到 ~1e-6。
不通过 → 报告标红 + **不入注册表**。

**2. 基线对比** `baseline.run_baseline()` —— 本地 sklearn，几毫秒。
比"跟随机猜比"有说服力得多：常数基线 / 线性模型 / ANN 三者一比，
ANN 没赢线性就说明神经网络的复杂度没带来收益。

**3. 登记注册表** —— 通过前两项才登记。

### 这套机制抓到的真 bug（按"自证程度"排，越后越接近生产）

| 抓到什么 | 谁抓到的 |
|---|---|
| 分类泄露排行按 `_mi.max()` 归一 → **最强特征恒为 1.0 → 每次分类都误报标签泄露** | `_skill_selftest`（直接 exec skill markdown） |
| **`ACTIVATION` 从没被 skill 使用**（写死 ReLU）→ plan 说 tanh 而权重是 relu → 形状一致所以 strict 加载成功 → **预测静默错误** | `_e2e_selftest`（跑真实 skill 代码） |
| `model_selected` 三处发出点字段不一致 → 前端读 `data.metrics` 在某条路径上抛错 | `_graph_selftest`（事件字段契约） |
| `split_data.npz` 必须进 `.best` 备份链 | `_realmachine_test`（真机跑出特征工程轮） |

最后一条值得展开：真机跑满 6 轮优化、触发了**特征工程重跑预处理**，
`feature_cols.json` 从 374B 涨到 2922B、`split_data.npz` 从 8.4K 涨到 29K。
若 npz 没进备份链，交付时会拿**新切分（高维）去验早期轮的老模型（低维）**
→ 维度不匹配 → 好模型被误判不可用。**这场景本地造不出来，只有真机验得到。**

`ACTIVATION` 那条最能说明"为什么要跑真实 skill 代码"：
`_selftest` 用的是我**手抄**的模板副本，手抄件与真模板有差异时，
自测全绿而线上照样错——那是自证。

---

## 七、依赖方向（有一处看着反常，是刻意的）

```
ann_agents（训练） ──import──▶ ann_predict.inference / baseline / registry
```

看似反向，实为刻意：交付前的冒烟测试必须走**真实推理路径**。
若它自己写一份平行实现，测的就不是用户实际会走的那条路，等于没测。

反过来 `ann_predict` **不得** import `ann_agents`（会成环）。
两者只通过磁盘产物（`output/{tid}/model/`）和注册表 json 交互。

---

## 八、对外接口

```python
# 确定性内核（POST /predict 就是这么用的）
from .inference import load_bundle, predict, smoke_test
from .validate import validate_input, summarize
from .registry import list_models, get_model, match_models, pick_best
from .baseline import run_baseline

# 可选外壳（只有 /route 需要）
from .graph.predict_graph import create_predict_agent
```

最小可用示例（三行拿到预测结果）：
```python
rec    = get_model("ann_3f2a9c1b")            # 或 match_models(cols) + pick_best
bundle = load_bundle(rec["artifacts_dir"], task_type=rec["task_type"])
result = predict(df, bundle, rec)             # result["labels"] / result["values"]
```

- `POST /predict`、`GET /models` → 直调内核，**不经过图**
- `/route` 的 predict 分支 → 走图（要 interrupt 问用户时）

模型管理（也直调内核）：

| 端点 | 作用 |
|---|---|
| `DELETE /models/{id}` | 删一个模型（移出清单 + 删文件），不可逆 |
| `GET /models/orphans` | 列出占磁盘但不可用的残留目录，只报告 |
| `DELETE /models/orphans?confirm=true` | 批量清残留，不可逆 |

⚠️ 路由注册顺序：`/models/orphans` **必须在** `/models/{model_id}` 之前，
否则前者会被后者当成 `model_id="orphans"` 吞掉。`_doc_selftest` 有一条守这个。

三种 interrupt（都复用已跑通的 `missing_target` 机制：`thread_id` + `resume_value`）：

| kind | 何时 | resume_value |
|---|---|---|
| `pick_model` | 多个模型匹配度接近 | `{"action":"pick","model_id":"..."}` |
| `invalid_input` | 校验有硬错误 | `{"action":"retry"}` / `{"action":"force"}` |
| `confirm_mapping` | 列名语义映射待确认（**二期，未实现**） | — |

前端契约见 `docs_开发日志/对接文档.txt` **第七节**（含可直接抄的 JS）。

---

## 九、当前状态与待办

**已完成**：M1（训练侧欠账）→ M2（内核）→ M3（外壳+接线）。
自测 231 项 + 真机 23 项全绿；训练侧回归 170 项、既有回归 68 项未受影响。

**待办**：
- `confirm_mapping`（"客户等级" vs "等级"这类同义列映射，需 LLM + 用户确认）—— 二期
- 走 `/route` 自然语言入口的真机验证（当前真机测的是直驱 mining 子图 + 本地预测内核）
- 模型保留策略细则（现为每目标列保留 top3，只裁注册表不删磁盘产物）

**改代码前建议**：
1. 新功能优先加在内核（`inference.py` 等），图只做转发
2. 动了事件字段/接口返回 → 跑 `_doc_selftest`（守文档与代码一致）
3. 动了 skill 模板 → 跑 `_skill_selftest` + `_e2e_selftest`
   （markdown 里的代码平时从不执行，写完没验的代码会静默出错）
