; ============================================================
;  Tabula —— Inno Setup 安装脚本（Inno Setup 6.7+）
;
;  ★ 本目录（packaged\）是独立项目：只认下面这些相对路径，前后端各自编译好后放进来。
;    dist\AnalysisBackend\   后端：后端项目跑 build_exe.py --dist <本目录>\dist 输出
;    dist\env.template       .env 模板：同上，一起输出
;    dist\net48\             插件：前端项目 bin\Release\net48 整个复制过来（pdb、publish\ 自动排除）
;    assets\                 图标 / 向导图：python assets\make_assets.py 由 资源图片\ 生成
;    output\                 安装包输出
;  编译："D:\appset\Inno Setup 6\ISCC.exe" Tabula.iss
;
;  ★ 本文件须保存为 UTF-8 带 BOM，否则中文会乱码。
;
;  安装布局（用户级，免管理员）：
;    %LOCALAPPDATA%\Programs\Tabula\
;      backend\   AnalysisBackend.exe + _internal\ + skills\ + .env（运行期还会生成 output/logs/memory/history）
;      addin\     ExcelAddin(64).xll + dll + WebContent\
;  为什么不装 Program Files：后端把 .env / output / skills 都写在 exe 同级，
;  Program Files 对普通用户只读，装进去后端第一次写文件就失败。
; ============================================================

#define AppName      "Tabula"
#define AppVer       "0.2.0"
#define AppPublisher "Tabula"
; SourcePath = 本 .iss 所在目录（末尾带 \）
#define Here         SourcePath
#define BackendDist  Here + "dist\AnalysisBackend"
#define EnvTemplate  Here + "dist\env.template"
#define AddinDist    Here + "dist\net48"
#define Assets       Here + "assets"
#define BackendExe   "AnalysisBackend.exe"

#if !DirExists(BackendDist)
  #error 找不到 dist\AnalysisBackend：在后端项目运行 build_exe.py --dist 指向本目录的 dist
#endif
#if !FileExists(EnvTemplate)
  #error 找不到 dist\env.template：在后端项目运行 build_exe.py --dist 指向本目录的 dist
#endif
#if !FileExists(AddinDist + "\ExcelAddin64.xll")
  #error 找不到 dist\net48\ExcelAddin64.xll：把前端 bin\Release\net48 复制到本目录 dist\ 下
#endif
#if !FileExists(Assets + "\icon.ico")
  #error 找不到 assets\icon.ico，先运行 assets\make_assets.py
#endif

[Setup]
AppId={{398FBB39-5E29-480A-89F0-AA2E15238B64}
AppName={#AppName}
AppVersion={#AppVer}
AppVerName={#AppName} {#AppVer}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#Here}output
OutputBaseFilename=Tabula_Setup_{#AppVer}
; ---- 品牌图 ----
; 多个文件逗号分隔，Setup 按当前 DPI 选最接近的一张（100% / 150% / 200%）
SetupIconFile={#Assets}\icon.ico
WizardImageFile={#Assets}\wizard_big_100.png,{#Assets}\wizard_big_150.png,{#Assets}\wizard_big_200.png
WizardSmallImageFile={#Assets}\wizard_small_100.png,{#Assets}\wizard_small_150.png,{#Assets}\wizard_small_200.png
; Inno 6 默认不显示欢迎页，左侧大图就只在完成页出现一次
DisableWelcomePage=no
UninstallDisplayIcon={app}\icon.ico
; ★ 不用 ultra64：1.1GB 的 solid 压缩在 ISCC（32 位进程）里实测 Out of memory。
;   max + 64MB 字典 + 多线程块是 32 位下稳定能过的组合，体积只比 ultra64 大几个百分点。
Compression=lzma2/max
LZMADictionarySize=65536
SolidCompression=yes
LZMANumBlockThreads=4
LZMAUseSeparateProcess=yes
WizardStyle=modern
UninstallDisplayName={cm:AppDisplayName}
; 安装向导弹出语言选择框，默认英语（不按系统语言自动切中文）；卸载自动沿用安装时所选语言
ShowLanguageDialog=yes
LanguageDetectionMethod=none
; 进程检测由 [Code] 自己做（Restart Manager 认不出 Excel 加载的 xll，也会把后端子进程漏掉）
CloseApplications=no

[Languages]
; 第一项为默认语言；compiler: 前缀 = ISCC 所在目录
Name: "en";  MessagesFile: "compiler:Default.isl"
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
; ---- 后端 ----
; _registry.json 单独处理：升级安装时不能用空表覆盖用户已经生成的 skill 变体登记
; ★ 排除 \.env 和运行期目录：有人在 dist 里放过开发用 .env（带真实密钥）或双击测过 exe，
;   整目录递归复制会把它们打进安装包，密钥就跟着发给了所有用户。.env 只能从 env.template 来。
Source: "{#BackendDist}\*"; DestDir: "{app}\backend"; \
  Excludes: "\.env,\skills\_registry.json,\output,\logs,\memory,\history"; \
  Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#BackendDist}\skills\_registry.json"; DestDir: "{app}\backend\skills"; \
  Flags: onlyifdoesntexist uninsneveruninstall
; .env：设置页会原地改写它（密钥都在里面），已存在绝不覆盖，卸载也不删
Source: "{#EnvTemplate}"; DestDir: "{app}\backend"; DestName: ".env"; \
  Flags: onlyifdoesntexist uninsneveruninstall

; ---- Excel 插件 ----
; "控制面板 → 程序和功能"里显示的图标
Source: "{#Assets}\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#AddinDist}\*"; DestDir: "{app}\addin"; Excludes: "*.pdb,publish"; \
  Flags: recursesubdirs createallsubdirs ignoreversion

[Dirs]
Name: "{app}\backend\output"
Name: "{app}\backend\logs"

[Icons]
; 兜底入口：插件没自动拉起后端时，用户可以手动启动
Name: "{group}\{cm:IconStartBackend}"; Filename: "{app}\backend\{#BackendExe}"; WorkingDir: "{app}\backend"
Name: "{group}\{cm:IconOpenConfig}"; Filename: "notepad.exe"; Parameters: """{app}\backend\.env"""
Name: "{group}\{cm:IconUninstall}"; Filename: "{uninstallexe}"

[InstallDelete]
; 升级安装切换语言时，清掉另一种语言的旧快捷方式，避免开始菜单出现中英双份入口
Type: files; Name: "{group}\启动后端服务.lnk"; Languages: en
Type: files; Name: "{group}\打开配置文件 (.env).lnk"; Languages: en
Type: files; Name: "{group}\卸载 {#AppName}.lnk"; Languages: en
Type: files; Name: "{group}\Start Backend Service.lnk"; Languages: chs
Type: files; Name: "{group}\Open Config (.env).lnk"; Languages: chs
Type: files; Name: "{group}\Uninstall {#AppName}.lnk"; Languages: chs

[UninstallRun]
; 后端 + 它拉起的 Streamlit（冻结态下 Streamlit 也是 AnalysisBackend.exe）
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM {#BackendExe}"; Flags: runhidden; \
  RunOnceId: "KillBackend"

[UninstallDelete]
; 运行期产物，总是删。
; 用户数据（.env / memory / history / skills）是否删由卸载时的询问决定，见 [Code] 的 usPostUninstall。
Type: filesandordirs; Name: "{app}\backend\output"
Type: filesandordirs; Name: "{app}\backend\logs"

[CustomMessages]
; ---- English (default) ----
en.AppDisplayName=Tabula · AI Spreadsheet Analysis
en.IconStartBackend=Start Backend Service
en.IconOpenConfig=Open Config (.env)
en.IconUninstall=Uninstall {#AppName}
en.ExcelRunning=Microsoft Excel is currently running.%n%nPlease save your work, close all Excel windows, and click "Retry".
en.ExcelRunningUninst=Microsoft Excel is currently running, so the add-in files cannot be removed.%n%nPlease close all Excel windows and click "Retry".
en.NetMissing=This application requires .NET Framework 4.8, which is not installed on this computer.%n%nOpen the Microsoft download page now? (Please re-run this installer after installing .NET Framework 4.8.)
en.NoExcel=Microsoft Excel (2016 / 2019 / 2021 / Microsoft 365) was not detected.%n%nContinue installing anyway? The add-in will take effect once Excel is installed.
en.WebView2Downloading=Downloading Microsoft Edge WebView2 Runtime...
en.WebView2Installing=Installing Microsoft Edge WebView2 Runtime...
en.WebView2Failed=Failed to install WebView2 Runtime (%1).%n%nThe add-in UI requires WebView2 to display. You can install it manually later from:%nhttps://go.microsoft.com/fwlink/p/?LinkId=2124703
en.BackendRunning=Stopping previous backend service...
en.FinishedHint=Installation complete.%n%nFirst-time setup: Open Excel -> Tabula pane -> Settings, and enter your model endpoint and API key.
en.AskDeleteData=Do you also want to delete Tabula's configuration and data?%n%nIncludes: API keys and settings (.env), history, learned experience, and generated skills.%n%n- Click "Yes": Delete everything for a clean state on next install%n- Click "No": Keep your data so you can continue using it if you reinstall

; ---- 简体中文 ----
chs.AppDisplayName=Tabula · 表格智能分析
chs.IconStartBackend=启动后端服务
chs.IconOpenConfig=打开配置文件 (.env)
chs.IconUninstall=卸载 {#AppName}
chs.ExcelRunning=检测到 Excel 正在运行。%n%n请保存工作并关闭所有 Excel 窗口，然后点“重试”。
chs.ExcelRunningUninst=检测到 Excel 正在运行，插件文件被占用无法删除。%n%n请关闭所有 Excel 窗口后点“重试”。
chs.NetMissing=本程序需要 .NET Framework 4.8，当前电脑未安装。%n%n是否打开微软下载页面？（安装完成后请重新运行本安装程序）
chs.NoExcel=未检测到 Microsoft Excel（2016 / 2019 / 2021 / Microsoft 365）。%n%n仍然继续安装吗？插件会在装好 Excel 之后生效。
chs.WebView2Downloading=正在下载 Microsoft Edge WebView2 运行时……
chs.WebView2Installing=正在安装 Microsoft Edge WebView2 运行时……
chs.WebView2Failed=WebView2 运行时安装失败（%1）。%n%n插件界面需要它才能显示。可稍后手动安装：%nhttps://go.microsoft.com/fwlink/p/?LinkId=2124703
chs.BackendRunning=正在关闭旧版本的后端服务……
chs.FinishedHint=安装完成。%n%n首次使用：打开 Excel → 插件面板 → 设置，填写模型地址和 API Key。
chs.AskDeleteData=是否同时删除 Tabula 的配置和数据？%n%n包括：API Key 等配置（.env）、历史记录、学习到的经验、生成的技能。%n%n· 选“是”：彻底删除，下次安装是全新状态%n· 选“否”：保留，重新安装后可以接着用

[Code]
const
  { 微软官方 WebView2 Evergreen Bootstrapper（约 2MB，运行时再在线拉取完整运行时） }
  WebView2Url   = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
  WebView2Guid  = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  NetDownload   = 'https://dotnet.microsoft.com/download/dotnet-framework/net48';
  ExcelOptKey   = 'Software\Microsoft\Office\16.0\Excel\Options';
  BackendExe    = '{#BackendExe}';

var
  DownloadPage: TDownloadWizardPage;
  NeedWebView2: Boolean;
  IsFreshEnv: Boolean;       { 全新安装（安装前不存在 .env），用于同步初始 APP_LANG }
  DeleteUserData: Boolean;   { 卸载时用户选了"彻底删除" }

{ ---------------- 环境检测 ---------------- }

function IsExcelRunning(): Boolean;
begin
  { XLMAIN = Excel 主窗口类名，所有版本通用 }
  Result := FindWindowByClassName('XLMAIN') <> 0;
end;

function IsNet48Installed(): Boolean;
var rel: Cardinal;
begin
  { 528040 = .NET Framework 4.8 的最小 Release 值 }
  Result := RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full', 'Release', rel)
            and (rel >= 528040);
end;

function WebView2Version(Root: Integer; Key: String): String;
begin
  if not RegQueryStringValue(Root, Key, 'pv', Result) then Result := '';
end;

function IsWebView2Installed(): Boolean;
var v: String;
begin
  { 机器级（64 位系统落在 WOW6432Node）或用户级，任一处 pv 非空且不是 0.0.0.0 即已安装 }
  v := WebView2Version(HKLM32, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2Guid);
  if (v = '') or (v = '0.0.0.0') then
    v := WebView2Version(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Guid);
  Result := (v <> '') and (v <> '0.0.0.0');
end;

function IsExcelInstalled(): Boolean;
begin
  Result := RegKeyExists(HKLM64, 'SOFTWARE\Microsoft\Office\16.0\Excel\InstallRoot')
         or RegKeyExists(HKLM32, 'SOFTWARE\Microsoft\Office\16.0\Excel\InstallRoot')
         or RegKeyExists(HKLM64, 'SOFTWARE\Microsoft\Office\ClickToRun\Configuration')
         or RegKeyExists(HKCU, 'Software\Microsoft\Office\16.0\Excel');
end;

{ Excel 位数：xll 必须和 Excel 同位数，装错了 Excel 启动时报"文件格式无效" }
function Is64BitExcel(): Boolean;
var p: String;
begin
  { 1) 即点即用（Microsoft 365 / 2019+ 绝大多数） }
  if RegQueryStringValue(HKLM64, 'SOFTWARE\Microsoft\Office\ClickToRun\Configuration', 'Platform', p) then
  begin
    Result := CompareText(p, 'x64') = 0;
    Exit;
  end;
  { 2) MSI 版：64 位 Office 写在 64 位视图，32 位写在 WOW6432Node }
  if RegQueryStringValue(HKLM64, 'SOFTWARE\Microsoft\Office\16.0\Outlook', 'Bitness', p) then
  begin
    Result := CompareText(p, 'x64') = 0;
    Exit;
  end;
  Result := RegKeyExists(HKLM64, 'SOFTWARE\Microsoft\Office\16.0\Excel\InstallRoot');
end;

{ ---------------- 进程 ---------------- }

procedure KillBackend();
var rc: Integer;
begin
  { /T 连 Streamlit 子进程一起结束；没在跑时 taskkill 返回 128，忽略 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM ' + BackendExe, '', SW_HIDE,
       ewWaitUntilTerminated, rc);
end;

{ 循环提示直到 Excel 关闭或用户放弃 }
function WaitExcelClosed(Msg: String): Boolean;
begin
  Result := True;
  while IsExcelRunning() do
  begin
    if MsgBox(Msg, mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

{ ---------------- Excel 加载项注册（HKCU，免管理员）---------------- }

function OpenValueName(i: Integer): String;
begin
  if i = 0 then Result := 'OPEN' else Result := 'OPEN' + IntToStr(i);
end;

function IsOurEntry(v: String): Boolean;
begin
  Result := Pos(Lowercase(ExpandConstant('{app}\addin\')), Lowercase(v)) > 0;
end;

procedure UnregisterXll();
var i: Integer; v: String;
begin
  for i := 0 to 99 do
    if RegQueryStringValue(HKCU, ExcelOptKey, OpenValueName(i), v) and IsOurEntry(v) then
      RegDeleteValue(HKCU, ExcelOptKey, OpenValueName(i));
end;

{ Excel 读 OPEN、OPEN1、OPEN2…，遇到第一个缺号就停 —— 所以必须写进第一个空位，不能跳号 }
procedure RegisterXll();
var i: Integer; v, xll: String;
begin
  UnregisterXll();   { 先清旧条目：位数可能变了，也防止重复安装写出两条 }
  if Is64BitExcel() then xll := ExpandConstant('{app}\addin\ExcelAddin64.xll')
  else xll := ExpandConstant('{app}\addin\ExcelAddin.xll');
  for i := 0 to 99 do
    if not RegQueryStringValue(HKCU, ExcelOptKey, OpenValueName(i), v) then
    begin
      RegWriteStringValue(HKCU, ExcelOptKey, OpenValueName(i), '/R "' + xll + '"');
      Log('已注册加载项 ' + OpenValueName(i) + ' = ' + xll);
      Exit;
    end;
end;

{ 卸载删掉中间某个 OPENn 后，后面的会因为断号不再被 Excel 加载 —— 重新编号补齐 }
procedure CompactOpenValues();
var i, n: Integer; v: String; vals: TArrayOfString;
begin
  n := 0;
  SetArrayLength(vals, 100);
  for i := 0 to 99 do
    if RegQueryStringValue(HKCU, ExcelOptKey, OpenValueName(i), v) then
    begin
      vals[n] := v;
      n := n + 1;
      RegDeleteValue(HKCU, ExcelOptKey, OpenValueName(i));
    end;
  for i := 0 to n - 1 do
    RegWriteStringValue(HKCU, ExcelOptKey, OpenValueName(i), vals[i]);
end;

{ ---------------- 安装流程 ---------------- }

function InitializeSetup(): Boolean;
var rc: Integer;
begin
  Result := False;
  if not IsNet48Installed() then
  begin
    if MsgBox(CustomMessage('NetMissing'), mbError, MB_YESNO) = IDYES then
      ShellExec('open', NetDownload, '', '', SW_SHOWNORMAL, ewNoWait, rc);
    Exit;
  end;
  if not IsExcelInstalled() then
    if MsgBox(CustomMessage('NoExcel'), mbConfirmation, MB_YESNO) = IDNO then Exit;
  if not WaitExcelClosed(CustomMessage('ExcelRunning')) then Exit;
  NeedWebView2 := not IsWebView2Installed();
  Result := True;
end;

procedure InitializeWizard();
begin
  DownloadPage := CreateDownloadPage(SetupMessage(msgWizardPreparing),
                                     CustomMessage('WebView2Downloading'), nil);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpReady) and NeedWebView2 then
  begin
    DownloadPage.Clear;
    DownloadPage.Add(WebView2Url, 'MicrosoftEdgeWebview2Setup.exe', '');
    DownloadPage.Show;
    try
      try
        DownloadPage.Download;
      except
        { 下载失败不阻断安装：后端照样能用，插件界面等 WebView2 装上后就好了 }
        MsgBox(FmtMessage(CustomMessage('WebView2Failed'), [GetExceptionMessage]), mbError, MB_OK);
        NeedWebView2 := False;
      end;
    finally
      DownloadPage.Hide;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  { 欢迎页之后用户可能又打开了 Excel }
  if not WaitExcelClosed(CustomMessage('ExcelRunning')) then
  begin
    Result := SetupMessage(msgSetupAborted);
    Exit;
  end;
  { 升级安装：旧后端占着 exe 和 _internal 里的 dll，不停掉就覆盖失败 }
  WizardForm.StatusLabel.Caption := CustomMessage('BackendRunning');
  KillBackend();
end;

procedure InstallWebView2();
var rc: Integer;
begin
  WizardForm.StatusLabel.Caption := CustomMessage('WebView2Installing');
  { 非管理员运行时 bootstrapper 自动装成用户级 }
  if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '',
              SW_HIDE, ewWaitUntilTerminated, rc) or (rc <> 0) then
    MsgBox(FmtMessage(CustomMessage('WebView2Failed'), ['exit code ' + IntToStr(rc)]), mbError, MB_OK);
end;

{ 全新安装时把 .env 里的 APP_LANG 同步成安装向导所选语言（en / zh）。
  按原始字节原地改写两个 ASCII 字符，不经 ANSI 编码转换，不破坏 UTF-8 注释。 }
procedure SyncFreshEnvLang();
var
  EnvPath: String;
  Raw: AnsiString;
  i, Len: Integer;
begin
  EnvPath := ExpandConstant('{app}\backend\.env');
  if not LoadStringFromFile(EnvPath, Raw) then Exit;
  Len := Length(Raw);
  for i := 1 to Len - 10 do
  begin
    if ((i = 1) or (Raw[i - 1] = #10) or (Raw[i - 1] = #13)) and
       (Raw[i] = 'A') and (Raw[i + 1] = 'P') and (Raw[i + 2] = 'P') and
       (Raw[i + 3] = '_') and (Raw[i + 4] = 'L') and (Raw[i + 5] = 'A') and
       (Raw[i + 6] = 'N') and (Raw[i + 7] = 'G') and (Raw[i + 8] = '=') then
    begin
      if ((Raw[i + 9] = 'z') and (Raw[i + 10] = 'h')) or
         ((Raw[i + 9] = 'e') and (Raw[i + 10] = 'n')) then
      begin
        if ActiveLanguage() = 'chs' then
        begin
          Raw[i + 9] := 'z';
          Raw[i + 10] := 'h';
        end
        else
        begin
          Raw[i + 9] := 'e';
          Raw[i + 10] := 'n';
        end;
        SaveStringToFile(EnvPath, Raw, False);
        Exit;
      end;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    IsFreshEnv := not FileExists(ExpandConstant('{app}\backend\.env'))
  else if CurStep = ssPostInstall then
  begin
    if IsFreshEnv then SyncFreshEnvLang();
    if NeedWebView2 then InstallWebView2();
    RegisterXll();
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption := CustomMessage('FinishedHint');
end;

{ ---------------- 卸载流程 ---------------- }

function InitializeUninstall(): Boolean;
begin
  Result := WaitExcelClosed(CustomMessage('ExcelRunningUninst'));
  if not Result then Exit;
  { 静默卸载（/SILENT）不问，按保留处理：脚本化卸载不该悄悄删掉用户的密钥 }
  DeleteUserData := (not UninstallSilent) and
    (MsgBox(CustomMessage('AskDeleteData'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
end;

// ★ 只删我们自己的子目录，不删整个安装目录：用户可能把安装目录选成了 D:\appwork 这种
//   共用目录（没带 \Tabula），整目录删会误伤别的东西。
//   （注释里别写花括号：Pascal 的 { } 注释遇到第一个右花括号就结束）
procedure DeleteAllUserData();
begin
  DelTree(ExpandConstant('{app}\backend'), True, True, True);
  DelTree(ExpandConstant('{app}\addin'), True, True, True);
  RemoveDir(ExpandConstant('{app}'));   { 空了才会删掉 }
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    KillBackend();
    UnregisterXll();
    CompactOpenValues();
  end;
  { usPostUninstall：安装过的文件已被卸载程序删完，剩下的就是运行期写出来的用户数据 }
  if (CurUninstallStep = usPostUninstall) and DeleteUserData then
    DeleteAllUserData();
end;
