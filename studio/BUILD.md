# Windows 原生组件构建

`studio_shell` 是本机工作台的 WinForms/WebView2 外壳。`wgc-probe` 是 Windows Graphics Capture 动态捕获组件。它们只接收启动参数和绑定窗口元数据，不在仓库中保存账号、聊天记录、截图、凭据或个人角色素材。

## 准备环境

- Windows 10 2004 或更新版本
- 64 位 .NET Framework 4.x，且存在 `Framework64\v4.0.30319\csc.exe`
- WebView2 Runtime
- Python 控制台或其他本地服务提供的 `http://127.0.0.1:<port>/<random>/` 地址
- 被授权的微信独立聊天窗口。构建组件不会自动发现账号或窗口

## 构建

在仓库根目录运行

```powershell
.\build-windows.ps1
```

脚本固定使用 WebView2 SDK `1.0.4402.50`。它会按以下顺序寻找 SDK

1. `studio\.cache\webview2\Microsoft.Web.WebView2.1.0.4402.50.nupkg`
2. 当前用户 NuGet 缓存中的同版本目录
3. 官方 NuGet 地址下载同版本包

也可以通过 `WEBVIEW2_NUGET_DIR` 维护自己的离线缓存，然后将 `.nupkg` 放进 `studio\.cache\webview2`。在完全离线机器上使用 `-SkipDownload`，缺少固定版本时脚本会停止。

输出位于 `studio\build\studio_shell\MarioStudio.exe` 和 `studio\build\wgc-probe\StudioDynamic.exe`。构建目录已忽略，不应提交二进制或 SDK 包。

## 运行约定

工作台外壳从标准输入读取两行，第一行是本机控制台地址，第二行是拥有控制台的本地进程 ID。地址必须是 `http://127.0.0.1:` 开头，导航会限制在同一地址前缀内。

Studio 自动为 WGC 子进程设置绑定信息，无需手动填写

```text
WGC_TARGET_PID=<微信进程 PID>
WGC_TARGET_BORN_HIGH=<进程创建时间高位>
WGC_TARGET_BORN_LOW=<进程创建时间低位>
```

调用方负责传入每个已授权窗口的范围 ID、标题、HWND 和 PID，同时通过上面的环境变量传入微信进程创建时间。构建组件会再次验证窗口进程、创建时间、标题、窗口类和可见状态。配置时只需在工作台选择窗口，启动脚本不会索要 PID 或句柄。

`ReadChatFields.ps1` 主要读取微信原生 UI Automation 字段，并验证目标进程路径为微信桌面客户端。它也实现了严格的编辑器 `before/after` 替换，以及预览窗口的查看/下载原图按钮调用。脚本不会自行选择窗口、生成消息或循环发送，调用方必须显式传入命令并完成自己的授权、原文和回显核验。

构建脚本会用严格 UTF-8 解码检查该 PowerShell 文件中的非 ASCII 文本，再用 `csc /codepage:65001` 编译 C# 源码。输出目录包含托管的 `Microsoft.Web.WebView2.Core.dll`、`Microsoft.Web.WebView2.WinForms.dll` 和 x64 `WebView2Loader.dll`，运行时需要安装 WebView2 Runtime。
