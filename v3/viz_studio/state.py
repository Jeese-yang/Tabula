"""插入图状态。所有字段必须声明：LangGraph 会静默丢弃 schema 外的 key。"""
from __future__ import annotations

from typing import TypedDict


class VizInsertState(TypedDict, total=False):
    thread_id: str
    source_name: str          # 来稿文件名（可非规范），不是最终槽名
    draft_md: str             # 成品 md 正文
    apply: bool               # True=emit 后调 apply_viz_command；测试可关
    user_request: str         # 生成入口的用户原话。手动上传 md 时为空
    chart_hint: str           # 从原话确定性抽出的主图型（bubble_chart / …）。
                              # 归类只看正文，正文里的引申（「气泡是散点的扩展」）
                              # 会把无槽新图说成已有槽的同类；决策以这个为准。

    content_errors: list[str]  # 代码层硬拒（章节 / plotly / dry_run）
    classify: dict             # ClassifyResult.as_dict()
    forced_classify: dict      # 测试钩子：跳过 LLM，直接当归类结果

    needs_confirm: bool
    user_choice: str           # original | new；confirm 节点写入
    pending: dict              # decide_action 的 confirm 态，resume 后固化成 command
    compare_payload: dict      # 给 interrupt 看的对比材料（不含 LLM）

    command: dict              # insert / overwrite / reject（delete 不走本图）
    apply_result: dict


class VizPreviewState(TypedDict, total=False):
    """预览截图图状态。与插入图**平级隔离**，不共用字段。

    skill 没有数据源：code 里的列名来自参考案例，数据是现造的合成表。
    """
    thread_id: str
    name: str                  # 已入库的根名（槽）
    code: str                  # 参考案例代码（prepare 抽出）
    synth_cols: list[str]      # 合成表造了哪些列（拍失败时要报给用户）
    data_path: str             # 本机临时 xlsx，上传后即可删
    expected_types: list[str]  # 该槽在 yaml 里声明的 chart_types，评审据此判图型

    png_b64: str               # 截图结果；空 = 没拍到，save 不落盘
    page_error: str            # 页面上的 Streamlit 异常文本
    shot_stats: dict           # {charts_total, charts_visible}

    review: dict               # {quality: ok|warn|bad, comment: str, chart_type: str}
    saved_path: str            # 实际写入的 png 路径；空 = 没写
    error: str                 # 本图自身的失败原因（不是 skill 的问题时也填这里）


class VizGenState(TypedDict, total=False):
    """生成 skill 图状态。与插入 / 预览平级隔离。

    本图**只产出 md**，不写 yaml。HTTP 拿到 draft_md 再 invoke 插入图，
    写盘闸只有插入图一个。
    """
    thread_id: str
    user_request: str          # 用户一句话，或看图产出的短意图
    image_b64: str             # 可选：用户上传的 chart 截图（无前缀的 base64）
    image_mime: str            # image/png / image/jpeg
    forced_intent: str         # 测试钩子：跳过视觉模型，直接当看图结果
    forced_observation: dict   # 测试钩子：注入看图结构化结果
    chart_hint: str            # 从用户话抽出的图型（bubble_chart / pie_chart / …）
    mode: str                  # imitate = 清单有槽，喂全文；skeleton = 无槽，只给骨架
    exemplar_name: str         # imitate 时的样板根名；skeleton 时空
    exemplar_md: str           # imitate 时样板全文；skeleton 时空
    draft_md: str              # 生成的成品 md；空 = 没写成
    forced_draft: str          # 测试钩子：跳过 LLM，直接当生成结果
    error: str
