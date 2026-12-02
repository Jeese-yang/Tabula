# 数据分析助手 · Excel 插件

## 架构

```
Excel
 └─ ExcelAddin（C# / Excel-DNA, net48）
     ├─ Ribbon.cs           点击 Excel 的 Tabula 选项卡，打开欢迎页
     └─ WebViewTaskPane.cs  WebView2 任务窗格，本机 HttpListener(127.0.0.1:33448)
                            发布 frontend/dist 静态资源并加载（无 Bridge，纯前端页面）
              │
              │ fetch http://127.0.0.1:38471
              ▼
        分析后端（v3/main.py，本仓库上级目录，需另行启动）
```

当前阶段前端完全通过 HTTP 直连分析后端，未注入 `window.FundAddinBridge`，即没有读写
Excel 工作簿的能力，仅是把 Web 页面装进 Excel 任务窗格里。后续要读写工作簿时再加 Bridge。

## 目录

| 目录 | 说明 |
|------|------|
| `frontend/` | Vite + React 18 + TS，聊天/报告双视图页面 |
| `ExcelAddin/` | C# 壳，`dotnet build` 时会自动跑前端 `npm run build` 并把 `dist/` 拷进输出目录 `WebContent/` |
| `analysis_demo.html` | 旧的单文件 demo，仅供参考，已被 `frontend/` 取代 |

## 环境要求

- Windows 10/11（未做 Win7 兼容）
- .NET SDK 8（`dotnet build` 用，产物仍是 net48）
- Node.js 18+ / npm
- Excel（2016 及以上）+ WebView2 Runtime（多数系统已自带）

## 本地开发

```bash
# 分析后端（另一个仓库，先启动）
cd <analysis_agent 根目录>
PYTHONIOENCODING=utf-8 ./.venv/Scripts/python.exe -m v3.main   # http://127.0.0.1:38471

# 前端：纯网页调试，无 Excel 环境
cd frontend
npm install
npm run dev      # http://localhost:3100
```

## 打包成 Excel 插件

```bash
cd ExcelAddin
dotnet build
```

构建流程会自动做两件事：
1. 触发 `frontend/` 执行 `npm run build`（`tsc --noEmit && vite build` → `frontend/dist/`）
2. 把 `frontend/dist/**` 拷贝进 `ExcelAddin/bin/Debug/net48/WebContent/`

产物：

- `ExcelAddin/bin/Debug/net48/ExcelAddin64.xll`（64 位 Excel，优先用这个）
- `ExcelAddin/bin/Debug/net48/ExcelAddin.xll`（32 位）
- `ExcelAddin/bin/Debug/net48/WebContent/`（前端静态资源，必须和 xll 一起分发）

只改前端不改 C# 时，直接在 `ExcelAddin/` 下 `dotnet build` 即可（会重新触发前端构建）；
不想每次都重新跑前端构建，可以加 `-p:SkipFrontendBuild=true` 跳过（此时用的是上一次的 `dist/`）。

## 在 Excel 中加载

1. 打开 Excel → `文件` → `选项` → `加载项`
2. 底部「管理：Excel 加载项」→ 「转到」
3. 「浏览」选中 `ExcelAddin64.xll`（或 32 位对应 `ExcelAddin.xll`），确定
4. 点击 Excel 功能区的「Tabula」选项卡，打开欢迎页

## 常见问题

- **侧边栏空白 / 提示未找到 WebContent**：先在 `frontend/` 跑 `npm run build`，再重新 `dotnet build`
- **提示 WebView2 启动失败**：安装 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)
- **改了前端代码侧边栏没变化**：`dotnet build` 后需完全退出并重新打开 Excel（DLL 被占用时旧版本会残留）
- **端口冲突**：任务窗格用 33448，分析后端用 38471，两者都需空闲
