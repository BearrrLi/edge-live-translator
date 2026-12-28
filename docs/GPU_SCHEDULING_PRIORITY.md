# 保留硬件视频解码的同时，让 CUDA ASR 不拖卡视频

这是一项 Windows 工程修复与可复现测量：**不关闭 Edge 的硬件加速，也不关闭视频硬解码**，只降低 ASR 进程的 Windows GPU 调度优先级：现默认 **`D3DKMT_SCHEDULINGPRIORITYCLASS_IDLE`（0，最低）**，驱动拒绝时回退 `BELOW_NORMAL`。

实现位置：`desktop/main.py` 的 `lower_gpu_scheduling_priority()`（在 `main()` 开头、创建 CUDA 上下文之前调用）。

> **2026-12-28 后续更新**：4K AV1@30fps 视频下 `BELOW_NORMAL` 仍偶发长帧（同视频同 sentence：p95 42.8ms / max 181ms / >70ms 4 次），默认已改为 `IDLE(0)`（同条件 p95 37.5ms / max 48.5ms / >70ms 0 次，ASR p50≈634ms/p95≈960ms）。启动日志变为 `GPU 调度优先级：2 → 0（ASR 最低 IDLE，让出视频/合成）`。以下 BELOW_NORMAL 测试作为历史记录保留。

## 问题

在 Windows + Edge + NVIDIA CUDA 环境下，本地 Whisper 解码新字幕时，正在播放的 1080P 高码率视频会出现周期性的帧间隔尖峰、掉帧（声音正常）。实时前缀模式（每 0.8s 一次语言检测 + 前缀解码）明显比整句更频繁。

这不是 Tk 重绘、采集线程或音频源的问题：单独密集 Tk 更新、单独采集+VAD+ASR（无 Tk）、同进程 Tk 更新+ASR 脉冲都没有复现；真实 app 同时做 GPU ASR、GPU 视频解码与合成时才出现。

环境：Windows 11 26100、Edge 159.0.4402.78、RTX 4060 Laptop GPU（32.0.16.1742）、2560×1440 显示、B站 1080P 高码率、`faster-whisper`/CTranslate2 4.8.3、`large-v3-turbo` + float16、耳机 loopback。HAGS（硬件加速 GPU 计划）已启用。

## 测量方法

在真实 Edge 的 DevTools Console（页面上下文）注入 `requestVideoFrameCallback` 采样帧间隔，并读 `video.getVideoPlaybackQuality()` 的累计 `droppedVideoFrames`：

```js
window.__fr=[]; window.__last=0;
(function tick(){
  const v=document.querySelector('video');
  v.requestVideoFrameCallback((now)=>{
    if(window.__last) window.__fr.push(Math.round(now-window.__last));
    window.__last=now; tick();
  });
})()
```

跑 23 秒后汇总 p50/p95/p99、>50ms / >100ms 次数、最大值，以及 `droppedVideoFrames` 相对测前基线的增量。每次测前重置数组，并避免页面滚动/窗口最小化/焦点切换带来的无关掉帧。

## 结果（真实 Edge，23s，同一视频段落）

| 配置 | >50ms | >100ms | max | dropped 增量 | ASR |
| --- | ---: | ---: | ---: | ---: | ---: |
| 干净基线（无 app，8s） | 0 | 0 | 49ms | 0 | — |
| 硬件加速开 · 视频硬解开 · GPU NORMAL（整句） | 10–12 | 0–1 | 91–109ms | +6 ~ +8 | 1.1–1.3s |
| 同上（实时） | 79 | 10 | 133ms | +31 | 约 1.2s |
| **GPU BELOW_NORMAL（整句，同段）** | **0** | 0 | **49ms** | **0** | 1.15–1.6s |
| **GPU BELOW_NORMAL（实时）** | **0** | 0 | **49ms** | **0** | 约 1.2s |

其他对照：

- 只关闭 Edge 视频硬解码（`edge://flags/#disable-accelerated-video-decode`），保留其它硬件加速：也掉帧为 0；但这是以 CPU 解码为代价。
- 关闭整个 Edge 硬件加速：也恢复；代价更高。
- ASR 改用 CPU int8：不掉帧，但 7.8s 音频需约 9 秒，不可用。
- `beam_size=1`：仍 `>50ms 11`、dropped +7，无改善。
- GPU 调度 `BELOW_NORMAL` 对 ASR 延迟没有可见影响；ASR 仍约 1.15–1.6s。

## 实现

Windows 的 GPU 调度优先级独立于 CPU 优先级。`gdi32` 导出 `D3DKMTSetProcessSchedulingPriorityClass`，枚举值：`IDLE=0, BELOW_NORMAL=1, NORMAL=2, ABOVE_NORMAL=3, HIGH=4, REALTIME=5`（见微软 `D3DKMT_SCHEDULINGPRIORITYCLASS` 文档）。`desktop/main.py` 在启动时调用：

```python
gdi = ctypes.WinDLL("gdi32")
setf = gdi.D3DKMTSetProcessSchedulingPriorityClass
setf.argtypes = [ctypes.c_void_p, ctypes.c_int]
setf.restype = ctypes.c_long
rc = setf(ctypes.c_void_p(-1), 0)  # IDLE（最低）
if rc != 0:
    rc = setf(ctypes.c_void_p(-1), 1)  # 驱动拒绝 IDLE 时回退 BELOW_NORMAL
```

调用后读回并打印 `GPU 调度优先级：2 → 0（ASR 最低 IDLE，让出视频/合成）`（回退时日志会注明）；不可用或失败时只记日志，继续以当前优先级运行。无需管理员权限、不修改系统持久设置、随进程结束失效。

## 为什么是这条路

- Windows 的 GPU 调度上下文优先级是 WDDM 层的能力；CUDA 流优先级在 CTranslate2 4.8.3 的 Whisper 接口中未暴露（只有 `inter_threads`/`intra_threads`/`max_queued_batches`）。
- NVIDIA 开发者论坛对「显示 GPU 上的重 CUDA kernel 导致 GUI 微卡」的建议是低优先级 CUDA stream + HAGS；HAGS 本机已开。
- **OBS Studio** 用同一个 API 反向操作：HAGS 开启时把自己的 GPU 优先级设为 HIGH，否则 REALTIME（`libobs-d3d11/d3d11-subsystem.cpp`）。本项目把它反过来用于 ASR 降优先级。

## 同类项目与相关讨论

- **james-elicx/whisper-translate-realtime**（Windows 本地实时 Whisper 翻译，为 CS2 做字幕）README 明确写“Whisper shares the GPU with your game. If you notice stutter, try `--no-partials`, then `--compute-type int8_float16`, then `--model medium`”——遇到同一问题，但缓解是减少计算；没有提 GPU 优先级。
  <https://github.com/james-elicx/whisper-translate-realtime>
- **mediar-ai/screenpipe** 的 `BATCH_TRANSCRIPTION_SPEC.md`：Whisper 在 Metal 上与 Zoom/Meet/Teams 抢 GPU，用户报告通话卡顿；方案是延迟到系统空闲时批处理，而非优先级。
  <https://github.com/mediar-ai/screenpipe/blob/a9742080bdd2970b73c7e2728e1901b8d0d6584f/docs/BATCH_TRANSCRIPTION_SPEC.md>
- **akshat-1/Live-Captions-Free**：以低显存/轻量档、GPU 忙时自动切 CPU 来保持视频和通话流畅。
  <https://github.com/akshat-1/Live-Captions-Free>
- **AsahiLinux/linux issue #417**：whisper.cpp Vulkan 后端把整个 UI 拖卡（鼠标每秒只更新1–2次），issue 仍 open，未见优先级解法（Linux，非 Windows）。
  <https://github.com/AsahiLinux/linux/issues/417>
- **ConsumerBench**（arXiv:2506.17538）用 Whisper-large-v3-turbo 做 LiveCaptions，与 ImageGen 并发时 LiveCaptions decode 被拖慢约 30×；论文研究 GPU 分区/资源分配。
- **NVIDIA 论坛**关于显示 GPU 上连续重 CUDA kernel 导致 GUI 微卡的回复：<https://forums.developer.nvidia.com/t/general-question-should-models-be-structured-to-fit-under-frame-budgets-when-running-ml-work-on-display-gpu/382941>

截至整理时，在这些同类项目的 issue/README 中未找到用 `D3DKMT...BELOW_NORMAL` 处理 ASR 的讨论。不能说这是首个或学术级新方法；它是一个把现有 WDDM 能力用于新场景的可复现实践。

## 限制与注意事项

- 只在**一台机器**上做过完整测量（RTX 4060 Laptop、Edge 159、Windows 11 26100、B站 1080P）。更多 GPU/驱动/播放器/分辨率需要分别验证。
- 该调用是**进程级**的：整个 ASR 进程的 GPU 工作都会在视频/游戏之后；GPU 被占满时 ASR 延迟可能增加。若你不需要这个取舍，可以移除 `main()` 里的调用。
- Windows 专属；在 Linux/macOS 需找相应调度器（CUDA stream priority、Vulkan queue priority、GPU 分区等）。
- 本次只测了字幕/翻译主流程；未测同时开游戏时的端到端体验、长时间稳定性、多显示器、全屏独占等。
- 硬件加速/驱动更新可能改变行为；如果遇到问题，可先检查 `edge://gpu` 的 Video Decode 状态与日志里的 GPU 优先级行。

## 参考

- [D3DKMT_SCHEDULINGPRIORITYCLASS (Windows drivers)](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/d3dkmthk/ne-d3dkmthk-_d3dkmt_schedulingpriorityclass)
- [OBS libobs-d3d11 d3d11-subsystem.cpp](https://github.com/obsproject/obs-studio/blob/master/libobs-d3d11/d3d11-subsystem.cpp)
- [NVIDIA forum: Should models be structured to fit under frame budgets on the display GPU](https://forums.developer.nvidia.com/t/general-question-should-models-be-structured-to-fit-under-frame-budgets-when-running-ml-work-on-display-gpu/382941)
