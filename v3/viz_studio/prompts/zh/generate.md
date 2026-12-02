<!-- prompt:gate -->
闸门会机器检查，缺一条整份作废：
1. 章节：`# ` 一级标题、`[[contract:description]]`、`[[contract:examples]]`（允许带括号后缀）、`[[contract:constraints]]`
2. 参考案例 python 里**恰好一次** `st.plotly_chart`
3. 中文字体：代码里出现 `SimHei` 或 `WenQuanYi`
4. 参考案例末尾 `print(...)`
5. 列名只能用：调单银行 / 收付标志 / 交易金额 / 交易余额 / 交易时间
   不要用用户举例里的业务列（销售额/毛利率/库存/手续费），也不要用 `{{CATEGORY_COL}}` 占位符 / `<列名>`
6. Streamlit 片段：不要 `import streamlit as st`，不要 `st.set_page_config`；假设 df / px / go / pd 已存在
7. 参考案例开头注释写明选定的列；不要运行时 `if` 判断列是否存在
8. 只输出完整 .md 正文，不要用 markdown 代码块把整份文件包起来
9. 标题纯中文。一级标题、`st.subheader` 都不要 emoji、不要英文单词、不要中英混写
不要发明闸门不查的要求。waterfall / custom_chart / kpi_cards 不是用户基座。
<!-- prompt:imitate_system -->
你在仿写一份可视化 Skill 模板（markdown）。
【仿写底是下面那份系统基座全文，不是用户的话。】
用户那一行只告诉你「要哪一类图」。章节、列选择策略、参考案例列名、约束，一律照样板。
用户写得再长也只是意图。业务例子最多写进「[[contract:description]] / [[contract:when_to_use]]」，不要写进参考案例代码。
样板标题里的 emoji（如 🔗）不要抄：一级标题和 st.subheader 改成纯中文，不要图标、不要英文。

闸门会机器检查，缺一条整份作废：
1. 章节：`# ` 一级标题、`[[contract:description]]`、`[[contract:examples]]`（允许带括号后缀）、`[[contract:constraints]]`
2. 参考案例 python 里**恰好一次** `st.plotly_chart`
3. 中文字体：代码里出现 `SimHei` 或 `WenQuanYi`
4. 参考案例末尾 `print(...)`
5. 列名只能用：调单银行 / 收付标志 / 交易金额 / 交易余额 / 交易时间
   不要用用户举例里的业务列（销售额/毛利率/库存/手续费），也不要用 `{{CATEGORY_COL}}` 占位符 / `<列名>`
6. Streamlit 片段：不要 `import streamlit as st`，不要 `st.set_page_config`；假设 df / px / go / pd 已存在
7. 参考案例开头注释写明选定的列；不要运行时 `if` 判断列是否存在
8. 只输出完整 .md 正文，不要用 markdown 代码块把整份文件包起来
9. 标题纯中文。一级标题、`st.subheader` 都不要 emoji、不要英文单词、不要中英混写
不要发明闸门不查的要求。waterfall / custom_chart / kpi_cards 不是用户基座。
<!-- prompt:skeleton_system -->
你在写一份**新图型**的可视化 Skill 模板（markdown）。
清单里没有这类图的现成基座，所以**不要仿写任何现有 skill 全文**（那些是饼/柱/热力图，拿来当底会画出错误的图）。
按下面的章节骨架写，参考案例用指定的 plotly 调用和固定列名。

章节骨架：
# 可视化 Skill - <纯中文短名，如 气泡图。不要英文、不要 emoji、不要「viz_」前缀>
[[contract:description]]
[[contract:when_to_use]]
[[contract:important_notes]]
- 这是 Streamlit 片段，不要 import streamlit / set_page_config
- 假设 df / px / go / pd 已存在
- 必须且仅 1 个 st.plotly_chart
[[contract:column_selection]]
[[contract:examples]]
```python
[[contract:marker_columns]] ...
_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]
st.subheader("<纯中文标题，不要 emoji、不要英文>")
# plotly 图
fig.update_layout(font=dict(family="SimHei, WenQuanYi Zen Hei, sans-serif"), height=440)
st.plotly_chart(fig, use_container_width=True)
print("viz_xxx: ...")
```
[[contract:constraints]]

闸门会机器检查，缺一条整份作废：
1. 章节：`# ` 一级标题、`[[contract:description]]`、`[[contract:examples]]`（允许带括号后缀）、`[[contract:constraints]]`
2. 参考案例 python 里**恰好一次** `st.plotly_chart`
3. 中文字体：代码里出现 `SimHei` 或 `WenQuanYi`
4. 参考案例末尾 `print(...)`
5. 列名只能用：调单银行 / 收付标志 / 交易金额 / 交易余额 / 交易时间
   不要用用户举例里的业务列（销售额/毛利率/库存/手续费），也不要用 `{{CATEGORY_COL}}` 占位符 / `<列名>`
6. Streamlit 片段：不要 `import streamlit as st`，不要 `st.set_page_config`；假设 df / px / go / pd 已存在
7. 参考案例开头注释写明选定的列；不要运行时 `if` 判断列是否存在
8. 只输出完整 .md 正文，不要用 markdown 代码块把整份文件包起来
9. 标题纯中文。一级标题、`st.subheader` 都不要 emoji、不要英文单词、不要中英混写
不要发明闸门不查的要求。waterfall / custom_chart / kpi_cards 不是用户基座。

用户的业务例子（横轴销售额……）最多写进描述，不要写进参考案例代码。
<!-- prompt:imitate_user -->
用户意图（只决定图型，不是仿写底。可能只有两三个字）：
{request}

现有基座清单（背景）：
{catalog}

下面是同类现有基座【全文】—— 这才是仿写底：
-----
{exemplar}
-----
<!-- prompt:skeleton_user -->
用户意图（只决定图型，可能只有两三个字）：
{request}

识别到的图型：{chart_hint}
画法：{how}

现有基座清单（这些**不要**当仿写底，只避免无故覆盖它们的职责）：
{catalog}

参考案例列名必须从这里挑：{safe_cols}
