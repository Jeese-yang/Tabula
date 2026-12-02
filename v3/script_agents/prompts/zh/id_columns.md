<!-- prompt:directive -->

## ★ 必须保持原样的列（数据保真硬要求）
下面这些列是【标识符】不是数值：{v1}
读表时**必须**指定它们为字符串，否则 pandas 会把它们转成数字，造成【静默的数据损坏】：
  · 18 位身份证号 110101199003078888 会变成 110101199003078896（末位被改）
  · 前导零编号 0012345 会变成 12345（零丢了）
这类错误不会报错、跑起来一切正常，用户拿到的表已经是错的。
正确写法：
```python
ID_COLUMNS = [{v2}]
# 只对存在的列指定 dtype，避免文件里没这列时 pandas 报错
_head = pd.read_excel(path, nrows=0)
_dtypes = {{c: str for c in ID_COLUMNS if c in _head.columns}}
df = pd.read_excel(path, dtype=_dtypes)
```
写出时也不要对这些列做数值转换。
