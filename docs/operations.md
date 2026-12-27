# 参数和任务管理

## 输入和并行

一个输入文件构成一个独立任务。服务调度的最小单位是文件，内部场景不能单独排队或抢占。CPU 和 GPU 分别按配置领取任务，优先级高的先运行，同优先级按入队时间和创建序号排序。已有运行任务不被抢占。每个识别进程的 OMP_NUM_THREADS、MKL_NUM_THREADS 使用 cpu_threads_per_task，OPENBLAS_NUM_THREADS、NUMBA_NUM_THREADS 为 1。这些配置不限制底层库创建的辅助线程总数。

任务状态统一为 queued、running、canceling、succeeded、failed、canceled。stage 记录具体阶段。转写附带字幕翻译时仍算一个 transcribe 任务。原文就绪后释放识别槽，状态回到 queued，stage 为 waiting_translation，与独立 translate 任务按优先级和进入翻译队列的时间竞争翻译槽。执行翻译时为 running / translating。任务详情提供当前阶段、已知场景进度、阶段耗时、每次尝试及产物。stage_seconds 由状态事件时间差得出，正在执行的最后阶段尚未计入。无可靠完成比例时 percent 为空。

| 方法 | 相对 /api/v1 的路径 | 行为 |
|---|---|---|
| GET | /status、/capabilities | 运行状态、上传限制、参数与模型 |
| GET、PUT | /admin/settings | 管理员读取或整体保存服务配置 |
| POST | /transcribe | 上传音频或带音轨的视频，可同时请求字幕翻译 |
| POST | /translate | 上传 UTF-8 SRT 或 WebVTT 字幕翻译 |
| POST | /tasks/{id}/translate | 复制已结束转写任务的原文，创建独立翻译任务 |
| GET | /tasks?status=failed&limit=20&offset=0 | 按创建时间倒序分页 |
| GET | /tags | 全部使用中的标签、各标签任务数和无标签任务数 |
| PUT | /tasks/{id}/tags | 替换任务标签，允许在任意阶段修改 |
| GET | /tasks/{id}、/tasks/{id}/events | 详情和事件历史 |
| POST | /tasks/{id}/cancel | 取消排队任务或请求终止运行进程 |
| POST | /tasks/{id}/retry | 创建新执行记录，沿用任务 ID 和参数 |
| GET | /tasks/{id}/artifacts | 产物列表，partial 标识不完整译文 |
| GET | /tasks/{id}/artifacts/{artifact_id} | 下载当前关联的产物 |
| DELETE | /tasks/{id} | 清理终态记录、上传副本和任务产物 |

GET /status 的 headless_version 是 Headless 服务版本，与 OpenAPI 一致。GET /capabilities 的 version 是上游 WhisperJAV 引擎版本。

任务列表支持 search 按文件名、任务 ID、client_id 或标签子串搜索，可与 status、task_type 和 tag 精确筛选组合。sort 可选 created_at、task_type、name、priority、status、stage、pipeline、model、device、language。descending 默认 true。先筛选和排序，再按 limit 和 offset 分页。

状态码 401 表示未登录或密钥不正确，403 表示权限不足或拒绝跨站写入，404 表示资源不存在，409 表示当前状态或幂等键冲突，413 表示超限，415 表示请求类型不受支持，422 表示输入或参数无效。启用鉴权后，程序请求使用 `Authorization: Bearer <API Key>`，浏览器可使用登录会话。健康检查、静态界面和 API 文档可匿名访问。/healthz 检查进程，/readyz 检查设备和至少一条基本可用流水线，不能替代具体任务的依赖验证。

调用方可提交 client_id、priority（-100 到 100）和请求头 Idempotency-Key。相同键和请求重用已有任务，键保留至删除任务。同一服务上的调用方可以管理所有任务。

### 访问控制

默认无需登录。启用后，通过 Web 密码登录的浏览器使用 12 小时 HttpOnly Cookie，重启服务需重新登录。设置页默认隐藏完整 API Key，点击「显示」时才向服务请求。仅持有 API Key 的客户端不能查看或更改凭据。修改密码、重新生成 API Key 或关闭鉴权需要已登录会话和当前密码。修改密码后其他会话失效。关闭鉴权后开放访问，重新启用时生成不同的 Key。

密码以带盐 scrypt 摘要保存。API Key 由数据库中的随机值和独立的 `/data/database/access.secret` 派生。启用鉴权后备份和恢复数据库时需同时保留该私密文件及权限。完整备份可以恢复密钥，请限制访问。使用反向代理时保留原始 Host 并正确转发 HTTPS 协议，浏览器跨站写入会被拒绝。

## 服务配置

在「服务设置 → 服务配置」切换分类编辑，点击「保存配置」一次提交所有分类。撤销更改可恢复服务器当前值。切换页签保留草稿，关闭弹窗时可确认放弃。服务端校验失败不改动生效配置。

| 操作 | 密码登录会话 | API Key | 关闭鉴权 |
|---|---|---|---|
| 查看运行状态、模型能力及已启用的供应商名称和模型 | 允许 | 允许 | 允许 |
| 提交、编辑标签、下载、取消、重试、清理任意任务 | 允许 | 允许 | 允许 |
| 读写服务配置、管理模型供应商 | 允许 | 403 | 允许 |
| 查看或轮换服务 API Key、修改密码 | 允许，修改时验证当前密码 | 403 | 先设置密码并启用鉴权 |

服务配置接口为 GET 和 PUT `/api/v1/admin/settings`。管理员使用 Web 会话，不附加 Authorization。携带有效 Bearer 时即使同时有 Cookie 也按调用方权限处理。保存时带完整配置和当前 revision，版本过时返回 409。配置使用临时文件原子替换，首次保存后以 `/data/database/settings.json` 的快照覆盖 YAML 中的可编辑字段。监听地址、挂载目录和模型注册表由部署配置维护。备份时一并保留设置文件。

- 调度与存储涵盖 CPU、GPU 和翻译并发数、每个识别任务的线程数、超时、上传上限、日志级别及保留期限。并发对下一轮调度生效，降额时等待已运行任务结束。超时在每个阶段启动时读取，取消等待在取消时读取。缩短保留期限可在下一轮清理时删除旧数据。
- 转写默认值包括流水线、语言、模型、设备、精度、场景和语音检测等。已入队任务保留提交时确定的识别选项及线程数。修改默认模型时服务检查模型、流水线、语言及设备是否匹配。
- 字幕翻译由各供应商的启用状态控制。可指定默认服务、模型与风格。转写任务需显式启用翻译，独立翻译请求不传 enabled。编辑或移除供应商时，等待翻译的任务会重新核对供应商配置，配置不符时停止，不会转发至替代服务。
- 供应商密钥只写，接口仅返回 has_key。留空表示保留，选中清除或变更供应商类型、地址会移除旧凭据。界面填写的密钥以明文存入权限为 0600 的设置文件，请限制数据卷和备份访问。通过 YAML 的 key_env 注入时只保存变量名，不复制环境变量值。Web 不能指定任意环境变量名。保存时不会向外部供应商发送网络请求。

## 模型与设备

配置文件以 [示例](../config/example.yaml) 为准。服务仅接受 models 注册的逻辑名称，路径相对于 /models。按模型实际来源填写 version，更新权重时也要更新 version，避免覆盖排队任务依赖的文件。任务显式值优先，然后匹配流水线的服务默认值，余下使用固定上游版本默认值。运行中任务不会读取新参数。模型注册或翻译服务配置发生变化时，旧任务可能失败，需要以新配置重新提交。

| 流水线 | 示例模型目录或文件 | 主要参数 |
|---|---|---|
| balanced | ja、small、large-v2、turbo | compute_type、vad_version、vad_threshold、scene_detection_method、model_refresh_audio_minutes |
| fast / faster | small | sensitivity、compute_type、speech_segmenter、speech_pad_ms |
| fidelity | small.pt | sensitivity、speech_segmenter、max_group_duration |
| transformers | kotoba | hf_beam_size、hf_temperature、hf_chunk_length、hf_stride、hf_scene |
| qwen | qwen | qwen_dtype、qwen_segmenter、qwen_enhancer、qwen_timestamp_mode、qwen_batch_size |

默认日语识别使用 ja。使用其他模型时请显式指定 engine.model 或调整 defaults.balanced.japanese_model。CT2 模型使用完整转换目录，Transformers 和 Qwen 使用本地 safetensors 模型快照。Qwen 仅做原文转写，可在转写后翻译到所选语言。默认用 silero-v4.0 切分、vad_only 计时。选用外部语音检测器时还需预置其模型，例如 FireRedVAD 的 fire/cmvn.ark 与 fire/model.pth.tar。上游某些 Silero 路径需要 torch/hub 下的缓存。可选 WhisperSeg 依赖 Hugging Face 缓存，CrispASR 对齐器需额外安装后端，当前镜像不具备时会拒绝相应参数。

/capabilities 返回各流水线的参数枚举、数值范围、可用模型及语言。cpu_benchmark 表示该流水线曾在本机测试过至少一种组合，不能证明所有模型或选项均经过验证。HF_HUB_OFFLINE 固定开启。部署应在本地提前准备模型，推荐在网络层限制容器出站访问，仅允许已批准的翻译目标。模型文件、翻译服务及挂载目录均由管理员管理。

## 字幕翻译

### 内置日中翻译

1. CPU、CUDA 镜像均内置 x86-64 CPU 版 llama-server。镜像构建从固定摘要的 Ollama 0.40.25 镜像提取推理程序、运行库和许可证，按 `docker/llama.sha256` 校验。最终容器不启动 Ollama，也不增加宿主端口。首次构建需额外下载构建源镜像。
2. 在 `MODEL_DIR/translation/` 放置一份或两份原始 GGUF 文件。质量档为 `Hy-MT3-7B-Q4_K_M.gguf`，速度档为 `Hy-MT3-1.8B-Q4_K_M.gguf`。下载来源和 SHA-256 见 `backend/local_models.json`。容器用户需要目录遍历与文件读取权限。不支持符号链接。替换前排空本地任务，采用原子替换。启动和每 30 秒检查文件身份，后台仅对变化的文件重新计算摘要。也可手动重新扫描。
3. 打开「服务配置 → 字幕翻译 → 内置本地翻译」，确认校验通过并勾选所需档位，设置默认档位、线程、并跑上限，启用后保存。首个启用的服务将成为默认服务。已有服务时如需改为本地，另选默认翻译服务，并将默认语言设为日语到中文。点击「测试本地翻译」用合成短句验证。繁忙时返回 409。选择该服务的字幕在容器内部处理，不会交给外部供应商。
4. 默认翻译线程为可用 CPU 数与 8 中较小者。两档共享一组资源参数，使用翻译总并发。有本地任务等待可用翻译槽时，已运行的 CPU 转写自然结束，新转写受并跑上限约束。留空沿用全局 CPU 路数。建议本机从 3 路转写和 12 线程翻译起测。空闲默认 300 秒释放模型，设为 0 可立即释放。加载与单句请求超时默认各 120 秒。
5. 推理失败、磁盘保护或中断后可重试同一任务。原文、模型及推理参数一致时从已完成条目恢复。断点含私有字幕，受失败临时文件期限约束，成功、取消或删除时清理。配置或断点不匹配时请核对权重并重新提交。回退旧版前排空本地任务并移除内置服务，保留原设置备份。

### 共享本地推理进程（v0.15.0）

在「服务配置 → 调度与存储」设置翻译最大并发（`execution.max_translation_tasks`）。该值同时决定全局翻译任务上限和本地推理槽数。保留已有配置，设为 1 即串行。若设为 2，可以运行两项兼容的本地任务，也可运行一项本地任务和一项外部任务。连接测试仍需等待本地任务全部退出，且占用一个翻译名额。

- 内置模型的翻译线程由所有槽位共享。两路并发、8 个线程表示共用 8 个推理线程。每路上下文保留 4096 个令牌，增加槽位会增加内存需求。建议从 2 路开始。单份字幕仍逐条翻译，多路需有多个任务。
- 仅推理快照相同的任务可共享进程。修改默认线程只影响新提交的任务。另一模型或线程配置排到本地队首时，等待在途任务完成，再切换模型或线程，后续同档任务不会越过它。改变翻译并发也会等待当前本地任务结束再重建推理进程。
- 一个任务被取消、超时或触发单句重试时，不主动终止仍有其他任务使用的进程。共享进程自身崩溃仍会影响所有在途请求，各任务按各自的重试和超时限制恢复。每个任务独立记录进度与断点。
- 进程资源每次只采样一次，按采样时参与任务数均摊 CPU、RSS 和读写。单任务数值为估算，峰值不可直接相加。空闲时只计入容器。

### 翻译超时与并发调优（v0.14.1）

在「服务设置 → 服务配置 → 调度与存储 → 超时（秒）」修改以下正整数。保存后从下一次翻译执行起生效，等待和转写时间不计入翻译时限。已有实例保留管理员此前保存的总超时，升级不会覆盖显式配置。

| execution 字段 | 新安装默认值 | 作用 |
|---|---:|---|
| translation_timeout_seconds | 14400 | 所有供应商每次翻译的总时限，含加载、重试和导出。到期返回 timeout |
| local_translation_stall_seconds | 300 | 内置翻译从处理一条字幕到该条通过校验的最长时间，包含模型加载和重试。到期返回 local_translation_stalled |

单句请求失败可以重试，重试不会重置无进展计时。持续完成新字幕仍受总时限约束。长片可按字幕条数和实际每条耗时估算总时限并预留余量。超时后检查原文和断点，在失败临时文件过期前使用「重试翻译」。已有进度的任务请勿重新提交为新任务，否则无法复用断点。

质量档与 CPU 转写并跑时，可先试 4 路 × 4 线程转写和 8 线程翻译。若翻译积压，尝试 3 路与 12 线程。降低并跑上限后，已运行的转写自然结束，数量降至上限后才领取下一项本地翻译。比较相同时段内完成转写的媒体时长、完成翻译条数和待翻译队列变化。扣除重试恢复的条目，避免重复计算。

### 外部供应商

v0.5.0 移除全局翻译开关。新安装没有已启用的供应商。读取旧配置时，原全局开关关闭的实例会保留各项配置并停用所有服务，原默认模型归入对应服务。保存后使用新结构。

1. 在「服务配置 → 字幕翻译」展开一个预设，填写密钥。Custom 和 Ollama 可配置地址，密钥可选。同类服务需要多个账号或地址时，可添加独立命名的服务。
2. 选择或手填默认模型。启用后保存，首个启用的服务自动成为默认。高级设置可增加额外许可模型。每个服务的 models 包含默认模型和额外许可模型。变更默认模型时，如希望保留旧模型的调用权限，请将其加入额外许可模型。
3. 如需发现模型，手动点击「刷新模型」。POST /api/v1/admin/translation/models 使用当前表单的 provider、type 及可选 endpoint、api_key、clear_key。仅在名称、类型和地址匹配时使用已存密钥。刷新向所选服务发送列表请求（Custom 的 models 或 Ollama 的 api/tags），不发送字幕，不改变许可范围。普通任务不会触发上游的模型列表预检查。启用鉴权后，仅 Web 管理员可刷新。升级上游时运行 `python3 docker/presets.py benchmark/upstream > backend/provider_catalog.json` 重新生成内置候选。

还未通过 Web 保存过配置时，也可以用下面的 YAML 初始化内网 OpenAI 兼容服务。

```yaml
translation:
  default_source: japanese
  default_target: chinese
  default_provider: intranet
  scene_threshold: 60
  max_batch_size: 30
  temperature: null
  top_p: null
  providers:
    intranet:
      enabled: true
      type: custom
      endpoint: http://translation.lan:8000/v1
      default_model: my-model
      models: [my-model]
      key_env: TRANSLATION_KEY
      max_retries: 3
      rate_limit: 60
```

默认源语言只用于上传字幕。转写附带翻译、追加翻译继承原文语言。默认目标语言用于所有翻译入口，源和目标不能相同。每个任务只选择一个目标，需要多个目标时可以重复追加翻译。服务不会自动下载 Ollama 模型。

供应商的 max_retries 取 1–10，默认 3，控制 PySubtrans 客户端对可重试错误的重试次数。供应商 SDK 自身也可能重试。rate_limit 为每分钟 1–1000 次，空值不额外限制。同一服务名的所有翻译进程和连接测试在发出 HTTPX 同步 POST 时共享间隔（60 秒除以限额），包括重试。限流等待计入超时。不同服务名分别计数，即使它们使用同一个账户。切换默认服务不会改变已提交任务的选择。从 v0.5.1 起，新提交的任务在翻译开始或重试前按原服务名检查可用性、类型和地址，并确认原模型仍在许可列表中。任一检查失败时以 translation_config_changed 停止，不转发至其他服务。新增或重排模型、移除其他模型、切换默认模型均不影响仍获许可的任务。密钥、限频和重试次数采用翻译开始时的有效配置。升级前的任务只保存了完整配置的摘要，仍需匹配旧摘要。

管理员保存并启用服务后，可以手动点击「测试连接」。该操作调用 POST /api/v1/admin/translation/test，JSON 例如 `{"provider":"intranet","model":"my-model"}`。模型可省略。它用一条合成日语字幕实际请求英译，可能产生费用，不读取真实任务，不创建历史，超时 60 秒。一次仅运行一项测试。启用鉴权后，API Key 无此权限。保存设置本身不会触发外发。

容器内 localhost 仅指容器自己。对无需认证的 custom 或 ollama 可省略 key_env。Ollama 使用已运行实例的基础 URL，提前安装模型。支持 deepseek、openrouter、gemini、claude、gpt、glm、groq、ollama、custom。云服务使用固定地址，默认模型可用 default_model 指定。不要把密钥放在 URL 或 YAML。通过 Compose 覆盖文件显式注入指定变量，例如：

```yaml
services:
  headless:
    environment:
      TRANSLATION_KEY: ${TRANSLATION_KEY:?required}
```

仅设置 .env 中的 TRANSLATION_KEY 不会自动传入容器。管理员启用且请求选中相应配置后，上游会把字幕正文及可选影片标题、人物名称和剧情发给选中的服务。请求不能覆盖服务地址或密钥。若当前提供商失败，不自动改用其他提供商。

上传音视频时，将以下 JSON 作为 request 文本字段提交。同一任务在识别完成后执行翻译。独立翻译的参数见[调用指南](tasks.md)。

```json
{
  "translation": {"enabled":true}
}
```

默认生成原文 SRT。output.format 可选 srt、vtt、both。直接转英语使用 `engine.direct_to_english=true`（默认 false），与字幕翻译互斥。译文通过 WhisperJAV 的 translate_with_config 生成。翻译失败时保留原文，重试优先复用完整的内部 SRT。出现明确的漏译信号或条数减少时标记 translation_incomplete，保留部分译文。条数检查无法发现全部翻译错误。

## 恢复与清理

取消运行任务先进入 canceling。向进程组发送 SIGTERM，默认等待 15 秒后强制结束，进程退出后才更新为 canceled。整理产物期间不可取消。进程超时默认识别 24 小时、翻译 1 小时。重启恢复 queued，其他未确认完成的任务记为中断失败，已请求取消的任务记为取消。仅 failed 允许重试，不自动重跑。

默认保留上传 7 天、失败临时目录 24 小时、产物 30 天、脱敏执行日志 14 天、任务历史 90 天。任务历史须覆盖其他所有保留期限，允许相等。失败临时文件按每 24 小时一天向上取整。例如 49 小时要求历史至少保留 3 天。Web 界面会提示最少天数，服务端拒绝保存不符合规则的配置。启动时也会校验 YAML 和已保存的设置，升级前请检查这两处。每分钟检查已结束任务，删除历史也会删除其余相关文件。数据库和工作目录必须为本实例专用，SQLite 使用本地文件系统，避免跨主机共享。备份数据库时使用 SQLite 一致性备份或先停止服务。

## 调度管理与恢复

管理面板「调度管理」可切换持久模式。管理员调用 `POST /api/v1/admin/scheduler`，例如 `{"mode":"paused"}`。normal 恢复正常，paused 停止领取所有新阶段，pause_asr 或 pause_translation 仅暂停对应队列。暂停时仍可提交。maintenance 拒绝新任务和手动重试，继续处理已有队列。切换模式会替换上一模式。停机前先进入维护模式，确认 /status 的 drained 为 true。paused 可额外传 cancel_active=true，取消运行中的任务，校验和提交产物阶段除外。

服务配置中 execution.recovery_attempts 默认为 0。启用后，重启时将被中断且仍有输入的任务自动重新排队，每个任务最多恢复指定次数（上限 10）。已完成转写且原文可用时只重试翻译，其他转写从头开始。未完成的翻译可能重复计费。已取消任务不恢复。

storage.min_free_mb 默认 1024 MiB。数据盘可用空间过低时拒绝上传（507），停止领取新任务，释放空间后继续。阈值不为运行中的任务预留全部临时文件空间。管理员可通过 GET /api/v1/admin/storage 按需统计目录大小，POST /api/v1/admin/storage/sweep 按既有保留策略清理过期数据。不会清空仍在使用的模型缓存。

## 资源监控（v0.12.0）

点击底部 CPU / 内存打开曲线，可切换 1、6、24 小时，指向曲线查看时间和数值。服务设置 → 服务配置 → 调度与存储支持修改以下 execution 参数。

| 参数 | 默认值 | 范围 |
|---|---:|---:|
| sample_seconds（运行采样秒数） | 2 | 1–60 |
| idle_sample_seconds（空闲采样秒数） | 15 | 1–300 |
| raw_hours（原始采样小时数） | 24 | 1–168 |
| minute_days（分钟汇总天数） | 30 | 1–365 |

监控默认启用，任务进程启动后主动唤醒。原始记录和分钟汇总在运行期间约每 10 秒批量写入 SQLite，间隔较长时随采样落库，任务阶段进程全部结束时也会写入。每约 10 分钟检查保留期，缩短期限后到期样本会清除。任务资源汇总随任务历史删除。异常断电可能丢失尚未写入的样本。升级前没有资源采样的任务不会补造数据。不会根据资源占用自动改变并发数。

### 查询

- GET /api/v1/status 的 resources 提供最新采样。at 是 Unix 秒。cpu_cores 为消耗 CPU 秒数与实际采样间隔的比值，cpu_limit 取调度亲和性和可见 CPU 配额中的较小值。memory_bytes 包含文件缓存，memory_limit 无上限时为空。read_bps、write_bps 为各设备块 I/O 字节每秒之和。首次采样缺少速度基线时为空。
- GET /api/v1/resources?minutes=60，范围 1–1440。返回 latest、points、until 和 resolution。跨度不超过一小时返回原始点（resolution=0），更长时返回分钟算术均值及 peak_ 前缀的峰值（resolution=60）。until 可传 Unix 秒回看早期时间窗，after 只返回晚于指定 Unix 秒的点。分钟点使用分钟起始时间，刷新时需重新读取最后一分钟。latest 始终表示当前最新采样。
- GET /api/v1/tasks/{id} 的 resources 按执行次数返回 total 和 stages。点击任务详情下的「资源占用」查看。CPU 用核数和累计 CPU 秒表示，RSS 及读写量使用字节。采样按当时的阶段归属，阶段切换边界可能有一个采样间隔的偏差。
- GET /api/v1/statistics 的 groups[].resources 汇总对应配置下有采样的成功任务最后一次执行。平均值按采样时长加权，峰值取单项最高采样值，tasks 为参与的任务数。cpu_per_media_hour 是累计 CPU 秒除以采样任务的媒体总秒数，等价于每媒体小时消耗的核时。吞吐量列仍统计所有已知工作量的成功任务。

### 口径与限制

容器 CPU、内存、I/O 依赖 Linux cgroup v2。无需挂载宿主机 /proc 或 Docker 套接字。任务通过 /proc 统计工作进程及其同一会话的子进程，不计服务本身和队列等待。内存按进程 RSS 相加，共享页可能重复计算。块设备读写与应用层文件字节数不同。短进程、进程退出前最后一个采样区间、跨采样点峰值和离开会话的子进程可能遗漏，读写计数还会受子进程回收影响。指标是估算值，不适合作为精确计费依据。

GPU 通过 NVIDIA 运行时提供的 nvidia-smi 读取，需容器具备 utility 能力。gpu_percent 是可见显卡利用率的算术平均，vram_bytes、vram_limit 分别为显存用量和容量总和，包含同卡其他进程。不提供任务级显卡归属。指标不可用时显示「—」或隐藏显卡曲线。
