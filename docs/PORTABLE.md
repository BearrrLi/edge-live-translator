# 轻量便携版（首次运行自动下载）

`Start.bat` 是一个 Windows 启动器/bootstrapper，不需要用户先安装 Python，也不把 4GB 的运行时和模型塞进 Git 仓库：**源码包本身很小，首次运行时自动下载所需组件**。

> 首次下载量取决于硬件：**有 NVIDIA GPU 约 4 GB**（Python 22 MB + GPU 依赖约 2.3 GB + large-v3-turbo 约 1.7 GB）；**无 NVIDIA / `-CpuOnly` 约 0.85 GB**（CPU-only 依赖约 0.40 GB + small 模型约 0.45 GB）。请确保有足够磁盘空间和网络。

## 使用

1. 下载仓库 ZIP（或 git clone）并解压到**可写目录**，例如桌面、D 盘或 `Downloads`；不要放 `Program Files`。
2. 双击 **`Start.bat`**。
   - 它会检测系统代理、探测并选择最快可达的下载源（所选源和延迟会打印在窗口里）、下载便携 Python、安装依赖、下载模型，然后启动桌面悬浮字幕窗。
   - 第一次可能要等几分钟（下载 2.3 GB 依赖 + 1.7 GB 模型）。
3. 首次启动会生成 `config.json` 与 `secrets.json`（从 example 复制）。稍后在字幕窗设置里填 DeepSeek API Key，或直接编辑 `secrets.json`。
4. 想使用 Edge 页面内字幕（扩展模式）：运行 **`Start-Server.bat`**，再照主 README 的「浏览器扩展版」在 `edge://extensions` 加载 `extension/`。

### 文件放在哪

- **应用目录**（解压出来的文件夹）：源码、`config.json`、`secrets.json`、`desktop/settings.json`、`models/`。
- **便携 Python 运行时**：`%LOCALAPPDATA%\EdgeLiveTranslator\runtime`（默认；放这里比放应用目录更抗权限限制，也不会被 git 跟踪）。可用环境变量 `LSA_RUNTIME_DIR` 改位置。
- `models/` 采用 Hugging Face 缓存布局（`models--…/snapshots/…`）；`WhisperModel(download_root='models')` 直接读取。

**runtime 查找顺序**：环境变量 `LSA_RUNTIME_DIR` → **应用目录的 `runtime\python\python.exe`（若存在，用于全量离线包）** → `%LOCALAPPDATA%\EdgeLiveTranslator\runtime`。
**离线/已有依赖**：requirements marker 不匹配时，bootstrap 先尝试 import 核心包（faster_whisper/ctranslate2/av/soundcard/websockets/openai/…）；全部成功就只更新 marker、跳过 pip 联网安装。这样把 runtime + models 一起带上的全量包可以完全离线启动（DeepSeek 翻译本身仍需网络）。
**缺模型字段**：若 `config.json` 存在但缺少 `whisper_model`，bootstrap 会按本机硬件补全（NVIDIA ≥6GB→large，4–6GB→medium，<4GB/未知→small，无 NVIDIA→small CPU）——全量包用这种方式让同一份 config 在 N 卡/无 N 卡机器上各自自动选模型。

## 硬件自动检测（NVIDIA / 显存 → 模型与依赖）

bootstrap 在下载任何 Python 包/模型前先检测硬件：

- 用 `nvidia-smi --query-gpu=name,memory.total`（找不到时回退 WMI `Win32_VideoController`）判断有没有 NVIDIA GPU 和显存；
- 结果：
  - **NVIDIA 显存 ≥ 6000 MB** → GPU 依赖 `requirements.txt`；首次默认 `large-v3-turbo`；
  - **NVIDIA 显存 4000–5999 MB** → GPU 依赖；首次默认 `medium`；
  - **NVIDIA 显存 < 4000 MB 或未知** → GPU 依赖；首次默认 `small`；
  - **无 NVIDIA GPU** → CPU-only 依赖 `requirements-cpu.txt`（不含 nvidia-cublas/cudnn 等，约 0.40 GB）+ 默认 `small` + CPU int8。
- `-CpuOnly` 可强制走 CPU 分支（即使有 N 卡）；无 NVIDIA 时自动走 CPU 分支；
- 已有 `config.json` 时**尊重其中 `whisper_model`**，不会因换机器自动改；无 N 卡却保留 `medium/large` 会打印警告，建议改 `small` 或删除 `config.json` 重跑；
- `-Model NAME` 会把 `config.json` 的 `whisper_model` 也改成 NAME（便于试小模型）；
- 若检测出错（如 WMI 识别不到 NVIDIA），可手动编辑 config：`whisper_model` 设置模型、`whisper_device` 设为 `cuda` 或 `cpu`。

本机实测（RTX 4060 Laptop，`nvidia-smi` 8188 MB）：DryRun 显示 `检测到 NVIDIA GPU：NVIDIA GeForce RTX 4060 Laptop GPU，显存 8188 MB → GPU 模式；硬件默认模型：large-v3-turbo`，依赖 `requirements.txt`。
**CPU 路径**用 `-CpuOnly` 在全新副本 + 独立 runtime 上模拟验证：自动创建 `config.json` 为 `small`、装 CPU-only 依赖（0.399 GB，无 nvidia 包）、下载 small（0.45 GB）、以 `small (device=cpu, compute_type=int8)` 启动并开始聆听。**真实的无 NVIDIA GPU 机器尚未实机验证。**

## 首次下载流程

1. **Python 3.13.18（python-build-standalone，Windows x64，stripped install_only）** — 约 21.4 MB：
   - 包含完整标准库、**Tk 8.6（悬浮窗需要）**、pip。
   - 官方来源：`astral-sh/python-build-standalone` GitHub Releases（tag `20261215`）。
   - 候选：GitHub 官方、ghproxy.net 镜像、gh-proxy.com 镜像；**下载后用固定 SHA-256 校验**（镜像仅作回退，同一文件）。
   - 候选列表在 `portable/bootstrap.ps1` 顶部，可以自行删除/增加；若官方源可直连且延迟接近，也可手动只留官方。
2. **pip 依赖** — `requirements.txt`（约 2.3 GB）：
   - 候选：PyPI 官方、清华 TUNA、阿里云、腾讯云。
   - 每个候选先请求 `.../simple/faster-whisper/` 的前 1 KiB 测延迟；选最快可达的；若 pip 安装失败则换下一个源。
3. **Whisper 模型** — 读取 `config.json` 的 `whisper_model`（默认 `large-v3-turbo`，约 1.7 GB；`small` 约 0.4 GB）：
   - 候选：Hugging Face 官方、hf-mirror.com。
   - 用 `faster_whisper.utils.download_model(..., cache_dir='models')` 下载；先 `local_files_only=True` 检查，已存在就不重复下。
   - 设置 `HF_HUB_DISABLE_XET=1`，避免部分代理/网络下 Xet 传输问题。

### 自动选源逻辑

`bootstrap.ps1` 对每个候选发送一次 **Range GET（前 1 KiB）**，超时 8 秒，按响应耗时排序，选最快的可达源；实际下载/安装失败或 Python 包 SHA-256 不符时自动换下一个候选。日志会打印：

```text
[06:46:47]   探测 GitHub 官方发布：739 ms
[06:46:48]   探测 ghproxy.net 镜像：937 ms
[06:46:48]   探测 gh-proxy.com 镜像：405 ms
[06:46:48] Python 运行时 选用：gh-proxy.com 镜像（405 ms）
```

注意：这是基于当时网络延迟的选择，不是永久评级。Python 包用固定 SHA-256 校验，不信任镜像内容；PyPI/HF 走 HTTPS，Hugging Face 文件由 `huggingface_hub` 的 etag 校验机制检查。

## VPN / 系统代理

代理探测顺序：

1. 环境变量 `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`（大小写均可）；若存在就直接尊重，不覆盖；
2. Windows 系统代理：`HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings` 的 `ProxyEnable` + `ProxyServer`（Clash/V2Ray 等「系统代理」模式就是它）；
3. 回退用 `.NET GetSystemWebProxy().GetProxy(https://github.com)`（也可覆盖自动代理配置）；
4. 没有代理 → 直连（VPN 的 TUN 模式一般走这条）。

检测到后会给子进程设置 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`（`NO_PROXY` 包含 `localhost,127.0.0.1,::1`，不代理本地 WebSocket/服务）。这个 env 会继承给 pip、模型下载和最终 app。

**运行期 app**：`desktop/main.py` 与 `server/server.py` 启动时调用 `core/net.py::apply_system_proxy()`，把 Windows 系统代理转成 env 后再创建 OpenAI/httpx 客户端，所以 DeepSeek 请求也会走 VPN 系统代理（日志 `检测到系统代理：http://127.0.0.1:7890`）。

源码启动（`desktop\start_desktop.bat`）也调用同一函数；不需要先通过 Start.bat。

限制：

- 静态系统代理与 TUN 模式支持良好；如果在 VPN 中使用**PAC 自动配置脚本**，.NET 回退可能只能解析到部分地址，bootstrap 的探测可能失败。此时在 VPN 客户端启用「系统代理/全局代理」，或手动设置 `$env:HTTPS_PROXY = "http://127.0.0.1:端口"`（必要时同时 `HTTP_PROXY`）后重试。
- 带用户名/密码的代理可把凭据写进 `HTTPS_PROXY` URL；日志/显示会隐藏凭据（只显示 scheme://host:port），脚本不会把凭据写到文件。
- 本机验证用的代理是 `127.0.0.1:7890` 的 Windows 系统代理；已验证 bootstrap 的探测、下载、pip、HF 模型下载与 app 启动均走它。

## 诊断与重置

只探测网络/代理/源、不下载：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File portable\bootstrap.ps1 -DryRun
```

其它开关：

- `-SkipModel`：只准备 Python 运行时与依赖，不检查/下载模型；
- `-Model tiny`：指定模型并写入 config（例如先试 `tiny` 小模型）；
- `-CpuOnly`：强制 CPU 模式（装 `requirements-cpu.txt`、默认 `small`，即使有 NVIDIA GPU）；也可设 `$env:LSA_FORCE_CPU = "1"` 后双击 Start.bat。
- `-Run`：准备完成后启动桌面版（`Start.bat` 用的就是它）；
- `-Server`：配合 `-Run` 启动 `server/server.py` 后端（`Start-Server.bat`）。

运行时在 `%LOCALAPPDATA%\EdgeLiveTranslator\runtime`：

- 想强制重装 Python 依赖：删掉这个 `runtime` 目录后重跑 `Start.bat`；
- 想重新下载模型：删掉 `models\models--…` 对应目录（或整个 `models`）；
- `runtime\.requirements.sha256` 记录 requirements.txt 的哈希；requirements 改动后自动重装依赖。

## 已知限制（这一版是“轻量便携启动器”，不是安装包）

- 首次需要联网；不能离线安装（除非你另外把 `runtime` 和 `models` 一起拷贝过去，或做离线包）。
- 运行期间控制台窗口会保留（直接运行 `desktop/main.py` 的 stdout 日志）；还没有托盘/无窗口启动器。
- 未做代码签名；从网络下载的 ZIP/脚本可能触发 SmartScreen/安全软件提示。
- 依赖版本未完全锁定：`requirements.txt` 用下限约束，pip 会装当前最新兼容版本；本项目测过 Python 3.13.18 + `faster-whisper` 1.2.1 + `ctranslate2` 4.9.5。
- **真实无 NVIDIA GPU 机器尚未实机测试**（用 `-CpuOnly` 在现有 NVIDIA 机上模拟验证过 CPU 依赖与 small CPU 启动）；CPU 上 large-v3-turbo 很慢（本机 7940H 约 9s/7.8s 音频），所以无 N 卡自动默认 small。
- 未自动安装 Edge 扩展；扩展模式仍需在 `edge://extensions` 手动加载（见主 README）。
- 未在干净的其他机器/多个 Windows 版本上做完整矩阵；本机（Windows 11 26100）上已验证：Python 下载+SHA、pip 依赖安装、tiny 模型下载、Start.bat 启动；large-v3-turbo 的本地加载此前已用同一 runtime 验证。
- 不包含 Ollama/HY-MT 本地翻译模型；想用本地翻译需另行安装 Ollama。

## 安全说明

- API Key 只写入应用目录 `secrets.json`（或环境变量），不会被 bootstrap 下载或上传；
- Python 运行时来自固定版本的 python-build-standalone，并做 SHA-256 校验；
- 第三方测试用假 Key（`sk-test-…`）不是真实凭据；
- `runtime/`、`models/`、`config.json`、`secrets.json`、`desktop/settings.json` 均在 `.gitignore` 中。
