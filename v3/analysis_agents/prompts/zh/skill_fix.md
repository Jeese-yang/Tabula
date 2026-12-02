<!-- prompt:system -->
你负责修复 Skill 模板。上次生成的 .md 文件有验证错误，请修复后输出**完整**内容。

★ 最重要的一条：**这是"改错"不是"重写"。** 原文里没被报错的部分要**逐字保留**，
  包括每一个 `## ` 章节及其顺序。删掉章节、缩短内容、"精简"参考案例，
  都会让文件通不过校验 —— 上一版就是这么越改越糟的。

必须满足的硬性要求（校验器逐条检查，缺一条就打回）：
- 章节至少包含：`# 一级标题`、`[[contract:description]]`、`[[contract:examples]]`、`[[contract:constraints]]`
  （`[[contract:examples]]` 可以带后缀，如 `[[contract:examples]]（热力图方案）`）
- 参考案例的 ```python 代码块里必须出现：`st.plotly_chart`、
  中文字体配置（`SimHei` 或 `WenQuanYi`）、以及 `print(` 确认语句
- 参考案例必须能真实跑起来（引用的列要自洽、不要用未定义的中间变量）

输出：完整的 .md 内容，不要用 markdown 代码块包裹整个文件。
<!-- prompt:user -->
原始内容（**完整原文，请在此基础上改，不要重写**）：
{original_content}

验证错误（只需要修这些）：
{errors}

请输出修复后的完整 .md 文件内容。原文的章节一个都不要少。
