# IPCC TOOL

> Windows 图形界面与命令行工具：从苹果官方固件按需提取原版运营商配置（Carrier Bundle），打包为 .ipcc，多选刷入 USB 连接的、支持刷入 IPCC 的 Apple 设备，并可一键还原原版 IPCC、重启设备。
>
> Windows GUI and CLI tool that extracts carrier bundles from official Apple firmware on demand, packs them as .ipcc, flashes several carriers to USB-connected Apple devices that support IPCC installation, and restores the original IPCC with one click.

> [!WARNING]
> 仅限个人学习、研究和个人使用。使用前请阅读 [免责声明](DISCLAIMER.md)。
> For personal study, research and personal use only. Please read the [Disclaimer](DISCLAIMER.md) first.

## 功能 / Features

- **按需在线提取**：无需下载数 GB 完整 IPSW，仅读取固件内运营商片段（约 30–100 MB），支持 iOS 12 至 iOS 27（含 iOS 18+ AEA 加密镜像自动解密）。
- **固件列表与 IPCC 版本预览**：
  - 默认包含正式版（ipsw.me）与 Beta/RC（appledb.dev）。
  - 版本下拉采用独立全宽分列弹窗（版本 / Build / 签名 / IPCC 版本），支持横纵滚动，仅浮在主窗口之上、切换应用自动收起。
  - **默认读取中国四大运营商**（`CMCC_cn` 移动 / `Unicom_cn` 联通 / `ChinaTelecom_USIM_cn` 电信 / `CBN_cn` 广电）的 IPCC 版本号，数据来自 `carrierexplode.com` 公共 API 并以紧凑 JSON 缓存在 `cache/fw_ipcc.json`；明确勾选 1–4 个特定运营商时按勾选项显示，批量全选（超过 4 项）时保持默认四大运营商。
  - 状态区采用精简摘要 + 悬停 Tooltip 显示完整详情。
- **空白启动 & 多选刷入**：启动时运营商列表保持空白，待提取固件或手动「打开已提取目录…」后载入；支持搜索、双击勾选、表头排序、一键勾选中国四大运营商 / 按设备 SIM 自动勾选，逐个打包安装以覆盖全部卡槽。
- **设备管理**：USB 自动检测已信任设备，展示机型、系统版本、当前卡槽 IPCC 版本号；支持一键还原当前系统版本原版 IPCC 与一键重启设备。

## 运行环境 / Requirements

- Windows 10 / 11（64 位）
- Python 3.10–3.13（带 tkinter）；`Install First.bat` 缺失时自动安装 Python 3.12 / installed automatically if missing
- 刷入设备需要 Apple Mobile Device 驱动（iTunes 或 Microsoft Store 的“Apple 设备”）/ flashing needs Apple's Mobile Device driver
- 固件解析器 `bin\ipccx.exe`：已包含在 GitHub Releases 的完整项目压缩包里；用仓库源码安装时，`Install First.bat` 会从最新 Release 的完整压缩包里取出，或用 Go + gcc 由 `helper/` 源码编译 / included in the complete project zip on GitHub Releases; a source checkout takes it from that zip or builds it from `helper/` with Go + gcc

## 安装 / Installation

1. 从 GitHub Releases 下载完整项目压缩包（推荐，已含 `bin\ipccx.exe`）并解压到一个固定文件夹，或克隆本仓库。/ Download the complete project zip from GitHub Releases (recommended, includes `bin\ipccx.exe`) and extract it into a fixed folder, or clone the repository.
2. 双击 `Install First.bat`（全自动，可重复运行）：准备 `.venv`、安装 `pymobiledevice3==11.63.0`、下载或编译 `bin\ipccx.exe`、检查 Apple 驱动并创建桌面快捷方式。/ Double-click `Install First.bat` (fully automatic, idempotent).
3. 从源码编译解析器（可选）/ Build the helper yourself (optional)：
   ```powershell
   cd helper
   $env:CGO_ENABLED = "1"; go build -trimpath -ldflags "-s -w" -o ..\bin\ipccx.exe .
   ```

### 静默安装 / 命令行 (Silent install / CLI)

`Install First.bat` 会以 `-Yes` 调用安装脚本。无人值守安装也可以直接运行 / `Install First.bat` calls the installer with `-Yes`. For an unattended install you can also run it directly:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Yes
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Yes -SkipApple
```

- `-Yes`：所有询问自动回答“是” / answer yes to every prompt.
- `-SkipApple`：跳过 Apple 驱动检查和安装（只提取、不刷机时使用）/ skip the Apple driver check and install (extracting only, no flashing).
- `-PipIndex <地址>`：自定义 pip 源 / custom pip index.

验证 / Verify：`.\bin\ipccx.exe -version`

## 使用 / Usage

- 图形界面 / GUI：双击 `IPCC TOOL.bat`（或桌面快捷方式）。
- 命令行 / CLI：`cli.bat --help`，例如 `cli.bat extract --device iPhone15,2`、`cli.bat devices`、`cli.bat restore`

### 图形界面操作流程 / GUI workflow

#### 1. 选择固件来源
- **在线获取（推荐）**：点「加载机型列表」→ 选机型 → 点开「版本」全宽分列下拉框选版本 → 点「**一键提取运营商**」。
  - 仅按需读取固件内系统镜像片段（约 30–100 MB），无需下载完整 IPSW，支持 iOS 12–27（含 iOS 18+ AEA 加密镜像自动解密）。
  - 「**显示 Beta/RC**」默认勾选，包含测试版 / RC 固件（来源 `appledb.dev`，正式版来源 `ipsw.me`）；不需要时可取消勾选。
  - 已连接 USB 设备时，可直接点「**按已连接设备自动选择**」匹配当前机型。
- **本地 IPSW 文件**：切换模式后点「浏览本地 IPSW…」选择本地 `.ipsw` 再提取。
- **已有提取结果**：直接点「打开已提取目录…」载入之前提取过的 `bundles` 目录。
- **代理（可选）**：网络受限时可填入如 `http://127.0.0.1:7890`。

##### 固件 IPCC 版本说明
- 选定机型后，程序自动从 `carrierexplode.com` 获取各固件对应的 IPCC 版本号，并以紧凑格式缓存在 `cache/fw_ipcc.json`（仅持久化成功项；断网或失败项下次自动重试）。
- **默认读取中国四大运营商**：中国移动（`CMCC_cn`）、中国联通（`Unicom_cn`）、中国电信（`ChinaTelecom_USIM_cn`）、中国广电（`CBN_cn`）。
  - 若你在步骤 2 明确勾选了 1–4 个特定运营商，下拉列表会改用这几个运营商；若未勾选或批量勾选超过 4 项（如全选刷入），仍保持显示中国四大运营商。
  - 底部进度条旁仅显示精简摘要，鼠标悬停即可在 Tooltip 中查看完整耗时、无数据数量与提示。
- 点「**重新读取 IPCC 版本**」会先联网刷新（几秒完成，保留已有缓存）；若仍有旧系统或部分 Beta 网上无记录，会询问是否从固件逐个读取（约 17 MB / 个，默认选「否」）。

#### 2. 选择运营商配置
- 每次启动软件时列表保持空白，不会自动载入旧固件；提取固件或打开已提取目录后显示运营商列表，标题栏胶囊同步标出当前已载入的固件版本。
- 支持按英文 Bundle 名、中文运营商名或 MCC/MNC（如 `46001`）实时搜索；点击 `✕` 一键清空。
- 勾选方式：点击行首 `☐`、**双击任意行**、选中多行按空格，或使用「中国四大运营商」「按设备 SIM 自动勾选」「勾选全部可见」「取消全部」；点击 `Bundle` / `运营商` / `版本` 表头可排序。
- 带 `⚠` 标记的 `OtherKnown` / `Default` / `Unknown` 为系统兜底包，不是运营商配置，批量勾选会自动跳过。

#### 3. USB 设备与操作
- USB 连接设备并解锁（首次需在设备上点「信任」），已信任设备会自动同步，顶部状态胶囊和设备信息栏均会展示当前系统版本与各卡槽 IPCC 版本号。
- **刷入所选到设备（所有卡槽）**：为每个勾选的运营商单独打包并校验 `.ipcc`，依次安装到设备；单个失败不中断其余。
- **导出为 .ipcc**：仅打包输出到 `output\<机型_版本>\ipcc\`，不刷入设备。
- **还原设备原 IPCC**：查找与设备当前 Build 完全一致的官方固件，在临时目录提取系统原版 bundle 并安装（用完自动删除临时目录，不删设备任何数据）。若重启后版本号未回退，请在设备上执行 **设置 > 通用 > 传输或还原 > 还原 > 还原网络设置**（不删资料）。
- **重启设备**：发送重启指令，设备约离线 1 分钟后自动重连并刷新信息。

### 重要说明与限制 / Notes & limits

1. **原版签名校验**：仅从官方固件原样提取，不做任何修改；iOS 14+ 会拒绝或回滚被篡改的 IPCC。
2. **版本升级规则**：iOS 通常仅在刷入**高于当前版本**的运营商配置时生效；刷入前工具会对比版本并提示。
3. **同机型匹配**：bundle 内包含按机型区分的基带配置，建议使用与设备同机型的固件。
4. **多卡槽原理**：iOS 按每张 SIM / eSIM 的 MCC/MNC 分别加载对应 bundle，独立打包逐个刷入即可互不覆盖地覆盖全部卡槽。
5. **“安装完成”不等于“已生效”**：刷入或还原后请重启设备（必要时重启两次），以 **设置 > 通用 > 关于本机 > 运营商** 显示的版本号为准。

### 命令行用法 / CLI examples

```bat
cli.bat firmwares iPhone15,2                                   :: 列出机型固件（加 --beta 含测试版）
cli.bat extract --device iPhone15,2                            :: 在线提取最新固件全部运营商
cli.bat extract --device iPhone15,2 --beta --build 24C5058a    :: 提取指定 Beta
cli.bat extract iPhone15,2_27.2.1_Restore.ipsw                  :: 提取本地 IPSW
cli.bat list output\iPhone15_2_27.2.1_24B156\bundles --search 中国
cli.bat pack output\iPhone15_2_27.2.1_24B156\bundles CMCC_cn Unicom_cn ChinaTelecom_USIM_cn CBN_cn
cli.bat devices                                                :: 查看已连接设备与卡槽 IPCC 版本
cli.bat install output\iPhone15_2_27.2.1_24B156\bundles CMCC_cn Unicom_cn
cli.bat install --auto-sim output\iPhone15_2_27.2.1_24B156\bundles
cli.bat restore                                                :: 还原系统原版 IPCC（-y 跳过确认）
cli.bat restart                                                :: 重启设备（-y 跳过确认）
```

### 常见问题 / FAQ

| 现象 | 处理方法 |
|---|---|
| 提示缺少 usbmuxd / Apple Mobile Device | 安装 iTunes 或 Microsoft Store「Apple 设备」，确认服务 `Apple Mobile Device Service` 运行中 |
| 提示未配对 / 未信任 | 解锁设备并在弹窗点击「信任」，必要时重插数据线 |
| 刷入成功但运营商版本没变化 | 重启 1–2 次；确认所选固件版本高于设备当前运营商版本且机型匹配 |
| 在线获取缓慢或超时 | 在界面右上角「代理」填入本机代理地址，或改用本地 IPSW |
| 搜不到某运营商 | 改搜 MCC/MNC（如 `46011`），电信为 `ChinaTelecom_USIM_cn`，广电为 `CBN_cn` |

## 目录结构 / Project structure

```text
.
├── Install First.bat        一键安装环境 / one-click installer
├── IPCC TOOL.bat            启动图形界面 / GUI launcher
├── cli.bat                  命令行入口 / CLI entry
├── ipcc_gui.py  ipcc_cli.py
├── ipcc_tool/core.py        核心逻辑 / core
├── helper/                  Go 固件解析器源码 / Go firmware parser (ipccx)
│   └── third_party/         go-apfs、aea（第三方 / third-party）
├── scripts/install.ps1      安装脚本 / installer
├── bin/ipccx.exe            固件解析器（在 Release 完整压缩包里）/ firmware parser (in the Release zip)
├── cache/  output/          运行时生成 / created at run time
├── requirements.txt
├── README.md  LICENSE  DISCLAIMER.md  THIRD_PARTY.md
```

## 免责声明 / Disclaimer

本项目仅供个人学习、研究和个人使用，不得用于商业用途或任何违法用途。

- 本项目按“原样”提供，不提供任何明示或默示的担保，包括但不限于适销性、特定用途适用性和不侵权的担保。
- 使用者自行承担使用本项目产生的一切后果和风险（包括数据丢失、设备异常、账号或服务受限等），作者和贡献者不承担任何责任。
- 使用者应遵守所在地的法律法规，以及本项目涉及的第三方软件、网站、设备和服务的使用条款。
- 本项目与文中提到的任何公司、产品或服务均无关联，也未获得其认可；相关商标归各自所有者所有。
- 下载、复制、运行或修改本项目，即表示你已阅读并同意本声明。

This project is for personal study, research and personal use only. It must not be used commercially or for any unlawful purpose.

- The project is provided "AS IS", without warranty of any kind, express or implied, including but not limited to merchantability, fitness for a particular purpose and non-infringement.
- You use it entirely at your own risk (including data loss, device problems, or restrictions on accounts or services). The authors and contributors accept no liability.
- You must comply with the laws where you live and with the terms of every third-party software, website, device and service this project touches.
- This project is not affiliated with or endorsed by any company, product or service it mentions; all trademarks belong to their owners.
- By downloading, copying, running or modifying this project you confirm that you have read and accept this disclaimer.

完整内容见 / Full text: [DISCLAIMER.md](DISCLAIMER.md)

## 第三方开源声明与致谢 / Third-party notices & acknowledgements

本项目使用并修改了 blacktop 的 go-apfs（Apache-2.0）和 ipsw 的 aea 包（MIT），通过 pip 使用 doronz88 的 pymobiledevice3（GPL-3.0），固件与版本数据来自 ipsw.me、AppleDB 和 carrierexplode.com。感谢以上作者和维护者。/ Uses and modifies blacktop's go-apfs (Apache-2.0) and the aea package from ipsw (MIT); uses doronz88's pymobiledevice3 (GPL-3.0) via pip; data from ipsw.me, AppleDB and carrierexplode.com. Many thanks.

详细清单、来源和许可证见 / Details, sources and licenses: [THIRD_PARTY.md](THIRD_PARTY.md)

## 许可证 / License

本项目自有代码以 [MIT License](LICENSE) 发布；第三方组件遵循各自的许可证。
The project's own code is released under the [MIT License](LICENSE); third-party components keep their own licenses.
