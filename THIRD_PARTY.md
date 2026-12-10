# 第三方开源声明与致谢 / Third-party notices & acknowledgements

## 随仓库分发的源码 / Source code included in this repository

| 组件 / Component | 位置 / Path | 来源 / Source | 作者 / Author | 许可证 / License |
|---|---|---|---|---|
| go-apfs v1.0.32（已修改 / modified） | `helper/third_party/go-apfs/` | https://github.com/blacktop/go-apfs | blacktop | Apache License 2.0（全文 / full text: `helper/third_party/go-apfs/LICENSE`） |
| aea（取自 ipsw 的 `pkg/aea`，已修改 / modified） | `helper/third_party/aea/` | https://github.com/blacktop/ipsw | blacktop | MIT（全文 / full text: `helper/third_party/aea/LICENSE`） |

修改说明 / Changes:
- go-apfs：ipcc-tool 修改：支持 decmpfs 类型 4（zlib 资源分支）、旧版非哈希目录项（iOS ≤ 13）、无 GPT 的 DMG。/ Added decmpfs type 4 (zlib resource fork), legacy non-hashed directory entries (iOS ≤ 13) and DMGs without GPT.
- aea：去掉了 ipsw 的内部依赖。/ Internal ipsw dependencies were removed.

## 编译时下载的 Go 依赖 / Go modules fetched at build time (`helper/go.mod`)

| 模块 / Module | 作者 / Author | 许可证 / License |
|---|---|---|
| github.com/apex/log | TJ Holowaychuk | MIT |
| github.com/blacktop/go-plist | Dustin L. Howett, blacktop | BSD-style（BSD 风格）|
| github.com/blacktop/lzfse-cgo（含 Apple LZFSE / includes Apple LZFSE） | blacktop; Apple Inc. | MIT; LZFSE: BSD-3-Clause |
| github.com/hashicorp/golang-lru/v2 | HashiCorp | MPL-2.0 |
| golang.org/x/crypto, x/sync, x/net, x/sys | The Go Authors | BSD-3-Clause |
| github.com/vbauerster/mpb/v7 | Vladimir Bauer | Unlicense |
| github.com/VividCortex/ewma | VividCortex | MIT |
| github.com/acarl005/stripansi | Andrew Carlson | MIT |
| github.com/dustin/go-humanize | Dustin Sallings | MIT |
| github.com/fatih/color | Fatih Arslan | MIT |
| github.com/mattn/go-colorable, go-isatty, go-runewidth | Yasuhiro Matsumoto | MIT |
| github.com/rivo/uniseg | Oliver Kuederle | MIT |
| github.com/ulikunitz/xz | Ulrich Kunitz | BSD-3-Clause |
| github.com/xi2/xz | Michael Cross (xi2) | Public domain |
| github.com/pkg/errors | Dave Cheney | BSD-2-Clause |

这些模块不随仓库分发，由 `go build` 按 `helper/go.sum` 下载；发布在 Releases 的 `ipccx.exe` 静态包含它们，各模块的许可证全文见其源码仓库。/ These modules are not in the repository; `go build` fetches them per `helper/go.sum`. The released `ipccx.exe` statically includes them; see each module's repository for its full license text.

## 安装时下载的 Python 依赖 / Python packages installed at setup

| 组件 / Component | 来源 / Source | 许可证 / License | 用途 / Use |
|---|---|---|---|
| pymobiledevice3 11.63.0 及其依赖 / and its dependencies | https://github.com/doronz88/pymobiledevice3 | GPL-3.0 | 与设备通信（AFC + installation_proxy）/ talks to the device |
| Python 3.12 | https://www.python.org | PSF License | 运行环境 / runtime |

## Release 压缩包附带的离线安装包 / Offline packages in the Release zip

Release 完整项目压缩包的 `wheels/py312-win_amd64/` 原样附带 pymobiledevice3 11.63.0 及其依赖的官方 wheel 安装包，供 Python 3.12 离线安装；各包的作者、许可证和版权声明见每个 wheel 内的 `*.dist-info` 文件夹。/ The complete project zip on Releases ships the unmodified official wheels of pymobiledevice3 11.63.0 and its dependencies in `wheels/py312-win_amd64/` for offline installation on Python 3.12; each wheel's `*.dist-info` folder holds its authors, license and copyright notices.

## 数据来源 / Data sources

- 固件列表 / Firmware list：https://api.ipsw.me 、Beta/RC：https://api.appledb.dev
- IPCC 版本号 / IPCC versions：https://carrierexplode.com 公共 API / public API
- 固件文件 / Firmware files：Apple 官方 CDN / Apple's official CDN

## 致谢 / Thanks

感谢 blacktop（go-apfs、ipsw）、doronz88（pymobiledevice3）以及 ipsw.me、AppleDB、carrierexplode.com 的维护者。
Thanks to blacktop (go-apfs, ipsw), doronz88 (pymobiledevice3) and the maintainers of ipsw.me, AppleDB and carrierexplode.com.
