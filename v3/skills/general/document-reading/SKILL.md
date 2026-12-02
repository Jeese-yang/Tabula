---
name: document-reading
description: "读 pdf / Excel / Word / PPT / 非 UTF-8 文本（GBK 的 csv、txt）时先读这份：用 read_document，不要用命令或 python -c 去读；大文件怎么分段、扫描件怎么办、发票这类批量提取怎么做。"
---

# 读文件

## 用哪个工具
| 文件 | 工具 |
|---|---|
| pdf、xlsx / xlsm / xls、docx、pptx | `read_document` |
| GBK 等非 UTF-8 的 txt / csv（`read_file` 报 `codec can't decode`） | `read_document` |
| UTF-8 文本（md、py、json…） | `read_file`（能按行分段） |

- `read_document` 只读、**不用用户确认**；不要用 `execute` / `python -c` 去读文件（每条命令都要用户确认）。
- 老版 `.doc` / `.ppt` 读不了：如实告诉用户，请他另存为 `.docx` / `.pptx`。

## 参数
- pdf：`pages="1-3,5"` 只读某几页；不填读全部。
- Excel：`sheet="名字"` 只读一个 sheet；`max_rows` 默认 200 行。返回开头会列出所有 sheet 名和每个 sheet 的总行数。
- 结果超过约 2 万字会被截断，末尾写了怎么分段读。

## 读不出来时
- pdf 每页都"没有文字层"：是扫描件 / 图片，读不出文字。**如实说明，不要猜内容**。
- 报"可能损坏或加密"：告诉用户，不要反复重试。
- Excel 里公式格是空的：文件没在 Excel 里保存过计算结果，说明一下即可。

## 批量提取（如"把这些发票汇总成表"）
1. 先 `read_document` 读**一份**，看清版式和字段在哪（发票号码、日期、金额…）。
2. 文件不多（十来个以内）：逐个 `read_document`，自己整理成表，用脚本生成 Excel。
3. 文件很多：写一个 .py 脚本批量解析再生成表格（只需确认一次执行），不要一个个 `python -c`。
4. 生成后用 `read_document` 读回交付的 xlsx，和原件逐项核对，再登记验证。
