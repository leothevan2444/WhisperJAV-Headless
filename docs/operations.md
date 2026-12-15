# 参数和任务管理

## 输入和并行

一个输入文件构成一个独立任务。服务调度的最小单位是文件，内部场景不能单独排队或抢占。CPU 和 GPU 分别按配置领取任务，优先级高的先运行，同优先级按入队时间和创建序号排序。已有运行任务不被抢占。每个识别进程的 OMP_NUM_THREADS、MKL_NUM_THREADS 使用 cpu_threads_per_task，OPENBLAS_NUM_THREADS、NUMBA_NUM_THREADS 为 1。这些配置不限制底层库创建的辅助线程总数。

任务状态统一为 queued、running、canceling、succeeded、failed、canceled。stage 记录具体阶段。转写附带中文翻译时仍算一个 transcribe 任务。原文就绪后释放识别槽，状态回到 queued，stage 为 waiting_translation，与独立 translate 任务按优先级和进入翻译队列的时间竞争翻译槽。执行翻译时为 running / translating。任务详情提供当前阶段、已知场景进度、阶段耗时、每次尝试及产物。stage_seconds 由状态事件时间差得出，正在执行的最后阶段尚未计入。无可靠完成比例时 percent 为空。

| 方法 | 相对 /api/v1 的路径 | 行为 |
|---|---|---|
| GET | /status、/capabilities | 运行状态、上传限制、参数与模型 |
| GET、PUT | /admin/settings | 管理员读取或整体保存服务配置 |
| POST | /transcribe | 上传音频或带音轨的视频，可同时请求中文翻译 |
| POST | /translate | 上传 UTF-8 SRT 或 WebVTT 字幕翻译 |
| POST | /tasks/{id}/translate | 复制已结束转写任务的原文，创建独立翻译任务 |
| GET | /tasks?status=failed&limit=20&offset=0 | 按创建时间倒序分页 |
| GET | /tasks/{id}、/tasks/{id}/events | 详情和事件历史 |
| POST | /tasks/{id}/cancel | 取消排队任务或请求终止运行进程 |
| POST | /tasks/{id}/retry | 创建新执行记录，沿用任务 ID 和参数 |
| GET | /tasks/{id}/artifacts | 产物列表，partial 标识不完整译文 |
| GET | /tasks/{id}/artifacts/{artifact_id} | 下载当前关联的产物 |
| DELETE | /tasks/{id} | 清理终态记录、上传副本和任务产物 |

GET /status 的 headless_version 是 Headless 服务版本，与 OpenAPI 一致。GET /capabilities 的 version 是上游 WhisperJAV 引擎版本。

任务列表支持 search 按文件名、任务 ID 或 client_id 子串搜索，可与 status 和 task_type 筛选组合。sort 可选 created_at、task_type、name、priority、status、stage、pipeline、model、device、language。descending 默认 true。先筛选和排序，再按 limit 和 offset 分页。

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
| 提交、下载、取消、重试、清理任意任务 | 允许 | 允许 | 允许 |
| 读写服务配置、管理翻译供应商 | 允许 | 403 | 允许 |
| 查看或轮换服务 API Key、修改密码 | 允许，修改时验证当前密码 | 403 | 先设置密码并启用鉴权 |

服务配置接口为 GET 和 PUT `/api/v1/admin/settings`。管理员使用 Web 会话，不附加 Authorization。携带有效 Bearer 时即使同时有 Cookie 也按调用方权限处理。保存时带完整配置和当前 revision，版本过时返回 409。配置使用临时文件原子替换，首次保存后以 `/data/database/settings.json` 的快照覆盖 YAML 中的可编辑字段。监听地址、挂载目录和模型注册表由部署配置维护。备份时一并保留设置文件。

- 调度与存储涵盖 CPU、GPU 和翻译并发数、每个识别任务的线程数、超时、上传上限、日志级别及保留期限。并发对下一轮调度生效，降额时等待已运行任务结束。超时在每个阶段启动时读取，取消等待在取消时读取。缩短保留期限可在下一轮清理时删除旧数据。
- 转写默认值包括流水线、语言、模型、设备、精度、场景和语音检测等。已入队任务保留提交时确定的识别选项及线程数。修改默认模型时服务检查模型、流水线、语言及设备是否匹配。
- 中文翻译需同时启用全局开关和指定供应商。可指定默认服务、模型与风格。转写任务需显式启用翻译，独立翻译请求不传 enabled。编辑或移除供应商时，等待翻译的任务会重新核对供应商配置，配置不符时停止，不会转发至替代服务。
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

默认日语识别使用 ja。使用其他模型时请显式指定 engine.model 或调整 defaults.balanced.japanese_model。CT2 模型使用完整转换目录，Transformers 和 Qwen 使用本地 safetensors 模型快照。Qwen 仅做原文转写，可在转写后翻译成中文。默认用 silero-v4.0 切分、vad_only 计时。选用外部语音检测器时还需预置其模型，例如 FireRedVAD 的 fire/cmvn.ark 与 fire/model.pth.tar。上游某些 Silero 路径需要 torch/hub 下的缓存。可选 WhisperSeg 依赖 Hugging Face 缓存，CrispASR 对齐器需额外安装后端，当前镜像不具备时会拒绝相应参数。

/capabilities 返回各流水线的参数枚举、数值范围、可用模型及语言。cpu_benchmark 表示该流水线曾在本机测试过至少一种组合，不能证明所有模型或选项均经过验证。HF_HUB_OFFLINE 固定开启。部署应在本地提前准备模型，推荐在网络层限制容器出站访问，仅允许已批准的翻译目标。模型文件、翻译服务及挂载目录均由管理员管理。

## 中文翻译

默认关闭。可在「服务配置 → 中文翻译」中添加供应商、填写许可模型并启用服务。还未通过 Web 保存过配置时，也可以用下面的 YAML 初始化内网 OpenAI 兼容服务。

```yaml
translation:
  enabled: true
  providers:
    intranet:
      enabled: true
      type: custom
      endpoint: http://translation.lan:8000/v1
      models: [my-model]
      key_env: TRANSLATION_KEY
```

容器内 localhost 仅指容器自己。对无需认证的 custom 或 ollama 可省略 key_env。Ollama 使用已运行实例的基础 URL，提前安装模型。支持 deepseek、openrouter、gemini、claude、gpt、glm、groq、ollama、custom。云服务只配置 type、models、enabled 及 key_env。不要把密钥放在 URL 或 YAML。通过 Compose 覆盖文件显式注入指定变量，例如：

```yaml
services:
  headless:
    environment:
      TRANSLATION_KEY: ${TRANSLATION_KEY:?required}
```

仅设置 .env 中的 TRANSLATION_KEY 不会自动传入容器。管理员启用且请求选中相应配置后，上游会把字幕正文发给选中的服务。请求不能覆盖服务地址或密钥。若当前提供商失败，不自动改用其他提供商。

上传音视频时，将以下 JSON 作为 request 文本字段提交。同一任务在识别完成后执行翻译。独立翻译的参数见[调用指南](tasks.md)。

```json
{
  "engine": {"pipeline":"balanced","language":"japanese","vad_threshold":0.15},
  "translation": {"enabled":true,"provider":"intranet","model":"my-model","target":"chinese","tone":"standard"},
  "output": {"format":"both","signature":false}
}
```

默认生成原文 SRT。output.format 可选 srt、vtt、both。直接转英语使用 `engine.direct_to_english=true`（默认 false），与中文翻译互斥。中文字幕通过 WhisperJAV 的 translate_with_config 生成。翻译失败时保留原文，重试优先复用完整的内部 SRT。出现明确的漏译信号或条数减少时标记 translation_incomplete，保留部分译文。条数检查无法发现全部翻译错误。

## 恢复与清理

取消运行任务先进入 canceling。向进程组发送 SIGTERM，默认等待 15 秒后强制结束，进程退出后才更新为 canceled。整理产物期间不可取消。进程超时默认识别 24 小时、翻译 1 小时。重启恢复 queued，其他未确认完成的任务记为中断失败，已请求取消的任务记为取消。仅 failed 允许重试，不自动重跑。

默认保留上传 7 天、失败临时目录 24 小时、产物 30 天、脱敏执行日志 14 天、任务历史 90 天。任务历史须覆盖其他所有保留期限，允许相等。失败临时文件按每 24 小时一天向上取整。例如 49 小时要求历史至少保留 3 天。Web 界面会提示最少天数，服务端拒绝保存不符合规则的配置。启动时也会校验 YAML 和已保存的设置，升级前请检查这两处。每分钟检查已结束任务，删除历史也会删除其余相关文件。数据库和工作目录必须为本实例专用，SQLite 使用本地文件系统，避免跨主机共享。备份数据库时使用 SQLite 一致性备份或先停止服务。
