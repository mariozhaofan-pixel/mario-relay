# Mario Relay

這個倉庫提供兩個獨立入口。若要設定自己的微信數位分身，請從 **[Mario Studio](studio/README.md)** 開始。

| 入口 | 用途 | Windows 啟動方式 |
| --- | --- | --- |
| [Mario Studio](studio/README.md) | 實際微信獨立視窗、Grok 4.7、OpenLux Image 2.6、知識庫、編劇與導演 Skill、用量與限額 | 進入 `studio`，依次執行 `install.cmd`、`configure.cmd`、`start.cmd` |
| [離線演練版](#離線演練版) | 用合成事件演練路由、授權和發件佇列 | 在根目錄執行 `install.cmd` 和 `start.cmd` |

Studio 首次啟動沒有任何聊天授權。請準備自己的[視窗與帳號設定](studio/examples/profile.example.json)、[身份與知識卡](studio/knowledge/README.md)和[選用素材](studio/knowledge/assets.example.md)。範本中的尖括號只用來標示填寫位置。個人副本、憑據和聊天資料都留在本機排除目錄。

## 離線演練版

下列說明僅適用於根目錄的演練程式。Studio 的收發權限、外部服務和資料儲存方式請參閱 [Studio 操作說明](studio/README.md)。

一個預設停機的本機控制台，用合成事件驗證聯絡人白名單、話題路由、記憶範圍、待複核佇列和撤銷規則。可另行測試 Codex CLI 的七條固定合成問答，以及 Windows UI Automation 的視窗中繼資料。

**離線演練版不會收取或發送真實聊天消息。** 控制台的發件箱只在記憶體中模擬。程式未附帶帳號綁定、聊天資料庫、桌面輸入或發送通道。請只輸入合成資料。

## Windows 快速開始

使用 Python 3.12 以上、Git for Windows 和一般使用者權限。控制台和路由只用 Python 標準庫。Windows 原生檢查器的編譯測試另需 64 位 .NET Framework 4.x 及 WPF。專案不安裝系統服務、不設開機啟動，也不下載模型。

~~~powershell
git clone https://github.com/mariozhaofan-pixel/mario-relay.git
Set-Location .\mario-relay
.\install.cmd
.\start.cmd
~~~

`install.cmd` 先檢查 Python 版本，再執行離線測試。出錯時先檢查錯誤訊息。啟動程式在 127.0.0.1 選用可用埠並開啟瀏覽器。在命令列使用 `start.cmd --no-browser` 可只輸出控制台位址。直接執行亦可。

~~~powershell
python -B -X utf8 -m unittest discover
python -B -X utf8 app.py --port 0 --open
~~~

首次驗收請選擇內建一般案例，啟動演練後提交，確認模擬發件箱增加一條。切到報價案例應進入複核。停止後再提交時不得增加發件箱。停止鍵會撤銷待處理工作，關閉瀏覽器分頁不會退出服務。用啟動終端的 Ctrl+C 關閉服務。

## 從已安裝版本升級

先停止服務，再執行 `.\update.cmd`。它只接受上述 HTTPS 來源、乾淨的 main 分支和可快轉的提交，顯示變更摘要，經確認後更新並重跑測試。可先用 `git diff HEAD FETCH_HEAD` 查看差異。沒有自動重設、清除檔案或強制推送。測試失敗時保持停機，保留本機修改與診斷資訊。只下載 ZIP 時請另行取得乾淨的 Git clone。

## 設定與資料

| 入口 | 行為 |
| --- | --- |
| `--data` | 設定和審計目錄，預設為目前使用者家目錄內的 `.mario-relay`。請勿放進版本庫。 |
| `--port 0` | 使用隨機本機埠。禁止將控制台轉送到公網或共用網路。 |
| `RELAY_CODEX_EXE` | 可選，可信任的 Windows Codex CLI 執行檔絕對路徑。預設尋找家目錄內的 `.local/bin/codex.exe`。找不到時模型測試停止。 |
| `RELAY_MODEL` | 可選的模型識別碼。未填時使用當前 CLI 報告的模型。 |
| `inspect_uia` | 與控制台分離，需手動選取本機程序、視窗和單一控件。詳見 [只讀檢查文件](inspect_uia/README.md)。 |

設定檔會保存演練聯絡人和記憶條目。SQLite 記錄審計摘要，包括事件 ID、時間、決策和雜湊。請勿用私人文字作 ID。事件正文、複核佇列和模擬發件箱只在當次服務記憶體內。不要把本機資料、憑證、截圖或除錯日誌提交到倉庫。控制台使用本機請求驗證，不能防止已取得同機使用者權限的程式。

## 選用的模型檢查

使用已登入的官方 Codex CLI。先確認 `codex login status`，必要時在啟動程式前以 PowerShell 設定當前工作階段的執行檔路徑。

~~~powershell
$env:RELAY_CODEX_EXE = (Get-Command codex.exe -ErrorAction Stop).Source
.\start.cmd
~~~

只在停機狀態勾選同意並點擊「測試模型」才會向 OpenAI 提交 [七條內建合成題](codex_bridge.py)，可能消耗帳號用量。暫態 app-server 會話禁止工具、工作目錄存取和網路工具。CLI 本身需要連網使用已登入帳戶。CLI 不支援要求的隔離協議、輸出格式異常、超時或停止時，丟棄無效結果。請勿將憑證寫入本專案。模型回覆不會送入演練發件箱。面板提供合成語義規則與延遲篩查，不能推斷真人語氣或端到端收發速度。

## 可驗證的邊界

- `relay.py`、`guard.py` 和 `layout.py` 分別負責演練決策、短期授權與二次核驗、獨立視窗上下文和排版試算。模擬事件不會取得真實發送權限。
- Windows 只讀檢查器不取得標題、姓名或正文，不改動焦點。可見的控件或穩定句柄無法單獨證明帳號、方向或永久消息 ID。若提供者缺失，請保留未綁定狀態。
- 普通 Windows 虛擬桌面共用互動焦點。既往在非活動桌面嘗試 UIA 填稿曾造成工作桌面跳轉，發送前已停機。演練程式不含填稿、置前和發送實作。未完成真實收發驗收，不承諾帳號安全。

## 來源與權利

根目錄的演練程式、測試及文件由本專案撰寫。參考 [Microsoft UI Automation](https://learn.microsoft.com/windows/win32/winauto/entry-uiauto-win32)、[Windows 虛擬桌面](https://learn.microsoft.com/windows/win32/api/shobjidl_core/nn-shobjidl_core-ivirtualdesktopmanager) 和 [Codex app-server](https://developers.openai.com/codex/app-server/) 公開介面。演練版未分發第三方程式、模型、SDK 二進位檔或聊天客戶端。各外部工具適用其原有條款。公開可閱，本預覽未另外授予開源授權。

Studio 的 OCR 閱讀器基於 [jev-chat-windows](https://github.com/jev-chat/jev-chat-windows) 二次開發，保留上游 MIT 授權與聲明。詳見 [Studio 第三方來源](studio/THIRD_PARTY_NOTICES.md)。
