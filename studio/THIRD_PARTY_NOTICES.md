# 第三方组件

本目录不提交第三方二进制文件。`build-windows.ps1` 在构建时从 NuGet 获取固定版本 `Microsoft.Web.WebView2 1.0.4402.50`，其许可、版权和 NOTICE 文本随 NuGet 包提供。使用者应在分发构建产物时一并遵守该组件的许可条款，并保留包内的 `LICENSE.txt` 与 `NOTICE.txt`。

- WebView2 SDK 包地址 <https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4402.50>
- WebView2 SDK 许可说明 <https://github.com/MicrosoftEdge/WebView2Feedback>
- Windows Graphics Capture、UI Automation 和 .NET Framework 均由 Windows/.NET 平台提供，分别适用其系统组件许可。

仓库自身没有附带微信客户端、模型、账号数据、聊天内容、截图、原图、API 凭据或 WebView2 二进制文件。

## JEV 阅读器来源

`jev_reader/ocr.py` 和 `jev_reader/textsim.py` 取自
[`caizili999/jev-chat-windows`](https://github.com/caizili999/jev-chat-windows)，提交
`06337b0445d0edca30e2d846ce68189964dc7e58`。文件保留上游 MIT 归属，完整文本见
[`jev_reader/LICENSE`](jev_reader/LICENSE) 和 [`jev_reader/NOTICE`](jev_reader/NOTICE)。JEV 代码只作为本地 OCR/文本相似度辅助模块，未附带上游账号配置、模型文件或聊天数据。
