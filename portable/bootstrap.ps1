# Edge Live Translator - lightweight portable bootstrap (Windows).
# First run: download portable CPython (with Tk/pip), pip deps, Whisper model.
# Every source is probed first; the fastest reachable trusted source is used.
# Python runtime is SHA-256 verified. System/env proxy (VPN) is honored.

[CmdletBinding()]
param(
    [switch]$Run,
    [switch]$Server,
    [switch]$DryRun,
    [switch]$SkipModel,
    [Switch]$CpuOnly,
    [string]$Model = ""
)

if ($env:LSA_FORCE_CPU -eq '1') { $CpuOnly = $true }
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

$script:Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ($env:LSA_RUNTIME_DIR) { $script:Runtime = $env:LSA_RUNTIME_DIR }
elseif (Test-Path -LiteralPath (Join-Path (Join-Path $script:Root 'runtime') 'python\python.exe')) { $script:Runtime = Join-Path $script:Root 'runtime' }
else { $script:Runtime = Join-Path (Join-Path $env:LOCALAPPDATA 'EdgeLiveTranslator') 'runtime' }
$script:Python = Join-Path (Join-Path $script:Runtime 'python') 'python.exe'
$script:Models = Join-Path $script:Root 'models'
$script:Ua = 'EdgeLiveTranslator-Portable/1.0'
$script:WebProxy = $null
$script:HasNvidia = $false
$script:GpuName = ''
$script:GpuMemMB = 0
$script:UseCuda = $false
$script:RequirementFile = 'requirements.txt'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$script:PY_VERSION = '3.13.18'
$script:PY_TAG = '20261215'
$script:PY_ASSET = 'cpython-3.13.18%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
$script:PY_SHA256 = '8EEB270D51CC9CD544CB6C314719F170B251859B61016EC7915494D016EF5932'
$script:GH_RELEASE = "https://github.com/astral-sh/python-build-standalone/releases/download/$($script:PY_TAG)/$($script:PY_ASSET)"
$script:PY_SOURCES = @(
    [pscustomobject]@{ Name='GitHub 官方发布'; Url=$script:GH_RELEASE; ProbeUrl=$script:GH_RELEASE },
    [pscustomobject]@{ Name='ghproxy.net 镜像'; Url=('https://ghproxy.net/' + $script:GH_RELEASE); ProbeUrl=('https://ghproxy.net/' + $script:GH_RELEASE) },
    [pscustomobject]@{ Name='gh-proxy.com 镜像'; Url=('https://gh-proxy.com/' + $script:GH_RELEASE); ProbeUrl=('https://gh-proxy.com/' + $script:GH_RELEASE) }
)
$script:PIP_SOURCES = @(
    [pscustomobject]@{ Name='PyPI 官方'; Url='https://pypi.org/simple'; ProbeUrl='https://pypi.org/simple/faster-whisper/' },
    [pscustomobject]@{ Name='清华 TUNA'; Url='https://pypi.tuna.tsinghua.edu.cn/simple'; ProbeUrl='https://pypi.tuna.tsinghua.edu.cn/simple/faster-whisper/' },
    [pscustomobject]@{ Name='阿里云'; Url='https://mirrors.aliyun.com/pypi/simple/'; ProbeUrl='https://mirrors.aliyun.com/pypi/simple/faster-whisper/' },
    [pscustomobject]@{ Name='腾讯云'; Url='https://mirrors.cloud.tencent.com/pypi/simple/'; ProbeUrl='https://mirrors.cloud.tencent.com/pypi/simple/faster-whisper/' }
)
$script:HF_SOURCES = @(
    [pscustomobject]@{ Name='Hugging Face 官方'; Url='https://huggingface.co'; ProbeUrl='https://huggingface.co/api/models?limit=1' },
    [pscustomobject]@{ Name='hf-mirror.com 镜像'; Url='https://hf-mirror.com'; ProbeUrl='https://hf-mirror.com/api/models?limit=1' }
)

function Write-Step([string]$Message) {
    Write-Host ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message)
}

function Get-HardwareInfo {
    $smiPath = $null
    $cmd = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if ($cmd) { $smiPath = $cmd.Source }
    if (-not $smiPath) {
        foreach ($p in @('C:\Windows\System32\nvidia-smi.exe', 'C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe')) {
            if (Test-Path -LiteralPath $p) { $smiPath = $p; break }
        }
    }
    if ($smiPath) {
        try {
            $out = @(& $smiPath --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null)
            if ($LASTEXITCODE -eq 0 -and $out.Count -gt 0) {
                $name = ''; $mb = 0
                foreach ($line in $out) {
                    $parts = ([string]$line) -split ','
                    if ($parts.Count -ge 2) {
                        $m = 0
                        try { $m = [int]$parts[1].Trim() } catch { $m = 0 }
                        if ($m -gt $mb) { $mb = $m; $name = $parts[0].Trim() }
                    }
                }
                if ($name) { return [pscustomobject]@{ HasNvidia=$true; Name=$name; VramMB=$mb; Source='nvidia-smi' } }
            }
        } catch {}
    }
    try {
        $v = @(Get-CimInstance Win32_VideoController -ErrorAction Stop | Where-Object { $_.Name -match 'NVIDIA' })
        if ($v.Count -gt 0) { return [pscustomobject]@{ HasNvidia=$true; Name=[string]$v[0].Name; VramMB=0; Source='WMI' } }
    } catch {}
    return [pscustomobject]@{ HasNvidia=$false; Name=''; VramMB=0; Source='none' }
}

function Choose-DefaultModel {
    if (-not $script:UseCuda) { return 'small' }
    if ($script:GpuMemMB -ge 6000) { return 'large-v3-turbo' }
    if ($script:GpuMemMB -ge 4000) { return 'medium' }
    return 'small'
}

function Format-ProxyDisplay([string]$Url) {
    try {
        $u = [uri]$Url
        $port = ''
        if ($u.Port -gt 0) { $port = ':' + $u.Port }
        return ($u.Scheme + '://' + $u.Host + $port)
    } catch { return '(system proxy)' }
}

function Get-ProxyInfo {
    foreach ($n in @('HTTPS_PROXY','https_proxy','HTTP_PROXY','http_proxy','ALL_PROXY','all_proxy')) {
        $v = [Environment]::GetEnvironmentVariable($n)
        if ($v) { return [pscustomobject]@{ Url=$v.TrimEnd('/'); Source=("环境变量 " + $n) } }
    }
    try {
        $ie = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
        if ($ie.ProxyEnable -eq 1 -and $ie.ProxyServer) {
            $server = [string]$ie.ProxyServer
            if ($server -match '=') {
                $map = @{}
                foreach ($part in ($server -split ';')) {
                    if ($part -match '^([A-Za-z]+)=(.+)$') { $map[$Matches[1].ToLower()] = $Matches[2] }
                }
                if ($map.ContainsKey('https')) { $server = $map['https'] }
                elseif ($map.ContainsKey('http')) { $server = $map['http'] }
            }
            if ($server -notmatch '^[A-Za-z][A-Za-z0-9+.-]*://') { $server = 'http://' + $server }
            return [pscustomobject]@{ Url=$server.TrimEnd('/'); Source='Windows 系统代理' }
        }
    } catch {}
    try {
        $wp = [System.Net.WebRequest]::GetSystemWebProxy()
        $probe = [uri]'https://github.com'
        $p = $wp.GetProxy($probe)
        if ($p -and $p.AbsoluteUri -and ($p.AbsoluteUri -ne $probe.AbsoluteUri)) {
            return [pscustomobject]@{ Url=($p.AbsoluteUri.TrimEnd('/')); Source='Windows 自动代理' }
        }
    } catch {}
    return $null
}

function Set-ProxyEnv($Info) {
    if (-not $Info) { Write-Step '未检测到系统/环境代理，将直连下载（VPN TUN 模式通常如此）。'; return }
    $u = $Info.Url
    if (-not $env:HTTPS_PROXY) { $env:HTTPS_PROXY = $u }
    if (-not $env:HTTP_PROXY) { $env:HTTP_PROXY = $u }
    $np = 'localhost,127.0.0.1,::1'
    if ($env:NO_PROXY) { $np = $env:NO_PROXY + ',' + $np }
    $env:NO_PROXY = $np
    foreach ($n in @('https_proxy','http_proxy','no_proxy')) {
        $v = [Environment]::GetEnvironmentVariable($n)
        if (-not $v) { [Environment]::SetEnvironmentVariable($n, [Environment]::GetEnvironmentVariable($n.ToUpper()), 'Process') }
    }
    try { $script:WebProxy = New-Object System.Net.WebProxy($u) } catch { $script:WebProxy = $null }
    Write-Step ('检测到代理（' + $Info.Source + '）：' + (Format-ProxyDisplay $u) + ' —— 下载与 API 请求将走它。')
}

function Test-DownloadSource([string]$Url) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $req = [System.Net.HttpWebRequest]::Create($Url)
        $req.Method = 'GET'
        $req.AddRange(0, 1023)
        $req.Timeout = 8000
        $req.ReadWriteTimeout = 8000
        $req.UserAgent = $script:Ua
        $req.AllowAutoRedirect = $true
        if ($script:WebProxy) { $req.Proxy = $script:WebProxy }
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $stream = $resp.GetResponseStream()
        try { $buf = New-Object byte[] 1024; [void]$stream.Read($buf, 0, 1024) } catch {}
        $stream.Close(); $resp.Close()
        return [pscustomobject]@{ Ok=$true; Ms=[int]$sw.ElapsedMilliseconds; Code=$code }
    } catch {
        return [pscustomobject]@{ Ok=$false; Ms=[int]$sw.ElapsedMilliseconds; Code=0; Error=$_.Exception.Message }
    }
}

function Select-BestSource([string]$Label, [object[]]$Sources) {
    $good = @()
    foreach ($s in $Sources) {
        $r = Test-DownloadSource $s.ProbeUrl
        if ($r.Ok) {
            Write-Step ('  探测 ' + $s.Name + '：' + $r.Ms + ' ms')
            $good += [pscustomobject]@{ Name=$s.Name; Url=$s.Url; ProbeUrl=$s.ProbeUrl; Ms=$r.Ms }
        } else {
            Write-Step ('  探测 ' + $s.Name + '：不可用（' + $r.Error + '）')
        }
    }
    if ($good.Count -eq 0) { throw ("所有 " + $Label + " 下载源都不可达。请检查网络/系统代理后重试。") }
    $best = $good | Sort-Object Ms | Select-Object -First 1
    Write-Step ($Label + ' 选用：' + $best.Name + '（' + $best.Ms + ' ms）')
    return $best
}

function Download-File([string]$Url, [string]$Destination) {
    $tmp = $Destination + '.part'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
    $req = [System.Net.HttpWebRequest]::Create($Url)
    $req.Method = 'GET'
    $req.Timeout = 30000
    $req.ReadWriteTimeout = 120000
    $req.UserAgent = $script:Ua
    $req.AllowAutoRedirect = $true
    if ($script:WebProxy) { $req.Proxy = $script:WebProxy }
    $resp = $req.GetResponse()
    $total = $resp.ContentLength
    $in = $resp.GetResponseStream()
    $out = [System.IO.File]::Create($tmp)
    try {
        $buf = New-Object byte[] 1048576
        $got = 0; $next = 10485760
        while (($n = $in.Read($buf, 0, $buf.Length)) -gt 0) {
            $out.Write($buf, 0, $n); $got += $n
            if ($got -ge $next) {
                if ($total -gt 0) { Write-Host ("    {0:N1} / {1:N1} MB" -f ($got / 1MB), ($total / 1MB)) }
                else { Write-Host ("    {0:N1} MB" -f ($got / 1MB)) }
                $next += 10485760
            }
        }
    } finally { $out.Close(); $in.Close(); $resp.Close() }
    Move-Item -LiteralPath $tmp -Destination $Destination -Force
}

function Ensure-Config {
    $cfg = Join-Path $script:Root 'config.json'
    if (-not (Test-Path -LiteralPath $cfg)) {
        $obj = Get-Content -LiteralPath (Join-Path $script:Root 'config.example.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $obj.whisper_model = (Choose-DefaultModel)
        $txt = $obj | ConvertTo-Json -Depth 12
        [System.IO.File]::WriteAllText($cfg, $txt, (New-Object System.Text.UTF8Encoding($false)))
        Write-Step ('已创建 config.json；按硬件自动选定首次模型：' + $obj.whisper_model + '。')
        if (-not $script:UseCuda) {
            Write-Step '未启用 NVIDIA GPU：CPU int8 模式，默认选 small 保速度；可在 config.json 改 whisper_model。'
        } elseif ($script:GpuMemMB -gt 0) {
            Write-Step ('NVIDIA GPU 显存约 ' + $script:GpuMemMB + ' MB → 默认模型 ' + $obj.whisper_model + '。')
        }
    } elseif (-not $Model) {
        try {
            $obj = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
            if (-not ([string]$obj.whisper_model).Trim()) {
                $chosen = Choose-DefaultModel
                Add-Member -InputObject $obj -NotePropertyName whisper_model -NotePropertyValue $chosen -Force
                $txt = $obj | ConvertTo-Json -Depth 12
                [System.IO.File]::WriteAllText($cfg, $txt, (New-Object System.Text.UTF8Encoding($false)))
                Write-Step ('config.json 未指定 whisper_model，已按硬件补为 ' + $chosen + '。')
            }
        } catch { Write-Step ('补全 whisper_model 失败：' + $_.Exception.Message) }
    }
    if ($Model) {
        try {
            $obj = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
            if ([string]$obj.whisper_model -ne $Model) {
                Add-Member -InputObject $obj -NotePropertyName whisper_model -NotePropertyValue $Model -Force
                $txt = $obj | ConvertTo-Json -Depth 12
                [System.IO.File]::WriteAllText($cfg, $txt, (New-Object System.Text.UTF8Encoding($false)))
                Write-Step ('按 -Model 把 config.json 的 whisper_model 设为 ' + $Model + '。')
            }
        } catch { Write-Step ('无法把 -Model 写入 config.json：' + $_.Exception.Message) }
    } elseif (-not $script:UseCuda) {
        try {
            $cur = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
            if ([string]$cur.whisper_model -match 'medium|large') {
                Write-Step ('警告：config.json 的 whisper_model=' + $cur.whisper_model + '，但当前无 NVIDIA GPU（或 -CpuOnly）；CPU 上会很慢。建议改为 small（或删除 config.json 重新自动选择，或加 -Model small）。')
            }
        } catch {}
    }
    $sec = Join-Path $script:Root 'secrets.json'
    if (-not (Test-Path -LiteralPath $sec)) {
        Copy-Item -LiteralPath (Join-Path $script:Root 'secrets.example.json') -Destination $sec
        Write-Step '已创建 secrets.json：稍后在字幕窗口的设置里填 DeepSeek API Key（或设置 DEEPSEEK_API_KEY）。'
    }
}

function Get-ConfiguredModel {
    if ($Model) { return $Model }
    try {
        $cfgPath = Join-Path $script:Root 'config.json'
        if (Test-Path -LiteralPath $cfgPath) {
            $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($cfg.whisper_model) { return [string]$cfg.whisper_model }
        }
    } catch {}
    return (Choose-DefaultModel)
}

function Ensure-PythonRuntime {
    if (Test-Path -LiteralPath $script:Python) { Write-Step ('Python 运行时已存在：' + $script:Python); return }
    Write-Step ('首次运行：需要便携 Python ' + $script:PY_VERSION + '（约 22 MB，含 Tk 与 pip）。')
    $best = Select-BestSource 'Python 运行时' $script:PY_SOURCES
    $ordered = @($best) + @($script:PY_SOURCES | Where-Object { $_.Name -ne $best.Name })
    New-Item -ItemType Directory -Path $script:Runtime -Force | Out-Null
    $archive = Join-Path $script:Runtime 'python-runtime.tar.gz'
    $ok = $false
    foreach ($cand in $ordered) {
        try {
            Write-Step ('下载 Python 运行时：' + $cand.Name)
            Download-File $cand.Url $archive
            $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToUpperInvariant()
            if ($hash -ne $script:PY_SHA256) { throw ('SHA256 校验失败（得到 ' + $hash + '）') }
            Write-Step 'Python 运行时 SHA256 校验通过。'
            if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) { throw '找不到 tar.exe；需要 Windows 10 1803+ 的 tar。' }
            $existingPython = Join-Path $script:Runtime 'python'
            if (Test-Path -LiteralPath $existingPython) { Remove-Item -LiteralPath $existingPython -Recurse -Force }
            & tar.exe -xzf $archive -C $script:Runtime
            if ($LASTEXITCODE -ne 0) { throw ('解压失败，tar 退出码 ' + $LASTEXITCODE) }
            if (-not (Test-Path -LiteralPath $script:Python)) { throw '解压后未找到 runtime\python\python.exe' }
            & $script:Python -c 'import sys, tkinter; print(sys.version.split()[0], tkinter.TkVersion)'
            if ($LASTEXITCODE -ne 0) { throw '运行时缺少 Tkinter 或无法启动。' }
            Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
            $ok = $true
            break
        } catch {
            Write-Step ('该 Python 源失败：' + $_.Exception.Message + '；尝试下一个源。')
        }
    }
    if (-not $ok) { throw '所有 Python 运行时源都下载失败。' }
    Write-Step 'Python 运行时准备完成。'
}

function Ensure-Dependencies {
    $reqName = $script:RequirementFile
    $req = Join-Path $script:Root $reqName
    if (-not (Test-Path -LiteralPath $req)) { throw ('缺少 ' + $reqName) }
    $reqHash = (Get-FileHash -LiteralPath $req -Algorithm SHA256).Hash.ToUpperInvariant()
    $marker = Join-Path $script:Runtime '.requirements.sha256'
    $installed = ''
    if (Test-Path -LiteralPath $marker) { $installed = (Get-Content -LiteralPath $marker -Raw).Trim().ToUpperInvariant() }
    $reqStamp = $reqName + '|' + $reqHash
    if ($installed -eq $reqStamp) { Write-Step ('Python 依赖已安装（' + $reqName + ' 未变化）。'); return }
    $importCheck = 'import sys; sys.coinit_flags=0; import tkinter, faster_whisper, ctranslate2, av, soundcard, websockets, openai, numpy, comtypes, pycaw, psutil, opencc, PIL'
    $oldEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'SilentlyContinue'
        & $script:Python -c $importCheck 2>$null | Out-Null
        $impRc = $LASTEXITCODE
    } catch { $impRc = 1 } finally { $ErrorActionPreference = $oldEap }
    if ($impRc -eq 0) {
        Set-Content -LiteralPath $marker -Value $reqStamp -Encoding ASCII -NoNewline
        Write-Step ('已检测到所需 Python 依赖已安装（' + $reqName + '），跳过 pip 联网安装。')
        return
    }
    $best = Select-BestSource 'PyPI 镜像' $script:PIP_SOURCES
    $ordered = @($best) + @($script:PIP_SOURCES | Where-Object { $_.Name -ne $best.Name })
    $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
    if ($script:UseCuda) { Write-Step ('安装 GPU 依赖 ' + $reqName + '（约 2.3 GB；首次可能需要几分钟）...') } else { Write-Step ('安装 CPU-only 依赖 ' + $reqName + '（不含 CUDA 库，体积小很多）...') }
    $ok = $false
    foreach ($cand in $ordered) {
        Write-Step ('pip 使用镜像：' + $cand.Name)
        & $script:Python -m pip install --disable-pip-version-check --no-input --prefer-binary --retries 2 --timeout 60 --no-cache-dir -r $req --index-url $cand.Url
        if ($LASTEXITCODE -eq 0) { $ok = $true; break }
        Write-Step ('该 pip 镜像安装失败（exit ' + $LASTEXITCODE + '）；换下一个。')
    }
    if (-not $ok) { throw 'Python 依赖安装失败（所有 PyPI 镜像都失败）。' }
    Set-Content -LiteralPath $marker -Value $reqStamp -Encoding ASCII -NoNewline
    Write-Step 'Python 依赖安装完成。'
}

function Ensure-Model {
    $modelName = Get-ConfiguredModel
    $dl = Join-Path $PSScriptRoot 'download_model.py'
    $cache = $script:Models
    New-Item -ItemType Directory -Path $cache -Force | Out-Null
    Write-Step ('检查模型：' + $modelName)
    & $script:Python $dl --model $modelName --cache-dir $cache --check-only
    if ($LASTEXITCODE -eq 0) { Write-Step '模型已在本机，跳过下载。'; return }
    $best = Select-BestSource 'Hugging Face' $script:HF_SOURCES
    $ordered = @($best) + @($script:HF_SOURCES | Where-Object { $_.Name -ne $best.Name })
    $ok = $false
    foreach ($cand in $ordered) {
        $env:HF_ENDPOINT = $cand.Url
        $env:HF_HUB_DISABLE_XET = '1'
        $env:HF_HUB_DOWNLOAD_TIMEOUT = '300'
        Write-Step ('下载模型 ' + $modelName + '（大小取决于型号，large-v3-turbo 约 1.7 GB；来源：' + $cand.Name + '）...')
        & $script:Python $dl --model $modelName --cache-dir $cache
        if ($LASTEXITCODE -eq 0) { $ok = $true; break }
        Write-Step ('该模型源失败（exit ' + $LASTEXITCODE + '）；换下一个。')
    }
    if (-not $ok) { throw '模型下载失败（所有 Hugging Face 源都失败）。' }
    Write-Step '模型准备完成。'
}

try {
    Write-Step 'Edge Live Translator 轻量便携启动器'
    Write-Step ('应用目录：' + $script:Root)
    $proxyInfo = Get-ProxyInfo
    Set-ProxyEnv $proxyInfo
    $hw = Get-HardwareInfo
    $script:HasNvidia = $hw.HasNvidia; $script:GpuName = $hw.Name; $script:GpuMemMB = $hw.VramMB
    $script:UseCuda = $script:HasNvidia -and (-not $CpuOnly)
    $script:RequirementFile = if ($script:UseCuda) { 'requirements.txt' } else { 'requirements-cpu.txt' }
    if ($CpuOnly) { Write-Step '已按 -CpuOnly 强制 CPU 模式。' }
    if ($script:HasNvidia) {
        $modeText = if ($script:UseCuda) { 'GPU 模式' } else { 'CPU 模式（已强制）' }
        Write-Step ('检测到 NVIDIA GPU：' + $script:GpuName + '，显存 ' + $script:GpuMemMB + ' MB → ' + $modeText + '；硬件默认模型：' + (Choose-DefaultModel))
    } else {
        Write-Step '未检测到 NVIDIA GPU → CPU 模式；将安装 CPU-only 依赖并使用 small 模型（若已有 config 则尊重其中设置）。'
    }
    Write-Step ('依赖清单：' + $script:RequirementFile)
    if ($DryRun) {
        Write-Step 'DryRun：仅探测下载源，不下载、不安装、不启动。'
        [void](Select-BestSource 'Python 运行时' $script:PY_SOURCES)
        [void](Select-BestSource 'PyPI 镜像' $script:PIP_SOURCES)
        [void](Select-BestSource 'Hugging Face' $script:HF_SOURCES)
        $m = Get-ConfiguredModel
        $def = Choose-DefaultModel
        Write-Step ('DryRun 完成。当前 config 模型：' + $m + '；按硬件默认模型：' + $def)
        if ((-not $script:UseCuda) -and ($m -match 'medium|large') -and (-not $Model)) { Write-Step ('注意：CPU 模式下 config 模型 ' + $m + ' 会很慢；可改 small，或删除 config.json 重跑（会按硬件自动选），或加 -Model small。') }
        exit 0
    }
    Ensure-Config
    Ensure-PythonRuntime
    Ensure-Dependencies
    if (-not $SkipModel) { Ensure-Model } else { Write-Step '已按 -SkipModel 跳过模型检查/下载。' }
    if ($Run) {
        $entry = if ($Server) { Join-Path $script:Root 'server\server.py' } else { Join-Path $script:Root 'desktop\main.py' }
        Write-Step ('启动：' + $entry)
        Push-Location $script:Root
        try { & $script:Python $entry; $code = $LASTEXITCODE }
        finally { Pop-Location }
        exit $code
    }
    Write-Step '便携环境准备完成（未启动；加 -Run 启动）。'
    exit 0
} catch {
    Write-Host ''
    Write-Host ('[失败] ' + $_.Exception.Message) -ForegroundColor Red
    Write-Host '可以加 -DryRun 只探测网络/代理；或检查系统代理/VPN 后重试。'
    exit 1
}
