# <img src="web/src/logo.svg" width="32" height="32" alt=""> WhisperJAV Headless

Linux 单机字幕任务服务。FastAPI、SQLite 持久化队列、中文 Web 管理界面与独立的 WhisperJAV 1.10.3 引擎运行在一个容器内。

**一个任务处理一个输入文件。** 同时提交五个文件且 CPU 并发设为 5，最多启动五个识别进程。单个文件内部的场景切分由 WhisperJAV 执行，不会被分到不同任务进程。每个识别任务独立启动、加载和释放模型。翻译使用单独的并发配额。v0.15.0 起，内置翻译可让同一模型和线程配置的多个任务共享一个推理进程。在「服务配置 → 调度与存储」设置翻译最大并发。

## 快速开始

需要 Linux、Docker Engine 与支持 Compose v2 语法的 Docker Compose。初次构建会从 GitHub、PyPI、PyTorch 及 npm 下载公开依赖，构建脚本将固定版本的 WhisperJAV 和引擎依赖打包到镜像中。启动已有镜像无需重新拉取上游源码。识别模型权重和媒体由部署方提供。CPU 构建在 x86-64 上测试。建议为构建和镜像预留至少 25 GiB 磁盘，首个日语模型任务预留 8 GiB 以上可用内存。

1. 准备模型目录，将 `TransWithAI/whisper-ja-1.5B-ct2` 的完整本地快照放在 `models/ja/`，含 config.json、model.bin、tokenizer.json、vocabulary.json 等。只使用受信任的模型文件。已有本地基准缓存时可直接把 MODEL_DIR 指向其 models 目录，无须重复下载。
2. 复制 `.env.example` 为 `.env`，设置 MODEL_DIR 为宿主机模型目录。默认进程 UID/GID 为 10001:10001，需要对挂载目录有读取和遍历权限。媒体由客户端上传。
3. 根据需要复制 `config/example.yaml` 为 `config/local.yaml`，在 .env 设置 CONFIG_FILE=./config/local.yaml。修改配置后重建服务容器，已有数据库和产物保留在命名卷。

```bash
docker compose up -d --build
docker compose logs -f headless
curl http://127.0.0.1:8080/readyz
```

浏览器打开 http://127.0.0.1:8080 ，默认无需登录。API 文档在 /docs，OpenAPI 在 /openapi.json。通过 SSH 时可使用 `ssh -L 8080:127.0.0.1:8080 user@server`。监听默认仅限宿主机回环。如需内网访问，修改 BIND 或配置 HTTPS 反向代理。部署时避免在明文公网中传输密钥或文件。

**首次启动默认关闭鉴权。** 此时任何能连接服务的人都能操作任务、下载字幕、更改服务配置和设置密码。重启后保留原鉴权状态。建议先通过本机访问「服务设置 → 访问控制」，设置 Web 密码并启用鉴权，再将 `BIND` 改为内网地址或 `0.0.0.0` 并重建容器。自定义配置升级时删除旧的 `server.api_key_env`，旧服务端环境变量 `HEADLESS_API_KEY` 不再生效。

启用后系统自动生成 API Key。登录后可在设置页点击「显示」查看和复制，默认仅显示尾号。重新生成会立即使旧 Key 失效。修改 Web 密码保留当前 Key。详见[运维说明](docs/operations.md)。

## 修改服务设置

在「服务设置 → 服务配置」中编辑调度、存储、转写默认值和模型供应商，点击「保存配置」即可生效。开启鉴权后，只有密码登录的管理员能读取或修改服务配置。API Key 仍可管理任务和查询可用能力。关闭鉴权时不限制管理权限。

首次保存后，界面管理的配置会写入 `/data/database/settings.json`，重启时优先于 YAML 中的对应字段。该文件权限为 0600，包含在界面填写的供应商密钥明文，需保护数据卷和备份。端口、挂载、模型注册仍由部署配置控制。详见[配置与权限](docs/operations.md#服务配置)。

## 字幕翻译

**内置日中翻译（v0.14.0）** 在容器内使用 CPU。质量优先为 Hy-MT3 7B Q4_K_M，速度优先为 Hy-MT3 1.8B Q4_K_M。两档均为可选安装，初始关闭。按[本地部署说明](docs/operations.md#内置日中翻译)准备权重，在「服务设置 → 服务配置 → 字幕翻译 → 内置本地翻译」启用并选择默认档位。服务不自动下载模型，不需要运行 Ollama 服务。

**其他模型供应商** 支持 4 种源语言和 9 种翻译目标。打开「服务设置 → 服务配置 → 字幕翻译」，展开供应商，填写密钥或内网地址，确认默认模型，勾选「启用此服务」并保存。首个启用的服务自动成为默认值。初始没有启用的服务，默认方向为日语到中文。

程序调用时，上传字幕只需文件，追加翻译只需任务 ID，音视频转写需要译文时附加 `{"translation":{"enabled":true}}`。各入口均可单独覆盖目标语言、服务或模型。选择外部翻译时会把字幕及填写的上下文发送给所选服务。刷新模型和测试连接须管理员手动触发。

新产物名称含语言代码，例如 `original.ja.srt`、`translation.fr.vtt`。程序应按返回的产物 ID 下载。接口参数和多语言示例见[调用指南](docs/tasks.md)。

## 提交与查询

详见 [转写与翻译 API 调用指南](docs/tasks.md)，包括音视频上传、引擎参数、翻译、幂等重发及产物下载。

下例假设已启用鉴权，客户端将设置页显示的 API Key 保存至环境变量 HEADLESS_API_KEY。关闭鉴权时省略所有 `-H "$auth"`。上传音视频使用 /transcribe，上传字幕使用 /translate。两者均用 multipart/form-data。幂等键由客户端为每次新请求生成，重发同一请求时复用。

```bash
api=http://127.0.0.1:8080/api/v1
auth="Authorization: Bearer $HEADLESS_API_KEY"
curl -H "$auth" "$api/capabilities"
key=$(openssl rand -hex 16)
curl -H "$auth" -H "Idempotency-Key: $key" -F 'file=@example.mp4' "$api/transcribe"

curl -H "$auth" -F 'file=@example.wav' \
  -F 'request={"output":{"format":"both"},"priority":1}' "$api/transcribe"

id=替换为返回的任务ID
curl -H "$auth" "$api/tasks/$id"
curl -H "$auth" "$api/tasks/$id/events"
curl -H "$auth" "$api/tasks/$id/artifacts"
artifact=替换为产物ID
curl -f -H "$auth" "$api/tasks/$id/artifacts/$artifact" -o subtitle.srt
```

启用字幕翻译服务后，可用 `curl -H "$auth" -F file=@example.srt "$api/translate"` 上传字幕，或用 `curl -H "$auth" -X POST "$api/tasks/$id/translate"` 翻译已完成的转写结果。两者都会产生新任务并把字幕发送给已配置的供应商。

提交任务时可以填写多个标签，用中英文逗号分隔。选中任务后点击「编辑标签」即可添加、移除或清空标签。左侧可按标签筛选，搜索框也支持标签关键词。追加翻译默认复制原任务的标签。API 调用在 request 中加入 `"tags":["待校对","片单 A"]` 即可。

任务列表支持 Ctrl（macOS 用 ⌘）单击增减选择、Shift 单击连续选择、Ctrl + Shift 单击追加区间。聚焦任务行后按 Ctrl + A 全选当前页，Esc 清空选择。自动刷新保留本页仍可见的选中任务，翻页、排序或切换筛选会清空选择。右键选中行保留多选，右键其他行切换为单选。仅当所有选中任务均允许相应操作时，才能批量取消或清理。

右键单击任务行可以查看详情、下载已有字幕或执行任务操作。键盘选中任务行后按 Shift + F10 也可打开菜单。拖动表头调整列顺序，单击可排序的表头进行排序。右键单击表头可以逐列移动或恢复默认顺序。列顺序保存在当前浏览器中，不同访问地址分别保存。

任务列表分别显示转写与翻译进度，「预计剩余」按整个任务的剩余处理时间估算，不含排队。详情区同时显示当前阶段的预计剩余时间、任务预计剩余时间和预计完成时间。估算会参考本机成功任务的耗时，并随场景或翻译批次更新。数据不足时整项预测显示「计算中」或「—」。

更多说明见 [配置、模型与任务生命周期](docs/operations.md) 和 [测试结果及复现](docs/validation.md)。

## 队列、通知与统计

- 在「调度管理」中暂停转写、翻译或全部调度。维护模式拒收新任务并处理现有队列，手动挂起的任务需先恢复或取消。自动恢复默认关闭，数据盘默认保留 1024 MiB。[调度与存储说明](docs/operations.md)
- 拖入文件或多选同类文件即可批量提交。右键等待任务调整队列，右键已结束且输入仍可用的任务重新提交。拖动列边界调宽，双击适配，右键表头选择可见列。
- 管理面板通过一条 SSE 连接接收任务进度、状态变化和资源采样。外部程序可使用 `GET /api/v1/events` 按任务、客户端、类型、标签或事件名订阅，支持断线续订。默认开启，最多 100 条连接，事件保留 7 天。在「服务配置 → 调度与存储」中调整。[订阅示例与恢复流程](docs/tasks.md#sse-任务事件订阅v0130)
- 「服务设置 → Webhook」管理通知目标，默认不外发。启用前请确认接收地址可信，签名密钥会存入本机 SQLite，请保护数据卷和备份。[事件与签名](docs/tasks.md)
- 「性能统计」显示成功率相关计数、排队耗时、转写倍速、翻译速度和预测误差。SSE 连接正常时前台每分钟校对快照。断开或关闭订阅时自动轮询，任务活跃时约每 3 秒一次，空闲时约 6 秒一次。后台标签页约每 45 秒校对一次。返回前台时立即更新，设置、引擎能力和标签按变化刷新，手动刷新可强制重新读取。

点击底部 CPU / 内存可查看近 1、6、24 小时资源曲线。任务详情的「资源占用」按执行次数、处理阶段展示 CPU、内存和磁盘读写。性能统计支持按配置对比资源成本。采样频率及历史保留时间见[资源监控说明](docs/operations.md#资源监控v0120)。

## 默认行为

默认使用 Balanced、日语、原文 SRT、CPU INT8、Aggressive、Semantic、Silero v4.0，日语 Balanced 的 VAD 阈值为 0.15。上游长音频模型刷新保持 20 分钟。未引入额外短句恢复或字幕时间轴算法。未启用翻译时不会提交字幕给翻译服务。任务成功表示请求的处理流程完成，不保证对白准确。空字幕与低覆盖会显示提示。

默认 CPU、GPU 与翻译并发上限各为 1，CPU 任务设置 OMP 和 MKL 为 4 线程。请结合内存与长文件的临时磁盘需求调整。引擎直接读取独立任务目录中的上传文件。数据卷需容纳输入副本、提取音轨和切分结果。大文件上传还需要临时缓冲空间。

## GPU 部署

需要 NVIDIA 显卡、与 CUDA 12.8 对应的驱动、配置好 GPU 运行时的 NVIDIA Container Toolkit 和支持 gpus 的 Compose。将配置 execution.device 改为 cuda 或 auto。执行：

```bash
docker compose -f compose.yaml -f compose.cuda.yaml up -d --build
```

CUDA 构建目标使用 PyTorch cu128。当前服务器没有 GPU，尚未验证 CUDA 镜像构建、实际推理或显存上限。显式请求 cuda 在不可用时会被拒绝。首版不调度跨卡任务。

## 开发

本地字幕翻译详见[方案 D 实现设计](docs/local-translation-design.md)。维护者更新翻译模型时可按[离线评测规程](docs/translation-evaluation.md)比较候选与现役模型。评测只用于开发决策，不集成到服务中。

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest httpx playwright
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m pytest -q
```

本地开发需要 FFmpeg/FFprobe。设置 HEADLESS_CONFIG、ENGINE_PYTHON 和 ENGINE_SOURCE 后从仓库根目录执行 `.venv/bin/python -m backend.main`。使用本地绝对路径和独立可写的数据、缓存目录。仅允许单个服务进程持有数据库目录的调度锁。不要增加 Uvicorn Worker 数。

上游 [WhisperJAV](https://github.com/meizhong986/WhisperJAV) 固定到 `78748ca0910e7869df3022b193001fc03fd9af37`。镜像中的 /upstream/LICENSE 保留原许可。使用模型和翻译服务时请核对各自许可与服务条款。

本机已有 20 物理核和 94 GiB 内存，可选 `CONFIG_FILE=./config/local-cpu.example.yaml` 使用 5 路 × 4 线程及 2 路翻译。通用配置仍为 1 路。
