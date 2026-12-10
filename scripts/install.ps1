# IPCC 工具一键安装脚本 (Windows 10/11)
# 用法: Install First.bat      (全自动)
#       powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Yes   (全自动, 供其他机器人/脚本部署)
param(
    [switch]$Yes,             # 所有询问自动回答“是”
    [switch]$SkipApple,       # 不检查 / 不安装 Apple 驱动
    [string]$PipIndex = ""    # 自定义 pip 源
)
$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { Write-Verbose $_ }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Read-Dialog([string]$Prompt, [string]$Title, [string]$Default = '') {
    Add-Type -AssemblyName Microsoft.VisualBasic
    return [Microsoft.VisualBasic.Interaction]::InputBox($Prompt, $Title, $Default)
}
function Get-RepoSlug([string]$Root, [string]$Title) {
    $u = $null
    try { if (Get-Command git -ErrorAction SilentlyContinue) { $u = (& git -C $Root config --get remote.origin.url 2>$null) } } catch {}
    if ($u -and ($u -match 'github\.com[:/]+([^/\s]+)/([^/\s]+?)(\.git)?/?$')) { return ($matches[1] + '/' + $matches[2]) }
    $ans = Read-Dialog "请输入本项目在 GitHub 上的仓库（格式 owner/name），用于从 Releases 的完整项目压缩包里取出固件解析器。`nEnter this project's GitHub repository (owner/name) to take the firmware parser from the complete project zip in Releases." $Title
    if ($ans -and ($ans.Trim() -match '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')) { return $ans.Trim() }
    return $null
}
function Get-HelperFromReleaseZip([string]$Root, [string]$Dest, [string]$Title) {
    # Release 里只放完整项目压缩包：取最新 Release 的 zip，只从中取出 bin/ipccx.exe
    $slug = Get-RepoSlug $Root $Title
    if (-not $slug) { return $false }
    $tmp = Join-Path $Root ('release-download-' + [Guid]::NewGuid().ToString('N') + '.zip')
    try {
        $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$slug/releases/latest" -UseBasicParsing -TimeoutSec 60 -ErrorAction Stop
        $asset = @($rel.assets | Where-Object { $_.name -like '*.zip' })[0]
        if (-not $asset) { return $false }
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $tmp -UseBasicParsing -TimeoutSec 600 -ErrorAction Stop
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [System.IO.Compression.ZipFile]::OpenRead($tmp)
        try {
            $entry = $zip.Entries | Where-Object { $_.FullName -replace '\\', '/' -eq 'bin/ipccx.exe' } | Select-Object -First 1
            if (-not $entry) { return $false }
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Dest) | Out-Null
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $Dest, $true)
        } finally { $zip.Dispose() }
        return (Test-Path -LiteralPath $Dest -PathType Leaf)
    } catch { if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Force }; return $false }
    finally { if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force } }
}

$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root -ErrorAction Stop
function Info($m) { Write-Host "[*] $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "[OK] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[!] $m" -ForegroundColor Yellow }
function Ask($q) {
    if ($Yes) { return $true }
    $a = Read-Host "$q [Y/n]"
    return ($a -eq "" -or $a -match "^[yY]")
}

# ---------------------------------------------------------------- 1. Python
function Test-Py($exe) {
    try {
        $v = & $exe -c "import sys,tkinter;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) {
            $p = $v.Trim().Split(".")
            if ([int]$p[0] -eq 3 -and [int]$p[1] -ge 10 -and [int]$p[1] -le 13) { return $true }
        }
    } catch {}
    return $false
}
function Find-Python {
    $cands = @()
    foreach ($pv in @("3.12", "3.13", "3.11", "3.10")) {
        try { $cands += (& py "-$pv" -c "import sys;print(sys.executable)" 2>$null) } catch {}
    }
    foreach ($n in @("python", "python3")) {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notlike "*WindowsApps*") { $cands += $c.Source }
    }
    foreach ($v in @("312", "313", "311", "310")) {
        $cands += "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe"
        $cands += "$env:ProgramFiles\Python$v\python.exe"
    }
    foreach ($c in $cands) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf) -and (Test-Py $c)) { return $c }
    }
    return $null
}

Info "检查 Python (需要 3.10~3.13 且带 tkinter；3.14 部分依赖暂无 Windows 预编译包)..."
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
$py = if ((Test-Path -LiteralPath $venvPy -PathType Leaf) -and (Test-Py $venvPy)) { $venvPy } else { Find-Python }
if (-not $py) {
    Warn "未找到可用的 Python，开始自动安装 Python 3.12 (仅当前用户)..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try {
            winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -ne 0) { throw "winget 退出码 $LASTEXITCODE" }
        } catch { Warn "winget 安装失败，改为直接下载安装包" }
    }
    $py = Find-Python
    if (-not $py) {
        $ver = "3.12.8"
        $urls = @(
            "https://www.python.org/ftp/python/$ver/python-$ver-amd64.exe",
            "https://registry.npmmirror.com/-/binary/python/$ver/python-$ver-amd64.exe",
            "https://mirrors.huaweicloud.com/python/$ver/python-$ver-amd64.exe"
        )
        $exe = Join-Path $env:TEMP ("ipcc-python-" + [Guid]::NewGuid().ToString("N") + ".exe")
        try {
            $downloaded = $false
            foreach ($u in $urls) {
                try {
                    Info "下载 $u"
                    Invoke-WebRequest -Uri $u -OutFile $exe -UseBasicParsing -TimeoutSec 300 -ErrorAction Stop
                    $downloaded = $true
                    break
                } catch { Warn "下载失败: $u ($($_.Exception.Message))" }
            }
            if (-not $downloaded) { throw "无法下载 Python 安装包，请手动安装 Python 3.12 (勾选 Add to PATH) 后重试" }
            Info "静默安装 Python $ver ..."
            $proc = Start-Process -FilePath $exe -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_tcltk=1 Include_pip=1 Include_launcher=1" -Wait -PassThru -ErrorAction Stop
            if ($proc.ExitCode -notin @(0, 3010)) { throw "Python 安装失败，退出码 $($proc.ExitCode)" }
        } finally {
            if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe -Force }
        }
        $py = Find-Python
    }
    if (-not $py) { throw "Python 安装后仍未找到，请重新运行 Install First.bat 或手动安装 Python 3.12" }
}
Ok "Python: $py"

# ---------------------------------------------------------------- 2. venv + pip
if ($py -ne $venvPy) {
    Info "创建虚拟环境 .venv ..."
    if (Test-Path -LiteralPath "$Root\.venv") {
        $backup = ".venv.bak-" + [Guid]::NewGuid().ToString("N")
        Rename-Item -LiteralPath "$Root\.venv" -NewName $backup -ErrorAction Stop
        Warn "原虚拟环境已保留在 $backup"
    }
    & $py -m venv "$Root\.venv"
    if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败" }
}
Info "安装 Python 依赖 (pymobiledevice3) ..."
$indexes = @()
if ($PipIndex) { $indexes += $PipIndex }
$indexes += @("", "https://pypi.tuna.tsinghua.edu.cn/simple", "https://mirrors.aliyun.com/pypi/simple")
$pipOk = $false
$wheelDir = Join-Path $Root "wheels\py312-win_amd64"
$venvTag = & $venvPy -c "import sys,sysconfig;print('%d.%d-%s'%(*sys.version_info[:2],sysconfig.get_platform()))"
if ($LASTEXITCODE -ne 0) { throw "读取虚拟环境版本失败" }
if ($venvTag -eq "3.12-win-amd64" -and (Test-Path -LiteralPath $wheelDir -PathType Container)) {
    Info "使用压缩包内置的离线依赖包安装 (无需联网)..."
    & $venvPy -m pip install --disable-pip-version-check --no-index --find-links "$wheelDir" -r "$Root\requirements.txt"
    if ($LASTEXITCODE -eq 0) { $pipOk = $true } else { Warn "离线安装失败，改为联网安装" }
}
foreach ($idx in $indexes) {
    if ($pipOk) { break }
    $extra = @()
    if ($idx) { $extra = @("-i", $idx); Info "使用镜像源 $idx" }
    & $venvPy -m pip install --disable-pip-version-check -q --upgrade pip @extra 2>$null
    & $venvPy -m pip install --disable-pip-version-check -r "$Root\requirements.txt" @extra
    if ($LASTEXITCODE -eq 0) { $pipOk = $true; break }
    Warn "pip 安装失败，尝试下一个源..."
}
if (-not $pipOk) { throw "Python 依赖安装失败（检查网络 / 代理）" }
& $venvPy -c "import pymobiledevice3, tkinter; print('deps ok')"
if ($LASTEXITCODE -ne 0) { throw "依赖校验失败" }
Ok "Python 依赖已安装"

# ---------------------------------------------------------------- 3. helper
$helper = Join-Path $Root "bin\ipccx.exe"
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
    Info "未找到 bin\ipccx.exe，尝试从本项目最新 GitHub Release 的完整项目压缩包里取出..."
    if (-not (Get-HelperFromReleaseZip $Root $helper "IPCC TOOL")) {
        if ((Get-Command go -ErrorAction SilentlyContinue) -and (Get-Command gcc -ErrorAction SilentlyContinue)) {
            Info "下载失败，改为用本机 Go + gcc 从 helper\ 源码编译..."
            Push-Location (Join-Path $Root "helper")
            try { $env:CGO_ENABLED = "1"; & go build -trimpath -ldflags "-s -w" -o $helper . } finally { Pop-Location }
        }
    }
}
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw "缺少 bin\ipccx.exe：请从本项目 GitHub Releases 下载完整项目压缩包并解压使用，或安装 Go 和 gcc 后重新运行 Install First.bat" }
$hv = & $helper -version
if ($LASTEXITCODE -ne 0 -or -not $hv) { throw "固件解析器启动失败，退出码 $LASTEXITCODE" }
Ok "固件解析器: $hv"

# ---------------------------------------------------------------- 4. Apple driver (usbmuxd)
if (-not $SkipApple) {
    Info "检查 Apple Mobile Device 驱动 (刷入设备需要; 只提取可忽略)..."
    $svc = Get-Service | Where-Object { $_.Name -like "*Apple Mobile Device*" -or $_.DisplayName -like "*Apple Mobile Device*" }
    $port = $false
    $t = New-Object Net.Sockets.TcpClient
    try { $t.Connect("127.0.0.1", 27015); $port = $t.Connected }
    catch [Net.Sockets.SocketException] { Write-Verbose $_ }
    finally { $t.Dispose() }
    if ($svc -or $port) {
        Ok "Apple Mobile Device 服务已存在"
        if ($svc -and $svc.Status -ne "Running") { try { Start-Service -InputObject $svc -ErrorAction Stop; Ok "已启动服务" } catch { Warn "服务未运行，请以管理员身份启动 '$($svc.DisplayName)'" } }
    } else {
        Warn "未检测到 Apple Mobile Device 服务（来自 iTunes 或 Apple 设备 App）。没有它无法连接设备。"
        if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Ask "是否用 winget 自动安装 iTunes（提供该驱动）?")) {
            try {
                winget install -e --id Apple.iTunes --silent --accept-package-agreements --accept-source-agreements
                if ($LASTEXITCODE -ne 0) { throw "winget 退出码 $LASTEXITCODE" }
                Ok "iTunes 安装完成（如设备仍识别不到，请重启电脑）"
            } catch { Warn '自动安装失败，请手动安装 iTunes: https://www.apple.com/itunes/ 或 Microsoft Store 的 “Apple 设备”' }
        } else {
            Warn '请手动安装 iTunes (https://www.apple.com/itunes/) 或 Microsoft Store 中的 “Apple 设备 (Apple Devices)”'
        }
    }
}

# ---------------------------------------------------------------- 5. shortcut
try {
    $desk = [Environment]::GetFolderPath("Desktop")
    $lnk = Join-Path $desk "IPCC 提取刷入工具.lnk"
    $ws = New-Object -ComObject WScript.Shell
    $s = $ws.CreateShortcut($lnk)
    $s.TargetPath = Join-Path $Root "IPCC TOOL.bat"
    $s.WorkingDirectory = $Root
    $s.Save()
    Ok "已创建桌面快捷方式: $lnk"
} catch { Warn "创建桌面快捷方式失败（可直接双击 IPCC TOOL.bat）" }

Ok "全部完成！双击 IPCC TOOL.bat（或桌面快捷方式）启动图形界面；命令行用 cli.bat --help"
exit 0
