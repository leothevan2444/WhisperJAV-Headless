# v0.5.1 验证记录

2026-12-15，56 项 pytest 通过。验证排队任务沿用原模型并读取最新限频和重试次数，翻译重试复用原文，服务不可用、类型或地址变化、模型撤权时阻止发送，以及旧任务摘要校验。

前端构建和 Playwright 通过，含 375 px 和 1280 px 下的模型供应商按钮布局及免确认连接测试。断网 CPU 容器完成真实转写和双格式下载，回环翻译测试通过，未连接真实供应商。

## v0.5.0 验证记录

2026-12-15，CPU 镜像，WhisperJAV 1.10.3。

- 47 项 pytest 通过。后端验证默认服务自动选择、各服务的默认模型、只传文件、按字段覆盖、旧配置的停用状态、密钥隔离和管理员权限。
- 前端构建及 Playwright 通过。验证九种预设、新增同类型服务、首个启用自动选中、持久化、连接测试、默认转写只发送 file，以及追加和独立翻译。
- 断网 CPU 容器成功转写并下载 original.ja.srt（607 字节）和 original.ja.vtt（615 字节）。回环模拟服务仅在两次手动刷新时收到 GET /v1/models 和 GET /api/tags。真实翻译模块的中法译文、重试、限频、上下文、采样与合成字幕测试通过。
- 未联系真实供应商，未验证其在线模型、账号权限、费用或翻译质量。

## v0.4.0 验证记录

2026-12-15，CPU 镜像，WhisperJAV 1.10.3。42 项 pytest 通过，含九种目标语言的文件命名、语言代码、权限、同语种拒绝、上下文、数值边界、默认值快照和追加翻译。Starlette 测试客户端仍有一条 httpx 弃用提示。

- 生产前端构建、Ruff、Playwright 通过。浏览器使用临时数据库和模拟执行器，验证配置保存、提示消失、连接测试、追加法语译文、上传 VTT 选择中文到韩语和语言列。
- 断网容器中使用真实 CPU 模型运行 tests/smoke.py，成功下载 original.ja.srt（607 字节）和 original.ja.vtt（615 字节）。
- tests/translation_smoke.py 核对镜像上游与服务报告的源语言和目标语言集合。真实翻译模块并行处理两份合成日语字幕，回环模拟供应商分别生成中文和法语结果。限频 60 次/分钟，首次返回 503，随后两次成功。检查了请求间隔、上下文、Temperature、Top P、译文内容和文件名。管理员测试连接另发一条合成字幕。
- 未连接外部供应商，不对翻译质量、其他供应商的 SDK 重试或采样行为作保证。未重新测量吞吐、GPU 或 Qwen。

## v0.3.0 历史验证记录

2026-12-14，本机 Xeon E5-2673 v4，20 个物理核、40 个逻辑线程、94 GiB 内存。运行期间机器另有其他负载。CPU 镜像 whisperjav-headless:cpu，WhisperJAV 1.10.3。

## 功能检查

- 30 项 pytest 用例通过，覆盖管理员和 API Key 权限、配置保存与恢复、写入失败、并发热更新、搜索排序、直接英译布尔校验、SRT 与 VTT 上传、追加翻译副本与重试、翻译和识别独立调度、音视频上传、拒绝多文件和无音轨视频、幂等冲突、参数校验、并发取消、清理与保留、任务历史与其他期限的边界校验、超时、中断恢复、六条流水线的命令构造、空字幕、低覆盖、失败及漏译后的单独重试。模拟子进程使用合成字幕。测试客户端有一条 Starlette 的 httpx 弃用提示。
- TypeScript 检查、Vite 生产构建、Ruff 校验和 CPU 镜像构建通过。默认非 root 用户与临时数据卷下，首页、/docs、/openapi.json、/healthz 和 /readyz 均返回 HTTP 200。
- Playwright 使用模拟执行器，验证标签页标题、Font Awesome 图标、保留期限跨页校验、鉴权、配置修改与刷新回读、供应商密钥隐藏、Swagger 渲染、音频上传、追加翻译、VTT 翻译、类型筛选、状态刷新、表格搜索、下载和清理确认，并在 375 像素宽度检查状态按钮与弹窗。
- 禁网容器使用 45.079 秒 ref.mp4，默认日语转写生成 9 条正文。通过 API 下载 SRT 607 字节，VTT 615 字节。上游模型刷新子进程退出时出现一次 Python resource_tracker 信号量回收警告，任务和下载成功。
- 通过 POST /api/v1/translate 上传合成 SRT，真实 WhisperJAV 翻译模块通过仅回环可用的模拟 OpenAI 兼容端点生成两条中文字幕。没有将真实字幕发送至外部。供应商鉴权、外部模型质量和实际计费行为未实测。
- 无 NVIDIA 设备，CUDA Compose 合并配置已校验，CUDA 镜像与推理未验证。Qwen 依赖构建导入通过，无本地 Qwen 权重，能力接口正确报告缺少模型。其他非默认流水线的既有基准来自原版 CLI，不等同于最终镜像全组合回归。

## 服务并行实测

以下为旧版基准数据。新版复测通过 HTTP 上传样本，计时包含上传耗时。每组新起服务，使用同一个 45.079 秒样片分别提交 N 个独立任务，默认日语模型、0.15 阈值、原版后处理、SRT，无中文翻译。每任务独立加载模型。计时从首次提交开始到轮询确认全部结束，不含服务自身启动。容器内存每半秒左右采样一次，含缓存。复测使用开发阶段同一引擎的 API 镜像，最终镜像另外验证了双格式下载。构建和其他任务有时间重叠，尤其是 8 路期间也进行了最终镜像转写验证。结果仅表示该负载观察，不能用作长片承诺或最大并发。

|进程 × 线程|成功数|批次秒|吞吐倍速|峰值 GiB|平均排队秒|平均识别阶段秒|
|---|---:|---:|---:|---:|---:|---:|
|1 × 4|1|58.32|0.77|4.93|0.03|35.83|
|2 × 4|2|63.2|1.43|8.75|0.16|39.41|
|4 × 4|4|72.84|2.48|17.17|0.13|47.29|
|5 × 4|5|86.57|2.60|21.67|0.13|62.74|
|8 × 2|8|132.01|2.73|34.14|0.11|103.64|

一部影片只占一个识别槽。提交独立的长文件时，进程和模型启动成本在整段上摊薄。此前 CLI 中一进程连续处理多个素材的吞吐，不能当作当前服务短任务的吞吐。固定样本的完整保留 47/122 是上轮针对日语模型和 VAD 0.15 的 AI 听评记录。本轮没有重复主观评分，未对新素材泛化能力作判断。

## 复现

以下命令从项目根目录执行，要求已构建 CPU 镜像，且本机有可读取的 benchmark/clips/ref.mp4 和 benchmark/models。容器内没有外部网络，不发布端口。每次使用新临时数据目录。请先核对可用内存，8 路会同时加载 8 份权重。

```bash
run_check() {
  docker run --rm --init --read-only --network none --cap-drop ALL \
    --security-opt no-new-privileges --memory 38g --memory-swap 38g \
    -u "$(id -u):$(id -g)" --tmpfs /tmp \
    --tmpfs "/data:uid=$(id -u),gid=$(id -g)" \
    --tmpfs "/cache:uid=$(id -u),gid=$(id -g)" \
    -v "$PWD/tests:/tests:ro" -v "$PWD/benchmark/clips/ref.mp4:/fixtures/ref.mp4:ro" \
    -v "$PWD/benchmark/models:/models:ro" \
    whisperjav-headless:cpu /api/bin/python "$@"
}
run_check /tests/smoke.py
run_check /tests/translation_smoke.py
run_check /tests/capacity.py 1 4
run_check /tests/capacity.py 2 4
run_check /tests/capacity.py 4 4
run_check /tests/capacity.py 5 4
run_check /tests/capacity.py 8 2
```

浏览器测试需安装测试依赖、构建 web、准备 Playwright Chromium 及系统依赖，然后运行 `PYTHONPATH=. .venv/bin/python tests/browser.py`。该测试只监听临时回环端口，使用临时 SQLite、假模型和合成音频。
