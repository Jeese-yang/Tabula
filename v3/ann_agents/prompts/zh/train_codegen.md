<!-- prompt:config -->
## 已预定义的训练配置常量（直接引用，不要重新定义、不要修改其值）:<!-- prompt:generate -->

请生成完整可执行代码（直接输出代码，不要用 markdown 包裹）:<!-- prompt:retry -->

## 上次生成的代码检查失败:
{v1}
请修复后重新生成完整代码。<!-- prompt:preprocessed -->

## 预处理阶段说明:
预处理代码已生成，会在训练脚本之前执行，产出 X_train/X_val/y_train/y_val、并落盘 scaler.pkl/feature_cols.json/label_map.json。
训练脚本应假设这些变量已在同一运行环境就绪，直接使用（不要重复读文件/重新划分）。<!-- prompt:prepare -->

## 数据准备说明(无独立预处理阶段,训练脚本须自行完成,务必遵守以下铁律):
1. 读 DATA_PATH 后,只保留选定特征列 + 标签列:
   df = df[{v1!r} + {v2!r} + [{v3!r}]]
   绝不能用'所有原始列除标签',否则订单号/身份证号等未编码字符串列会让 astype(float) 崩(could not convert string to float).
2. 丢弃标签为空的行: df = df.dropna(subset=[{v4!r}]).reset_index(drop=True).标签缺失只能删行,不能填充,否则训练时 sklearn 指标抛 Input contains NaN.
3. 数值特征填中位数,类别特征填众数,确保 X 无 NaN.
4. 类别特征必须 one-hot(pd.get_dummies)后才能进网络.
5. 先 train_test_split(必须固定 random_state=RANDOM_SEED) 再 fit scaler(防数据泄露,并保证相邻优化轮验证切分一致).
6. 落盘 scaler.pkl / feature_cols.json / label_map.json(分类)到 OUTPUT_DIR.

## 代码规范铁律(极重要):
生成的 Python 代码中,所有标点符号(逗号/句号/引号/括号/冒号)必须是 ASCII 半角字符,严禁出现任何中文全角标点(如 ，。；：''""（）).中文只允许出现在字符串字面量内部,注释也一律用 ASCII 标点,否则 Python 会报 SyntaxError: invalid character.<!-- prompt:lessons -->

## 历史教训（来自过往训练经验，务必遵守）:
<!-- prompt:model_hints -->

本模型的特征工程偏好：
<!-- prompt:runtime_error -->
上一轮训练脚本在沙箱内运行时报错（请针对性修复，不要重复同样的写法）:
<!-- prompt:features -->

## 特征工程指令:
<!-- prompt:catboost -->
按选中训练 Skill 的输出要求只生成 fit_model 函数。训练入口传入本轮参数、训练集、验证集和类别列，并负责调用函数及保存模型。
