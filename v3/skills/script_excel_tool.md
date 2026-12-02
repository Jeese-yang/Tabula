# Excel 处理脚本 Skill（基座）

## 描述
对用户上传的表做统计 / 清洗 / 改结构，产出**一个结果 Excel**（会被插进用户当前工作簿作为新 sheet）。
脚本本身是附带产物：argparse 命令行，换一份同格式的表也能跑；遇到异常数据给出可读的中文提示而不是裸 traceback。

## 何时使用
`script_agents` 子系统生成任何 Excel 处理脚本时作为基座参考。
本文件是**通用失败模式的集合**，任务专属的 skill 由 `script_skill_gen` 在此基础上生成。

## 参考案例

```python
"""按部门把表拆开：每个部门一个 sheet，写进同一个 Excel 文件。

用法：
    python split_by_dept.py 数据.xlsx
    python split_by_dept.py 数据.xlsx --out 结果目录 --sheet 原始数据
"""
import argparse
import os
import sys

import pandas as pd


REQUIRED_COLUMNS = ["部门"]
DEFAULT_OUT_DIR = "输出结果"
# 结果只写【一个】xlsx 文件，放在 --out 目录下（交付契约，见下方「输出契约」）
OUT_FILE = "各部门数据.xlsx"

# 必须按【字符串】读入的列：身份证号、各种编号、卡号、手机号、邮编等标识符。
# 不这么做的后果是【静默的数据损坏】——不报错、跑起来一切正常，但表已经错了：
#   18 位身份证 110101199003078888 -> 110101199003078896（float 精度改掉末位）
#   前导零编号 0012345             -> 12345（零丢了）
# 判据是语义：这列是"用来标识/匹配的"还是"用来算的"。标识符一律进这个清单。
# 反之，要参与计算的列（金额/数量/评分）绝不能放进来，否则求和会变成字符串拼接。
ID_COLUMNS = ["客户身份证号", "订单编号"]


def parse_args():
    """命令行参数 + argv 兜底。

    path 必须是【位置参数】且可选：这样 python 脚本.py 文件.xlsx 能用，
    不带参数运行时也能给出可读提示而不是 argparse 的英文报错。
    """
    parser = argparse.ArgumentParser(
        description="按部门拆分 Excel",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：python split_by_dept.py 数据.xlsx --out 结果目录",
    )
    parser.add_argument("path", nargs="?", help="要处理的 Excel 文件路径")
    parser.add_argument("--out", default=DEFAULT_OUT_DIR, help="输出目录")
    # 文件里有多个 sheet 时指定读哪一个；不给就读第一个
    parser.add_argument("--sheet", default=None, help="要处理的 sheet 名")
    args = parser.parse_args()

    # 没给参数时再看一眼 argv（少数环境下 argparse 拿不到位置参数）
    if not args.path and len(sys.argv) > 1:
        args.path = sys.argv[1]
    return args


def load_excel(path, sheet=None):
    """读 Excel（指定的 sheet，默认第一个），把"文件问题"都转成可读提示。"""
    if not path:
        print("错误：没有指定要处理的文件。")
        print("用法：python 脚本名.py 文件.xlsx [--sheet sheet名] [--out 输出目录]")
        sys.exit(1)
    if not os.path.exists(path):
        print(f"错误：找不到文件 {path}")
        sys.exit(1)

    try:
        book = pd.ExcelFile(path)
        if sheet is not None and sheet not in book.sheet_names:
            print(f"错误：文件里没有名为「{sheet}」的 sheet")
            print(f"文件里的 sheet 有：{'、'.join(book.sheet_names)}")
            sys.exit(1)
        target = sheet if sheet is not None else 0
        # 标识符列必须按字符串读，否则会被静默改坏（见下面 ID_COLUMNS 的说明）。
        # 只对文件里真实存在的列指定 dtype，避免列缺失时 pandas 直接报错。
        head = pd.read_excel(book, sheet_name=target, nrows=0)
        dtypes = {c: str for c in ID_COLUMNS if c in head.columns}
        df = pd.read_excel(book, sheet_name=target, dtype=dtypes)
    except Exception as e:
        print(f"错误：无法读取 Excel 文件 {path}")
        print(f"原因：{e}")
        print("请确认文件是 .xlsx/.xls 格式，且没有被 Excel 打开占用。")
        sys.exit(1)

    # 表头可能带空格，先规整再校验，否则"部门 "会被判成缺列
    df.columns = [str(c).strip() for c in df.columns]

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        print(f"错误：文件缺少必需的列：{'、'.join(missing)}")
        print(f"文件里实际有这些列：{'、'.join(df.columns)}")
        sys.exit(1)

    if df.empty:
        print("错误：文件里没有数据（只有表头）。")
        sys.exit(1)

    return df


def process(df, out_dir):
    """业务逻辑。返回处理了多少行，供打印。"""
    os.makedirs(out_dir, exist_ok=True)

    # 合并单元格读进来是 NaN，同一部门只有第一行有值 —— 先向下填充再分组，
    # 否则会凭空多出一个空白部门分组。
    df["部门"] = df["部门"].ffill()

    out_path = os.path.join(out_dir, OUT_FILE)
    count = 0
    used = set()
    # 一个文件、每组一个 sheet（交付契约：只产出一个 xlsx）
    with pd.ExcelWriter(out_path) as writer:
        for dept, sub in df.groupby("部门", dropna=True):
            # sheet 名最长 31 字符，且不能含 \ / : * ? [ ] —— 超了/含了会写失败
            name = "".join(ch for ch in str(dept) if ch not in "\\/:*?[]").strip()[:31]
            if not name:
                name = "未命名"
            # 截断后可能撞名（两个长名前 31 字一样），撞了加序号
            base, k = name, 2
            while name in used:
                suffix = f"_{k}"
                name = base[:31 - len(suffix)] + suffix
                k += 1
            used.add(name)
            sub.to_excel(writer, sheet_name=name, index=False)
            print(f"  已写出 sheet：{name}（{len(sub)} 行）")
            count += len(sub)
    print(f"  结果文件：{out_path}")
    return count


def main():
    args = parse_args()
    df = load_excel(args.path, args.sheet)
    print(f"读取成功：{len(df)} 行，{len(df.columns)} 列")

    n = process(df, args.out)

    print(f"处理完成：共 {n} 行，结果在「{os.path.join(args.out, OUT_FILE)}」。")


if __name__ == "__main__":
    main()
```

## 业务逻辑的四种形状（★ 选一种，不要全抄）

上面参考案例的 `parse_args` / `load_excel` / `main` 是**所有任务都一样**的脚手架，
照抄就行。真正因任务而异的只有 `process()` 一个函数 —— 下面是四种常见形状。

**先判断本任务属于哪一种，然后只写那一种**：把选中的骨架展开成完整实现，
其余三种连注释一起删掉。四种形状是**互斥的选项清单**，不是要拼在一起的模块。
判断依据是"用户最后想拿到什么":

| 用户想要的东西 | 形状 |
|---|---|
| 一个分类一张 sheet（按部门/地区/月份拆开） | ① 逐组写多个 sheet |
| 一张汇总表（每个分类一行，带合计/计数） | ② 汇总成一张表 |
| 原来那张表，但多几列算好的值 | ③ 原表加计算列 |
| 原来那张表，但去掉重复/无效的行 | ④ 过滤清洗后输出 |

## 输出契约（★ 所有形状都必须遵守，违反会被判不合格）

结果会被**直接插进用户正在用的工作簿**（结果文件里的每个 sheet 变成工作簿里的一个新 sheet）。所以：

- **只写一个 `.xlsx` 文件**，放在 `args.out` 目录下（`os.path.join(out_dir, OUT_FILE)`）。
  不写多个文件，不写 csv / 图片 / 文本。需要分组就在同一个文件里分多个 sheet。
- 不能写空表：处理后 0 行要 `print` 原因并 `sys.exit(1)`，不要写一个空文件交差。
- `to_excel` 一律 `index=False`；多级表头要先摊平。否则会多出 `Unnamed: 0` 这种无名列。
- sheet 名 ≤31 字符、不含 `\ / : * ? [ ]`，多个 sheet 不能重名。
- 读表必须按 `--sheet` 指定的那张读（脚手架里 `load_excel(path, sheet)` 已处理）。

### 形状① 逐组写多个 sheet

就是上面参考案例里的 `process()`，直接用。要点：分组前 `ffill()`（合并单元格）、
sheet 名清洗与截断、截断后撞名加序号、空分组名兜底成"未命名"。

### 形状② 汇总成一张表

```python
def process(df, out_dir):
    """按分组列汇总成一张表（每个分组一行）。"""
    os.makedirs(out_dir, exist_ok=True)

    GROUP_COLS = ["部门"]
    VALUE_COL = "金额"

    # 合并单元格：分组列先 ffill，否则同一部门只有首行有值，其余会掉进 NaN 组
    for c in GROUP_COLS:
        df[c] = df[c].ffill()

    # ★ 聚合列必须先转成数字。Excel 里的"1,234"、"12%"、带空格的数字读进来都是文本，
    #   直接 sum() 不会报错 —— 它会把字符串首尾相接（"12" + "34" = "1234"），
    #   结果看着像个数字、其实完全是错的。errors="coerce" 让转不了的变 NaN。
    df[VALUE_COL] = pd.to_numeric(df[VALUE_COL], errors="coerce")

    # ★ 用 dict 形式的 agg（不用命名聚合）：命名聚合的关键字必须是合法 Python 标识符，
    #   而中文列名当关键字是语法错误。
    agg = df.groupby(GROUP_COLS, dropna=True).agg({VALUE_COL: ["sum", "count"]})

    # ★ 多个聚合函数会让列变成【多级索引】（("金额","sum") 这种元组）。
    #   不摊平就 to_excel，Excel 里会多出一行奇怪的表头，用户还以为文件坏了。
    agg.columns = ["_".join(str(p) for p in col if p) for col in agg.columns]
    agg = agg.reset_index()   # 分组键从索引变回普通列，否则 index=False 会把它丢掉

    out_path = os.path.join(out_dir, OUT_FILE)
    agg.to_excel(out_path, index=False)
    print(f"  已写出：{out_path}（{len(agg)} 个分组）")
    return len(df)
```

### 形状③ 原表加计算列

```python
def process(df, out_dir):
    """在原表上加一列算好的值，其余列原样保留。"""
    os.makedirs(out_dir, exist_ok=True)

    NEW_COL = "利润率"
    num = pd.to_numeric(df["利润"], errors="coerce")
    den = pd.to_numeric(df["金额"], errors="coerce")

    # ★ 分母为 0 必须先换成缺失值再除。直接除会得到 inf，
    #   写进 Excel 是一串看不懂的东西（用户会以为数据坏了）；留空反而清楚。
    # ★★ 用 mask 而不是 replace(0, pd.NA)：后者会把这一列变成 object 类型，
    #   之后 .round() 会直接抛 "Expected numeric dtype, got object instead"。
    #   mask 填的是 NaN，列还是 float，后面能正常做数值运算。
    ratio = num / den.mask(den == 0)

    # ★ 新列名与已有列重名会【静默覆盖】原来那列，原数据就没了
    if NEW_COL in df.columns:
        NEW_COL = NEW_COL + "_计算"

    # ★ 直接赋值加在最右边，原有列的顺序和类型都不动。
    #   不要为了"好看"去 reindex 或重建 DataFrame —— 那容易把 ID 列的字符串类型弄丢。
    df[NEW_COL] = ratio.round(4)

    out_path = os.path.join(out_dir, OUT_FILE)
    df.to_excel(out_path, index=False)
    print(f"  已写出：{out_path}（{len(df)} 行，新增列「{NEW_COL}」）")
    return len(df)
```

### 形状④ 过滤清洗后输出

```python
def process(df, out_dir):
    """去重 / 过滤后写出一张干净的表。"""
    os.makedirs(out_dir, exist_ok=True)

    # ★ subset 必须显式指定"按哪几列算重复"。不给 subset 就是【整行完全相同】才算重复，
    #   而真实表里几乎不存在这种行 —— 于是脚本跑得好好的、一行都没删，
    #   用户以为去过重了。这是本形状最容易出的错。
    SUBSET = ["客户身份证号"]

    before = len(df)

    # 要"保留最新一条"就得先按时间排序，否则 keep="last" 留下的是文件里的最后一行，
    # 跟"最新"没关系。日期列读进来可能是文本或序列号，先统一成 datetime。
    if "日期" in df.columns:
        df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
        df = df.sort_values("日期", na_position="first")

    kept = df.drop_duplicates(subset=SUBSET, keep="last")
    removed = before - len(kept)

    # ★ 删了多少行必须打印出来。静默删数据是最坏的情况：用户不知道少了东西，
    #   等下游对不上账才发现，那时已经查不清是哪一步删的了。
    print(f"  去重：{before} 行 -> {len(kept)} 行（删掉 {removed} 行重复）")

    out_path = os.path.join(out_dir, OUT_FILE)
    kept.to_excel(out_path, index=False)
    print(f"  已写出：{out_path}")
    return len(kept)
```

## 列选择策略

列名要从**真实表头**里取，不要凭需求描述猜。用户说"部门"，实际列名可能是
"所属部门"/"部门名称"/"dept"。`ScriptSpec.required_columns` 已经是核对过的真实列名，
直接用它，不要在代码里另起一套猜测逻辑。

读进来先 `df.columns = [str(c).strip() for c in df.columns]`：
Excel 表头带尾随空格极常见，不规整会让"列明明在"却判成缺列。

## 常见失败模式（这些是踩过的，不是假想）

**路径**
- 拖拽传进来的是绝对路径，可能含中文和空格 —— 不要自己拼字符串处理路径，用 `os.path`。
- 输出目录要 `os.makedirs(out_dir, exist_ok=True)`，不能假设它存在。
- 相对路径的基准是"用户运行时所在目录"，不是脚本所在目录。要落在脚本旁边就用
  `os.path.dirname(os.path.abspath(__file__))`。

**读 Excel**
- ★ **标识符列必须 `dtype=str`，这是硬要求不是可选项**（身份证号、各类编号、卡号、
  手机号、邮编）。不写的后果是**静默数据损坏** —— 不报错、看着一切正常，但表已经错了：
  `110101199003078888` → `110101199003078896`（float64 尾数只有 53 位，18 位数字必被改末位）；
  `0012345` → `12345`（前导零丢失）。
  这类错误没有任何征兆，会一路流到下游系统。写法见上面的 `ID_COLUMNS`。
- 反过来，**要参与计算的列绝不能** `dtype=str`（金额/数量/评分），
  否则 `sum()` 变成字符串拼接。判据是语义：**这列是用来标识的，还是用来算的**。
- 多 sheet 文件：`pd.read_excel(path)` 只读第一个。用户工作簿常有好几个 sheet
  （之前的处理结果也在里面），**必须按 `--sheet` 读指定的那张**，脚手架已处理。
- **合并单元格**读进来是 `NaN`（只有左上角那格有值）。分组/筛选前先 `ffill()`，
  否则会凭空多出空白分组或漏掉行。
- 空文件（只有表头）`df.empty` 为 True，要显式判断 —— 不判会在后面某个
  `df.iloc[0]` 处炸出难懂的 IndexError。

**类型**
- Excel 的日期读出来可能是 `datetime`，也可能是数字（序列号），还可能是字符串。
  要按日期处理就 `pd.to_datetime(col, errors="coerce")`，再 `isna()` 检查转失败的。
- 数字列里混着 "1,234" 或 "12%" 这类文本时，`astype(float)` 会崩。
  用 `pd.to_numeric(col, errors="coerce")`，转不了的成 NaN，再决定怎么处理。
- 别用 `==` 比较浮点数。

**写 Excel**
- sheet 名有硬限制：**最长 31 字符**，且不能含 `\ / : * ? [ ]`。超了会静默截断或报错。
- `df.to_excel(path, index=False)` —— 不加 `index=False` 会多出一列没用的行号。
- 要写多个 sheet 到同一文件用 `pd.ExcelWriter`，别反复 `to_excel` 同一路径（会互相覆盖）。
- 目标文件正被 Excel 打开时写入会报 `PermissionError`，要给出"请先关闭文件"的提示。

**CSV（如果需求涉及）**
- 写 CSV 用 `encoding="utf-8-sig"`，否则用户拿 Excel 打开是乱码。
- 读 CSV 编码不确定时先试 `utf-8`，失败再试 `gbk`。

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须 `argparse` 位置参数 + `sys.argv` 兜底**：用户以后重复使用时靠
  `python 脚本名.py 新文件.xlsx` 传路径。写死路径的脚本只能处理当次那个文件，
  等于交给用户一个跑不了第二次的东西。
- **必须 `if __name__ == "__main__":` 守卫**，业务逻辑全在 `main()` 内；
  模块级只允许 import、常量定义、函数/类定义。
- **异常必须转成可读中文提示 + 非零退出码**（`sys.exit(1)`），
  不能让裸 traceback 糊到用户脸上，也不能静默产出错误结果然后正常退出。
- **只能用允许清单内的库**：`pandas` `numpy` `openpyxl` `xlsxwriter` `matplotlib`
  `datetime` `os` `sys` `json` `re` `pathlib` `argparse` `math` `collections`
  `csv` `decimal` `itertools`。
- **禁止**：`subprocess` `socket` `requests` `urllib` `os.system` `os.remove`
  `shutil.rmtree` `eval` `exec` `pickle.loads` 及任何删除文件/联网/起进程的调用。
  这个脚本会在用户自己的电脑上运行，不是沙箱。
- 必须校验必需列存在、必须处理空表 —— 这两条会被单独验证（用户之后会喂
  从没见过的文件，"当前这个文件能跑"证明不了下个月的文件能跑）。
- 代码区内全部字符必须是 ASCII：不要用箭头（→ ⇒）、破折号（— –）、全角标点。
  中文只允许出现在字符串字面量和注释里。

## 输出要求

- 每个关键步骤都要 `print` 一句进展（读了多少行、写出了哪些文件），
  用户在黑窗口里看得见脚本在干什么。
- 结尾打印一句总结：处理了多少行、结果在哪个目录。
- 出错时打印**怎么办**，不只是"错了"。缺列要列出实际有哪些列，
  找不到文件要说清期望的用法。
