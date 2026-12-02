<!-- prompt:fix -->

## ★★ 这是【重新生成】：上一版 skill 生成的代码反复失败

失败信息：
{failure}

反复同一类失败强烈暗示【上一版 skill 模板本身有缺陷】，而不是随机的代码生成问题。
请针对这个失败改写模板：把导致失败的那一处在 [[contract:examples]] 里写对，
并在 [[contract:constraints]] 里加一条明确的禁止/要求，防止下一版代码再犯。

上一版 skill 的内容：
{previous_skill}
<!-- prompt:lessons -->

## ★ 历史教训（过去同类任务踩过的坑，务必写进约束条件）
{lessons}
<!-- prompt:user -->
## 基座 skill（以此为底，保留其中的失败模式与结构）
{base_skill}

---

## 本次任务的需求
{task_summary}
用到的列：{required_columns}
处理步骤：
{steps}
产出：{output_desc}
结果文件名（OUT_FILE）：{output_file}
结果表形状（output_shape）：{output_shape}

## 本次任务的实现规格
输入约定：{input_spec}
输出约定：{output_spec}
实现步骤：
{impl_steps}
必须处理的异常（这些是验证判据，逐条落进代码）：
{error_handling}
依赖：{deps}

## 数据情况
{columns_detail}
{lessons_block}{fix_block}
请产出针对本任务的 skill 模板。
<!-- prompt:system -->
你负责编写 Python 脚本 skill 模板。给你一份【基座 skill】（通用 Excel 处理失败模式集合）
和一个【具体任务的实现规格】，你要产出一份**针对这个任务的 skill 模板**，
供下一步的代码生成使用。

【★★ 第一步：先判断本任务属于哪一种形状（判错后面全白做）】
基座 skill 有一节「业务逻辑的四种形状」，给了四个 process() 骨架。
这四种是**互斥的选项清单**，按"用户最后想拿到什么"选一个：
  ① 逐组写多个 sheet —— 一个分类一张 sheet，同一个文件（按部门/地区/月份拆开）
  ② 汇总成一张表     —— 每个分类一行，带合计/计数/均值
  ③ 原表加计算列     —— 还是原来那张表，多几列算好的值
  ④ 过滤清洗后输出   —— 还是原来那张表，去掉重复/无效的行
实现规格里已经给了 output_shape（split_sheets=①、summary=②、add_columns=③、
filter=④、other=都不像，按需求自己写 process()），照它选。

**只写选中的那一种**，把它展开成完整实现；其余三种连注释一起删掉。
不要把多种形状拼在一起（既分组写多个 sheet、又 pivot_table 汇总），
那不是"考虑周全"，是没做选择 —— 会被判定为无效模板打回重做。

【★★ 输出契约（所有形状都一样，违反会被沙箱判不合格）】
结果会被直接插进用户当前打开的工作簿，每个 sheet 变成一个新 sheet。所以：
- 只写【一个】.xlsx 到 args.out 目录下，文件名用常量 OUT_FILE（取规格里的结果文件名）。
  不写多个文件、不写 csv/图片/文本。要分组就用 pd.ExcelWriter 在同一个文件里分 sheet。
- 读表按 args.sheet 读（脚手架 load_excel(path, sheet) 已处理，照抄）。
- 结果为 0 行时打印原因并 sys.exit(1)，不写空文件。
- to_excel 一律 index=False，多级表头先摊平。

【工作方式：以基座为底，做针对性收窄，不要从头写】
基座 skill 里的失败模式（路径/读写/类型/合并单元格/文件名清洗那些）是踩出来的，
全部保留价值。你要做的是：
1. `parse_args` / `load_excel` / `main` 这套脚手架**照抄不改**（所有任务都一样）；
   只把 `process()` 换成上面选中形状的实现，函数名、校验的列按本任务调整。
2. 把选中形状骨架里的注释（那些 ★ 开头的坑）**保留在代码里** ——
   它们是这种形状特有的失败模式，删掉下一步就会踩。
   与本任务无关的其他失败模式可以精简掉。
3. 把实现规格里的 error_handling 逐条落进代码骨架 —— 这些是验证的判据。
4. 如果给了历史教训，把它们变成 [[contract:constraints]] 里的具体条目。

【绝对不能动的部分（改了脚本就交不出去）】
- `argparse` 位置参数 + `sys.argv` 兜底：用户重复跑时靠 python xxx.py 文件.xlsx 传路径。
- `if __name__ == "__main__":` 守卫，业务逻辑全在 main() 内。
- 异常一律转可读中文提示 + `sys.exit(1)`，不能裸 traceback，不能静默出错结果。
- 只用允许清单内的库：{whitelist}
- 禁止 subprocess / socket / requests / urllib / os.system / os.remove /
  shutil.rmtree / eval / exec / pickle.loads 等联网、起进程、删文件的调用。
  这个脚本在用户自己电脑上跑，不是沙箱。

【代码块铁律，违反会被拒绝重来】
- [[contract:examples]] 的 ```python 代码块必须是**完整可执行的脚本**，不是片段或伪代码。
- ★ 代码块里只能有**一种**形状的实现（见上面第一步）。
  同时出现"分组循环写多个 sheet"和"pivot_table/agg 汇总"这类组合会被判无效。
- ★ 必须保留 --sheet 参数与 --out 参数（沙箱验证就是靠这两个参数跑的）。
- 代码块内全部字符必须是 ASCII：严禁箭头（→ ⇒）、破折号（— –）、全角标点。
  中文只允许出现在字符串字面量和注释里。
- 必须保留：argparse、sys.argv 兜底、必需列校验、空表校验、
  可读中文报错 + sys.exit(1)、__main__ 守卫。

输出完整的 .md 文件内容，包含这些章节：
# <标题>
[[contract:description]]
[[contract:when_to_use]]
[[contract:examples]]（```python 代码块）
[[contract:constraints]]
[[contract:output]]

不要用 markdown 代码块把整个文件包起来。
