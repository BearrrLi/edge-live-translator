# Edge Live Translator

Windows 上把正在播放的音频实时转成字幕并翻译：本地 **faster-whisper** 做语音识别，**DeepSeek API**（或本地 Ollama 模型）做翻译，以桌面悬浮窗或 Edge 网页内字幕的形式显示。

支持 **Edge 标签页音频、系统/耳机回环、麦克风、单个应用音频**，可多选 20 种常见语言（中 / 英 / 日 / 韩 / 粤 / 法 / 德 / 西 / 俄 / 意 / 葡 / 阿 / 泰 / 越 / 尼 / 土 / 荷 / 波 / 乌 / 印）逐句识别；有「整句更新」和「实时前缀草稿」两种字幕更新方式。

> 本仓库包含一项针对 Windows 的 GPU 调度修复：保留 Edge 的硬件加速与视频硬解码，只把 ASR 进程的 GPU 调度优先级设为 `IDLE`（最低档；驱动拒绝时回退 `BELOW_NORMAL`）。在真实 Edge 上把「字幕更新时掉帧」从整句 10–12 帧 / 实时 79 帧（>50ms）降到 **0**，详见 [docs/GPU_SCHEDULING_PRIORITY.md](docs/GPU_SCHEDULING_PRIORITY.md)。

## 功能

- 本地 Whisper ASR（`faster-whisper` / CTranslate2，GPU float16；可回退 CPU int8）
- DeepSeek 流式翻译，或本地 Ollama（HY-MT1.5-1.8B）翻译；**同语言直出 / 同语校对**可选（默认直出；同语校对只修错字/漏字/标点/断句，不翻译）
- **桌面悬浮字幕**：可移动 / 缩放 / 点击穿透，整句或实时草稿（0.8s 前缀）；**左上角白线单击收成小球**（白边 + 同款半透明底；无音量只余白边环；**仅人声活动时**显示球心白点，按 dB 曲线 + 60fps 弹簧平滑变化，背景音乐不撑大，收球时才做音量动画计算；**按住小球可拖动位置**），**再点球任意位置展开**
- **自然短句拆条 + 同块空格合并（桌面版）**：一个 VAD 语音段按 Whisper 自然句段拆成多条短字幕；同一 VAD 段的多条子句在字幕上用**空格连成一段**（如「我看到之后就会说 それは我じゃないか」），不同段仍换行，不再一次冒出多行；每条翻译完成后原地替换对应子句（8 秒兜底切点仍可能切在句中；浏览器内字幕 server 模式暂未同步）
- **Edge 扩展内字幕**：直接叠加在网页上（Manifest V3）
- 音频来源可选 Edge 标签页（browser tabCapture）、扬声器/耳机 loopback、麦克风、单个应用
- 设置面板：识别语言多选（20 种单字网格）、目标语言（简/繁/英/日/韩）、字幕更新方式、同语言直出/同语校对、字号/透明度/框体样式、翻译场景等；普通 ↔ 详细页切换为 **0.24s / 60fps** 窗口尺寸与位置平滑过渡
- 扩展：AudioWorklet 采集并回放原声；后端未启动时不启动 tabCapture，只亮 `!` 角标
- **Windows GPU 调度优先级**：ASR 进程 `IDLE`（最低；失败回退 `BELOW_NORMAL`），不抢占视频硬解/合成（默认启用）
- **20 种常见识别语言**：中 / 英 / 日 / 韩 / 粤 / 法 / 德 / 西 / 俄 / 意 / 葡 / 阿 / 泰 / 越 / 尼 / 土 / 荷 / 波 / 乌 / 印（单字按钮，11 列 × 2 行网格；鼠标悬停看全名）

# 轻量便携版（推荐）

**不需要先装 Python 或模型。** 下载本仓库 ZIP → 解压到一个可写目录（桌面、D盘、`downloads` 等，别放 `Program Files`）→ 双击 **`Start.bat`**。

首次运行会自动完成：

1. 检测本机系统代理/VPN，并探测各下载源；
2. **自动识别 NVIDIA GPU 与显存**：有 N 卡则装 GPU 依赖；无 N 卡则走 CPU-only 依赖 + `small` 模型（约 0.85 GB 总下载，不需要 nvidia-* 2GB 包）；
3. 下载便携 Python 3.13.18（约 22 MB，含 Tk 与 pip）并做 SHA-256 校验；
4. 从自动选出的 PyPI 镜像安装依赖（GPU 约 2.3 GB / CPU-only 约 0.4 GB）；
5. 下载首次模型：NVIDIA 显存 ≥6 GB → `large-v3-turbo`（约 1.7 GB）；4–6 GB → `medium`；<4 GB/未知 → `small`；无 N 卡 → `small`（约 0.45 GB）；
6. 启动桌面悬浮字幕窗。

首次总下载：**有 NVIDIA GPU 约 4 GB**（Python 22 MB + GPU 依赖 ~2.3 GB + large 模型 1.7 GB）；**无 NVIDIA/CPU-only 约 0.85 GB**（CPU 依赖 ~0.40 GB + small 0.45 GB）。视网络需要几分钟；之后启动只需几秒。**模型与配置在应用目录**，**Python 运行时在 `%LOCALAPPDATA%\EdgeLiveTranslator\runtime`**（可设 `LSA_RUNTIME_DIR` 改位置）。

- 想自己指定模型：改 `config.json` 的 `whisper_model`，或 `-Model small`（写入 config）；以后再改回 `large-v3-turbo` 并运行 `Start.bat` 会自动补下。
- 强制 CPU 模式（即使有 N 卡）：`powershell -File portable\bootstrap.ps1 -CpuOnly` 或 `Start.bat` 前设置 `$env:LSA_FORCE_CPU=1`（目前用参数；详见 docs/PORTABLE.md）。
- 已有 `config.json` 时尊重其中 `whisper_model`，不会因换机器自动改；无 N 卡却留大模型会打印警告。
- 想在 Edge 页面内显示字幕（扩展模式）：运行 **`Start-Server.bat`**，然后按下面「浏览器扩展版」加载扩展。
- 下载源、代理/VPN、断点重试、故障排查见 [docs/PORTABLE.md](docs/PORTABLE.md)。
- 需要自己的 Python 环境 / 开发调试：见下面的「开发/手动运行」。
- **全量离线包**：若包内已带 `runtime/` 和 `models/`，`Start.bat` 会优先用包内 runtime、跳过依赖下载与模型下载，断网也能启动（仅 DeepSeek 翻译需要网络）。把 `runtime/` 放到应用目录即可；runtime 查找顺序：`LSA_RUNTIME_DIR` → `应用目录\runtime` → `%LOCALAPPDATA%\EdgeLiveTranslator\runtime`。

### 首次运行时的代理/VPN

- 下载与 API 都会优先使用已有的 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量；没有的话自动读取 Windows「系统代理」（`ProxyEnable/ProxyServer`，Clash/V2Ray 等的系统代理模式），并设置给 Python 子进程。
- **TUN 模式**不需要代理变量，直连即可；自动选源同样能用。
- `desktop/main.py` 和 `server/server.py` 启动时也会把 Windows 系统代理转成环境变量（`core/net.py`），因此 DeepSeek 请求也能走 VPN 系统代理；启动日志会显示 `检测到系统代理：http://…`。
- PAC 自动配置脚本不是本 bootstrap 的重点；如果 VPN 用 PAC 且自动选源失败，在 VPN 客户端开「系统代理/全局代理」，或手动设置 `HTTPS_PROXY`。

## 开发/手动运行（已有 Python 环境）

环境：Windows 11（实测 26100 / Edge 159）、Python 3.10+（测试 3.13）、Microsoft Edge；可选 NVIDIA GPU + CUDA（RTX 4060 Laptop / float16），无 GPU 可回退 CPU。

```powershell
git clone https://github.com/BearrrLi/edge-live-translator.git
cd edge-live-translator

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

Copy-Item config.example.json config.json
Copy-Item secrets.example.json secrets.json
# 在 secrets.json 填 deepseek_api_key，或设置环境变量 $env:DEEPSEEK_API_KEY = "sk-..."
desktop\start_desktop.bat
```

首次下载模型若直连 Hugging Face 慢，可设 `HF_ENDPOINT=https://hf-mirror.com`、`HF_HUB_DISABLE_XET=1`、`HF_HUB_DOWNLOAD_TIMEOUT=300`。

### 桌面版用法

1. 启动后屏幕底部出现悬浮字幕窗。
2. 单击顶部横线打开设置；「音频来源」可选 **Edge 标签页（浏览器扩展）**、系统/耳机 loopback、麦克风、单个应用。选 Edge 标签页时，不需要启动 `server.py`（会占用同一 8765 端口）；装好扩展后点工具栏 **Edge Live Translator** 图标开始/停止。
3. 拖顶部横线移动、拖四角缩放；平时点击穿透；**单击左上角白线收成小球**（收起后仍继续识别/翻译；无音量时只余白边环，有音量才显示球心白点；**按住小球可拖动位置**，松开后展开位置随球心并保存），**未移动时再点球任意位置展开**；单击右上角线退出。字幕按 VAD 段逐段更新，同段多句用空格隔开。
4. 普通设置页的齿轮进入详细设置页（有字幕更新方式、同语言处理、束宽/VAD、目标语言、场景提示词等），两次换页都有 60fps 窗口尺寸/位置过渡。设置保存在 `desktop/settings.json` / `config.json`，API Key 写入 `secrets.json`（均被 `.gitignore` 忽略）。

### 浏览器扩展版

1. 运行 `Start-Server.bat`（开发环境：`start_server.bat`），看到 `Listening on ws://127.0.0.1:8765`。
2. Edge 打开 `edge://extensions` → 打开「开发人员模式」→「加载解压缩的扩展」→ 选择本仓库 `extension/` 目录。
3. 打开有声音的网页并播放，点工具栏 **Edge Live Translator** 图标（点一下开始，再点一下停止；换页后再点一次）。
4. 字幕叠加在页面底部；网页全屏会遮住扩展字幕，需要全屏请用桌面版。

### 全屏说明（tabCapture 限制与修复）

Edge/Chrome 在使用 `chrome.tabCapture` 抓标签页音频时，有一个浏览器默认限制：网页自身的 `requestFullscreen`（B 站「全屏」按钮）只会进入**网页内全屏**，浏览器标签栏/地址栏不会隐藏；F11 不受此限制。

本扩展 **v1.1.0** 在桌面版捕获（`audio=ext:tab`）时已自动处理：
- 检测到 B 站等页面进入 fullscreen 后，用 `chrome.windows.update(windowId,{state:'fullscreen'})` 把窗口升级为**真全屏**；
- 退出全屏（Esc / 页面退出按钮）时恢复原来的窗口状态（最大化/普通）；捕获、ASR、字幕不中断；
- 升级后请在 `edge://extensions` 点「重新加载」；旧视频页无需刷新，捕获开始时扩展会自动补注入新脚本。
- 兜底：按 **F11** 仍可窗口真全屏（不受 tabCapture 影响）；或把桌面版音频源切到「耳机/系统默认扬声器 loopback」，B 站原生全屏按钮也正常。
- 浏览器内字幕（`Start-Server.bat` + 扩展）模式下，全屏时页内字幕层仍可能被遮挡；要看全屏字幕请用桌面版（悬浮窗置顶）。


## GPU 调度优先级（为什么字幕不再拖卡视频）

当 Edge 开着**硬件加速 + 视频硬解码**、同时 CUDA ASR 在 GPU 上解码时，视频会出现周期性的帧间隔尖峰和 dropped frames（实测 23s 整句 10–12 次 >50ms、实时模式 79 次 / dropped +31）。

`desktop/main.py` 在 `main()` 开头调用 Windows 的 `D3DKMTSetProcessSchedulingPriorityClass`，把 **当前 ASR 进程的 GPU 调度优先级** 从 `NORMAL` 设为 **`IDLE`**（最低档；若驱动拒绝则回退 `BELOW_NORMAL`；只影响 GPU 调度，不是 CPU 优先级；不需要管理员）。下面的历史表是 2026-12-28 早先在 1080P 电影上 `BELOW_NORMAL` 的实测：

| 场景（23s） | >50ms | dropped |
| --- | ---: | ---: |
| 整句 · 默认 GPU NORMAL | 10–12 | +6 ~ +8 |
| 整句 · GPU BELOW_NORMAL | **0** | **0** |
| 实时 · 默认 GPU NORMAL | 79 | +31 |
| 实时 · GPU BELOW_NORMAL | **0** | **0** |

**2026-12-28 后续（4K AV1@30fps 视频）**：1080p/H.264 仍偶发卡顿后，默认再降到 `IDLE(0)`。同视频同 `sentence` 的受控 A/B：`BELOW_NORMAL` p95 42.8ms / max 181ms / >70ms 4 次；`IDLE` p95 37.5ms / max 48.5ms / >70ms 0 次；`NORMAL` 更差（p95 96.9ms / max 205ms / >70ms 25 次，且 B 站 Dropped Frames 从 0 增长）。IDLE 期间 ASR p50≈634ms / p95≈960ms，仍正常。

启动日志会出现 `GPU 调度优先级：2 → 0（ASR 最低 IDLE，让出视频/合成）`（IDLE 被拒则显示回退 BELOW_NORMAL）。完整测量、对照实验、相关项目和限制见 [docs/GPU_SCHEDULING_PRIORITY.md](docs/GPU_SCHEDULING_PRIORITY.md)。

## 配置

`config.json`（可参考 `config.example.json`）常用项：

- `whisper_model`: `small` / `medium` / `large-v3` / `large-v3-turbo`
- `whisper_device`: `auto` / `cuda` / `cpu`；`whisper_compute_type` 留空自动（GPU 用 float16，CPU 用 int8）
- `whisper_beam_size`: 束搜索宽度（1 最快、5 更准；实时模式会放大成本）
- `whisper_language`: 单语言缺省值；多语言在桌面设置面板中多选（写入 `languages`）
- `vad_threshold` / `vad_min_silence_ms` / `vad_max_speech_s`: VAD 灵敏度和分段时长
- `translator`: `deepseek`（默认）或 `qwen`（本地 Ollama）
- `target_language`: 如 `简体中文` / `繁體中文` / `English` / `日本語` / `한국어`

`secrets.json` 只存 `deepseek_api_key`；也支持 `DEEPSEEK_API_KEY` 环境变量（优先级更高）。`config.json`、`secrets.json`、`desktop/settings.json`、`models/` 都不入库。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

单元测试不加载真实模型。带真实模型/音频回放的回归需显式设置 `RUN_AUDIO_REPLAY=1` 并提供本地样例（本仓库不含受版权保护的测试音频/视频）。

## 已知限制

- 仅 Windows 桌面；GPU 调度优先级修复也是 Windows 专属（D3DKMT）。Linux/macOS 可在对应 GPU 调度器里找等价机制。
- GPU 优先级实验为单机环境（RTX 4060 Laptop、Edge 159、驱动 32.0.16.1742、Windows 11 26100、B站 1080P 高码率）；其他 GPU/驱动/分辨率未做完整矩阵。
- GPU 调度优先级（现默认 `IDLE`，失败回退 `BELOW_NORMAL`）是进程级设置、随进程退出失效；并把 ASR 放在游戏/视频之后。若游戏占满 GPU，ASR 可能变慢——这是有意的取舍。
- 实时模式每 0.8s 做一次语言检测 + 前缀解码，GPU 负载明显高于整句；不需要实时草稿可切回整句。
- 未附带模型和测试媒体；首次需要联网下载模型。
- 扩展的 tabCapture 受浏览器机制限制：刷新/跳转后需要重新点击图标；页面全屏时扩展字幕不可见。
- 圆球已从首版缩小约 1/3（43 逻辑像素），圆环/白点抗锯齿；无音量隐藏圆心白点（只保留可拖动/展开的白边环）。
- 边框：白框保持 5px 细边（125% DPI），背景填充内缩 4px 使**底色边缘=白框中心线**（白框外半圈不再被窗口裁）；小球底色半径对齐白环中心线；sprite 用 BOX 面积采样减轻振铃。曾试加粗/浅键色（发粗·锯齿）与逐像素 alpha（影响置顶/点击穿透），已回退。
- 音量球由 VAD 人声活动门控：环境音乐/音效没人声时无白点；有声时 dB 曲线（−38..−22dB；0.08 RMS 即满幅 36px，0.04≈26px、0.06≈32px）+ 更柔的 60fps 弹簧（ω=25、ζ=0.95），展开成翻译框时不跑音量动画。字幕同一 VAD 段的短句用空格合并为一段。

## 隐私

音频只在本地处理，不上传；只有识别出的文字会发送给 DeepSeek 进行翻译（或发送给本机 Ollama）。API Key 只保存在 `secrets.json` 或环境变量中，`.gitignore` 已排除。

## License

[MIT](LICENSE)。第三方依赖（faster-whisper、CTranslate2、PyAV、websockets 等）遵循各自许可证；本仓库不包含模型权重或第三方媒体。
