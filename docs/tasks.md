# 转写与翻译 API 调用指南

| POST 接口 | 输入 | 返回的 task_type |
|---|---|---|
| /api/v1/transcribe | 单个音视频文件，可附带字幕翻译 | transcribe |
| /api/v1/translate | 单个字幕文件 | translate |
| /api/v1/tasks/{id}/translate | 已结束转写任务的原文字幕 | translate |

三个入口均返回 HTTP 202 和新任务对象。服务按入口指定 task_type，请求中不能填写。/api/v1/tasks 仅供 GET 查询列表。识别、可选的翻译、字幕生成在后台执行。调用方应保存返回的 `id`，订阅 SSE 或轮询任务，并按产物 ID 下载。

## 1. 准备地址与访问凭据

下面命令使用 Bash、curl 和 jq。把 API 改成从调用方可访问的地址。在服务器本机可用 127.0.0.1，其他机器需填写服务器地址。关闭鉴权时不需要密钥。启用鉴权后先将设置页的 API Key 放入客户端环境变量 HEADLESS_API_KEY，所有请求带同一个 Bearer 头。Web 密码用于浏览器登录。启用鉴权后 API Key 不可读写 /api/v1/admin/settings。

```bash
API=http://127.0.0.1:8787/api/v1
auth=()
if [[ -n "${HEADLESS_API_KEY:-}" ]]; then
  auth=(-H "Authorization: Bearer $HEADLESS_API_KEY")
fi
curl -fsS "${auth[@]}" "$API/status" | jq '{limits,active}'
curl -fsS "${auth[@]}" "$API/capabilities" | jq '{max_upload_mb,devices,pipelines,providers,translation_sources,translation_targets,translation_defaults}'
```

每次新提交先生成一个幂等键。网络超时后重发相同请求时，继续使用原键。若重新执行了生成键的命令，服务可能创建第二项任务。

## 2. 上传音频或带音轨的视频

请求格式为 multipart/form-data。只接受一个 file 文件和一个可选的 request 文本字段。request 的内容是 JSON 对象，省略时使用服务默认配置。不要添加其他表单字段。此入口不接受字幕。让 curl 自动生成 multipart 边界。

### 示例 A · 使用默认配置上传视频

```bash
key=$(openssl rand -hex 16)
result=$(curl --fail-with-body -sS "${auth[@]}" -H "Idempotency-Key: $key" \
  -F 'file=@./example.mp4' "$API/transcribe")
echo "$result" | jq '{id,status,stage,effective,request}'
id=$(jq -er '.id' <<<"$result")
```

### 示例 B · 同时提交音频与自定义选项

```bash
key=$(openssl rand -hex 16)
result=$(curl --fail-with-body -sS "${auth[@]}" -H "Idempotency-Key: $key" \
  -F 'file=@./sample.wav' \
  -F 'request={"priority":10,"client_id":"demo-02","output":{"format":"both"}}' \
  "$API/transcribe")
id=$(jq -er '.id' <<<"$result")
```

- 音频扩展名为 wav、mp3、flac、aac、m4a、m4b、ogg、opus、wma。
- 视频扩展名为 mp4、mkv、avi、mov、webm、ts、m4v、wmv、flv、m2ts、vob、mpg、mpeg。
- 文件必须通过 ffprobe 音轨检查。默认上限为 2048 MiB，另有 1 MiB 表单开销预算。可查询 GET /api/v1/capabilities 的 max_upload_mb。视频上传前先核对大小。
- 一次上传一个文件。原文件保留在客户端，服务端按任务保存上传副本。提交成功后不依赖客户端文件。

## 3. 传参对结果的影响

下方是 request 表单字段的内容。这个例子显式指定本机日语 CPU 配置，同时请求 SRT、VTT 并关闭引擎签名。与最小示例相比，它固定了引擎选择，后续更改服务默认值时这些显式参数仍优先。

```json
{
  "priority": 10,
  "client_id": "library-42",
  "engine": {
    "direct_to_english": false,
    "pipeline": "balanced", "language": "japanese", "device": "cpu",
    "model": "whisper-ja-1.5B-ct2", "compute_type": "int8",
    "sensitivity": "aggressive", "scene_detection_method": "semantic",
    "vad_version": "4.0", "vad_threshold": 0.15
  },
  "translation": {"enabled": false},
  "output": {"format": "both", "signature": false}
}
```

| 字段 | 省略时和显式设置的行为 |
|---|---|
| engine.direct_to_english | 仅接受 JSON 布尔值。默认 false 生成源语言字幕。true 请求识别引擎直接输出英文，产物仍叫 original，语言为 en，不额外保留源语言字幕。与同一请求的字幕翻译互斥。Qwen 仅支持 false。模型本身也需支持英译 |
| priority | 整数 -100 到 100，默认 0。数值大的先排，同优先级按排队时间、创建顺序。不会打断已运行任务 |
| tags | 可选字符串数组。标签保存在任务顶层，支持提交后编辑和精确筛选 |
| client_id | 最多 128 字符，可用来关联业务记录、搜索任务，允许重复，不承担去重或权限隔离 |
| engine | 省略时采用服务默认值。显式选项优先，然后是服务注入的默认值，剩余由上游处理。具体结果看 effective 和 effective.options |
| translation | 默认关闭。转写请求设 enabled=true 时保留原文并生成一份译文 |
| output.format | srt、vtt、both。默认配置 srt。引擎先生成 SRT，按需转换 VTT。both 是两种文件格式，语言由其他选项控制 |
| output.signature | 默认 true。false 传递 --no-signature 给上游，不会过滤一般字幕内容 |

### 引擎参数

`engine` 下直接放键值，例如 `{"pipeline":"fast","model":"large-v2","language":"japanese","compute_type":"int8"}`。不要嵌套 options 或发送任意 CLI 参数。以下模型组合以本机配置为例，其他部署应读取 capabilities。

| pipeline | 本机模型示例 | 参数范围 |
|---|---|---|
| balanced | whisper-ja-1.5B-ct2、large-v2、small、large-v3-turbo | 支持场景检测、VAD 版本、精度、模型刷新 |
| fast | large-v2、small | 支持场景检测、语音切分器、精度 |
| faster | large-v2、small | 支持语音切分器和精度，不接受场景检测参数 |
| fidelity | openai-small | 支持场景检测、切分器和刷新，默认 FireRedVAD 需要额外权重 |
| transformers | kotoba-v2.2 | 使用 hf_ 系列参数 |
| qwen | qwen3-asr-1.7B 已注册，本机未安装权重 | 使用 qwen_ 系列参数，默认 silero-v4.0 切分 |

- language 可用 japanese、korean、chinese、english。表示源语言。模型还必须支持该语言。默认流水线与语言组合优先使用管理员选定的默认模型。自动选择时，balanced 日语优先选配置的 japanese_model，其余组合未指定时选择首个可用且支持该语言的注册模型。传模型逻辑名称，不接受权重目录或下载地址。
- device 可为 cpu、cuda、auto。auto 在可见 CUDA 时优先 CUDA，本机只有 CPU。并发和线程在服务端配置，不能在单次请求中指定。本地实例最多 5 个 CPU 识别任务，每个配置 4 线程，翻译另设 2 个槽位。
- 前四条流水线可用 sensitivity（aggressive、balanced、conservative）、vad_threshold（0–1）和 speech_pad_ms（0–5000 整数毫秒）。较低阈值倾向接纳更多候选语音，也可能引入噪声。仅 balanced 支持 vad_version 字符串 "4.0"、"3.1"、"6.2"。balanced 日语默认阈值 0.15，切换该流水线下的日语模型仍会继承它。
- balanced、fast、fidelity 可用 scene_detection_method（semantic、silero、auditok），scene_clustering_threshold（0–2）要求 semantic。balanced、fidelity 支持 model_refresh_audio_minutes（0–1440）。
- fast、faster、fidelity 可用 speech_segmenter（none、silero、silero-v4.0、ten、firered-vad）及 max_group_duration（0.1–120）。选择 none 时不要传 VAD、填充和分组参数。
- balanced、fast、faster 的 compute_type 可用 auto、int8、int8_float32、float32、float16、int8_float16。CPU 禁止 float16、int8_float16。只有 balanced 自动补入本机的 cpu_compute_type。
- transformers 的 hf_scene 选择分场方式，hf_chunk_length 控制分块，hf_stride 是重叠步幅，必须满足两倍步幅小于分块长度，校验时长度缺省按 15。hf_batch_size、hf_beam_size、hf_temperature 控制批次和解码，hf_timestamps 可选 segment 或 word，hf_attn 可选 sdpa 或 eager。
- Qwen 可配置 qwen_dtype、qwen_attn、qwen_scene、qwen_segmenter、qwen_enhancer、qwen_sensitivity、qwen_vad_threshold、qwen_vad_padding、qwen_max_group_duration、qwen_batch_size、qwen_max_tokens、qwen_repetition_penalty、qwen_timestamp_mode 和 qwen_aligner。CPU 禁用 float16。whisperseg 需要本地缓存，非 vad_only 时间戳或指定对齐器需要 CrispASR，显式 vad_only 与对齐器冲突。

用下列命令获取每项的实际枚举、数字边界和缺失依赖。替换 balanced 即可查看其他流水线。available 只表示基础依赖和权重探测通过，额外切分器和对齐器仍需单独校验。

```bash
curl -fsS "${auth[@]}" "$API/capabilities" | jq '.pipelines.balanced'
```

### 字幕翻译

管理员配置默认服务后，普通调用无需查询或回传模型和服务配置。下面四条命令按需选用。追加翻译时将 source_id 设为已完成的转写任务 ID。

```bash
curl -fsS "${auth[@]}" -F 'file=@./example.mp4' "$API/transcribe"
curl -fsS "${auth[@]}" -F 'file=@./example.mp4' -F 'request={"translation":{"enabled":true}}' "$API/transcribe"
curl -fsS "${auth[@]}" -F 'file=@./example.srt' "$API/translate"
curl -fsS "${auth[@]}" -X POST "$API/tasks/$source_id/translate"
```

每个任务可选择一种翻译目标。GET /api/v1/capabilities 返回 translation_sources、translation_targets、translation_defaults 和 providers。translation_presets 是离线候选，实际可选服务和许可模型以 providers 为准。没有可用服务时，要求翻译的请求返回 422，整个任务不会入队。

#### 内置日中翻译

在 `providers` 中选择 `type=llama_cpp` 的服务。下例假设管理员使用 Web 预设 ID `llama_cpp`。此服务只支持 `japanese` → `chinese`，使用 CPU，逐条生成简体中文。配置成默认服务后，上面三个带翻译的示例均可直接使用。若必须使用本地翻译，显式指定该服务 ID，并确保管理员保留该 ID 的用途。

```bash
curl -fsS "${auth[@]}" -F 'file=@./example.srt' \
  -F 'request={"language":"japanese","translation":{"provider":"llama_cpp","model":"speed","target":"chinese"}}' "$API/translate"
```

`translation.model` 可省略，或选管理员已许可且校验通过的 `quality`（Hy-MT3 7B Q4_K_M）、`speed`（Hy-MT3 1.8B Q4_K_M）。本地翻译不接受非空的 tone、scene_threshold、max_batch_size、temperature、top_p、movie_title、names、plot。语言方向、档位或参数不受支持时返回 422，转写附带翻译也会在入队前检查。无自动降档或外部回退。

`effective.local_translation` 保存模型、摘要、线程、运行时及采样参数。看 `progress.translation` 中的 completed_lines、total_lines、restored_lines、retries 和 failed_line。后两项仅在重试或失败时出现。加载、首条、后续推理和导出用时分别记为 startup_seconds、first_line_seconds、warm_seconds 和 export_seconds。失败后重试可复用未过期的有效译文。带 partial 标记的产物仅包含通过校验的条目。

从 v0.15.0 起，内置翻译按服务器的 `limits.translation` 与其他供应商共用配额。同模型且推理参数一致的任务可并行，单任务不分片。切换配置期间可能有空闲名额。任务无需提交并发参数。

本地翻译的 `local_translation_stalled` 表示同一条字幕在无进展时限内未完成，`progress.translation.failed_line` 给出条目位置。总时限用尽仍返回 `timeout`。两者均可在保留期内重试原任务。`local_kana` 提示译文仍含假名字母，包括半角片假名。单独的间隔号、长音符和浊点不触发该警告。既有任务保留执行时的统计。

#### 其他供应商的参数

例如上传字幕时只想改成法语，可传 `request={"translation":{"target":"french"}}`。以下是转写附带翻译时覆盖多项默认值的示例，provider、model 需要替换为实际获准的名称。

```json
{
  "engine": {"language":"japanese"},
  "translation": {
    "enabled": true, "provider": "intranet", "model": "my-model",
    "target": "french", "tone": "standard",
    "movie_title": "示例", "names": "山田\n田中", "plot": "朋友重逢。",
    "scene_threshold": 60, "max_batch_size": 30,
    "temperature": 0.5, "top_p": 0.9
  },
  "output": {"format": "both"}
}
```

| translation 字段 | 行为 |
|---|---|
| enabled | 仅 /transcribe 接受，初始 false。独立翻译与追加翻译不能传此字段 |
| target | 默认由管理员指定，初始 chinese。源语言和目标语言必须不同 |
| provider、model | 各自独立可选。省略服务使用默认服务，省略模型使用选中服务的 default_model。指定模型须在该服务的 models 列表中。任务不能传入地址或密钥 |
| tone | standard（初始默认值）、contextual 或 pornify |
| movie_title、names、plot | 可选，最大长度分别为 512、4096、8192 字符。人名可换行。随任务记录保存，和字幕一起发送至所选供应商 |
| scene_threshold | 按字幕间隔划分场景，1–300 秒，初始 60 |
| max_batch_size | 每批最多 1–100 条，初始 30。上游可能按模型上下文容量进一步减小 |
| temperature、top_p | 分别为 0–2、0–1。省略或 null 使用服务默认值，默认值为空时由上游或供应商决定。实际支持取决于模型 |

任务参数优先于管理员默认值，提交时把解析后的选项写入任务 request。失败重试沿用这些值。切换默认服务只影响新任务。排队任务在翻译前会重新校验原服务。原服务不可用、类型或地址发生改变，或任务指定的模型不再获许可时，任务以 translation_config_changed 失败，不会自动切换供应商。限频、重试次数和密钥使用翻译开始时的配置，其他许可模型的增删和排序不影响任务。参数中的影片信息对能读取该任务的调用方可见。

支持的源语言为 japanese、korean、chinese、english。目标语言和文件名代码分别为 english/en、chinese/zh、indonesian/id、portuguese/pt、spanish/es、french/fr、italian/it、thai/th、korean/ko。

新产物的 language 使用两字母代码，名称为 `original.<语言>.<格式>` 或 `translation.<语言>.<格式>`。上述例子产生 original.ja.srt、original.ja.vtt、translation.fr.srt、translation.fr.vtt。原文先发布，随后释放识别槽并等待翻译。翻译失败时仍可下载已发布的原文，部分译文标记 partial。请使用返回的产物 ID 下载，已有任务的文件名不会改写。

## 4. 独立翻译与追加翻译

两种方式都会创建独立任务，只占翻译槽，只发布译文。共用上述 translation 参数，不能传 translation.enabled、engine 或 output.signature。允许同时指定 tags、priority、client_id 和 output.format。

上传字幕使用与音视频相同的表单结构。支持 UTF-8 编码的 .srt 和 .vtt，服务将时间轴和正文整理为内部 SRT，样式和定位信息不保证保留。language 是字幕源语言，省略时使用管理员配置的 translation.default_source，初始为 japanese。

```bash
result=$(curl -fsS "${auth[@]}" -F 'file=@./example.vtt' \
  -F 'request={"language":"chinese","translation":{"target":"korean"},"output":{"format":"both"}}' "$API/translate")
id=$(jq -er '.id' <<<"$result")
```

追加翻译时检查来源详情中的 can_translate。已结束的转写任务须保留原文，即使只发布了 VTT 也能使用内部 SRT。源语言自动取自原文，直接英译的结果按英语处理。请求体可省略，也可直接提交 JSON 对象。新任务记录 source_task_id，复制原文后独立运行。删除来源任务不影响副本，重试仍受副本保留期限限制。

```bash
source_id=替换为转写任务ID
result=$(curl -fsS "${auth[@]}" -H 'Content-Type: application/json' \
  -d '{"priority":5,"translation":{"target":"french","tone":"contextual"}}' "$API/tasks/$source_id/translate")
id=$(jq -er '.id' <<<"$result")
```

## 5. 重发、查询与下载

### 任务标签

三个创建入口都支持 tags。上传文件时放入 request JSON 字符串，追加翻译时放在 JSON 请求体中。上传时省略表示无标签。追加翻译省略时复制来源任务当时的标签，显式传数组可覆盖，传空数组表示不继承。新任务和来源任务可以独立编辑。标签会随任务重试保留，不参与调度，不发送给模型供应商。

```bash
result=$(curl -fsS "${auth[@]}" -F 'file=@./example.mp4' \
  -F 'request={"tags":["待校对","片单 A"]}' "$API/transcribe")
id=$(jq -er '.id' <<<"$result")
curl -fsS "${auth[@]}" -G --data-urlencode 'tag=待校对' "$API/tasks"
curl -fsS "${auth[@]}" -X PUT -H 'Content-Type: application/json' \
  -d '{"tags":["已校对","片单 A"],"expected_tags":["待校对","片单 A"]}' "$API/tasks/$id/tags"
```

每次最多传 32 项，每项去除首尾空白后为 1–64 个字符，不能包含中英文逗号或 ASCII 控制字符。区分大小写，重复项只保留第一次出现的位置。相同幂等键重发原请求返回任务当前标签，创建时显式提交的标签属于请求摘要的一部分。

- GET /tasks 和 GET /tasks/{id} 返回顶层 tags 数组。历史任务默认返回 []。标签可用 search 模糊搜索，tag 参数精确匹配一个标签，`?tag=` 只查无标签任务。可与其他筛选组合。
- GET /tags 返回全局统计，如 `{"untagged":1,"items":[{"name":"待校对","count":2}]}`。没有任务使用的标签会自动消失。
- PUT /tasks/{id}/tags 按数组整体替换标签。发送 `{"tags":[]}` 清空。可附带 expected_tags 校验编辑前的数组及顺序，标签已变化时返回 409。成功返回 id 和 tags。Web 登录会话和 API Key 都具有任务标签管理权限。

### 分阶段进度

GET /tasks 和 GET /tasks/{id} 的 progress 自 v0.6.0 起按阶段返回。优先使用 SSE，无法建立订阅时可每 3 秒轮询一次。下例为转写已结束、字幕翻译进行中的任务。

```json
{
  "percent": 50,
  "elapsed_seconds": 127,
  "eta_seconds": 12,
  "task_eta_seconds": 14,
  "estimated_completion_at": "2026-12-19T14:00:14+00:00",
  "transcription": {
    "percent": 100, "current_scene": 3, "total_scenes": 3,
    "processed_seconds": 48, "total_seconds": 48
  },
  "translation": {"percent": 50, "completed_lines": 15, "total_lines": 30}
}
```

- 只返回任务需要的阶段。percent 表示当前识别或翻译阶段的百分比，任务成功时为 100，其他无可靠比例的状态为 null。组合任务进入翻译时按翻译进度重新计数，转写结果保留在 transcription。判断任务是否成功应读取 status。
- current_scene 是正在处理的场景序号。优先按已处理的切片时长占全部切片时长的比例计算，时长以秒为单位，可能不含静音。切片不可读时按已处理场景数计算。Balanced、Fast、Fidelity、Transformers 会间歇报告场景，单场景可能直接从 0 跳到 100。Faster 和 Qwen 缺少可靠计数时只显示阶段。
- completed_lines 统计已得到非空译文的字幕条数，同一条重试不会重复计数。转写及翻译各阶段在产物校验和处理结束后才显示 100%。部分译文请检查 error 和 artifacts。
- elapsed_seconds 从本次尝试首次运行开始计算，包含转写完毕后等待翻译的时间。仅重试翻译时保留已完成的转写进度。`eta_seconds` 仅估算当前转写或翻译阶段，至少观测 5 秒并取得有效进展后才有值。根据最近五个区间与累计单位耗时加权平滑估算。
- `task_eta_seconds` 是当前任务剩余处理秒数，包含可估算的收尾和后续翻译，不含排队。`estimated_completion_at` 是据此推算的 UTC 时间（ISO 8601）。仅在运行中提供。排队、结束、估算过期或样本不足时两者为 `null`。含翻译的任务缺少字幕密度或翻译速度样本时，可能只有阶段估算。开始翻译后以实际字幕条数重新估算。
- 启动时参考最近 64 条成功任务中有进度记录的样本，按转写流水线、设备、模型、线程和语言等匹配，翻译按供应商、模型及语言方向匹配。优先选并发峰值相同的样本，取中位数。仅统计成功尝试的运行时间，任务清理后不再用于新预测。媒体时长来自上传时的音轨检查（`effective.media_seconds`），未知时为 `null`。取得场景总时长后，还可使用旧任务的场景时长与字幕密度校准。预测不额外发送文件或字幕。
- 列表和详情查询会扣除距上次采样的时间。长场景、供应商重试和并发变化会影响准确度，调用方应以任务状态判断是否完成。
- 普通进度采样最多每秒写入一次，阶段切换立即记录。/tasks/{id}/events 记录阶段变化，完整进度请读取任务列表或详情。升级前的历史任务可能缺少分阶段字段。

### 任务查询和重发

GET /tasks?task_type=translate&status=queued 可组合筛选。GET /status 中 counts 按状态计数，by_type 按任务类型计数，waiting、active、limits 分别表示各类槽位的等待数、占用数和上限，缺省计数为零。转写附带字幕翻译只算一项转写任务，等待翻译时 status 为 queued、stage 为 waiting_translation。

- Idempotency-Key 为可选请求头，长度 1–200。服务按校验后的请求对象计算摘要。摘要区分提交入口。上传时还包含文件内容和小写扩展名，追加翻译时包含来源任务 ID。同键同请求返回原任务，仍是 202，即使它已经完成或失败。不同参数可能导致 409，包括显式指定某些默认值。删除任务后键释放。
- 未传键时重复提交会创建新任务。不要用同一键给多个文件提交。失败后想再跑一次，应调用 retry 或使用新键提交修改后的请求。
- 客户端应检查 HTTP 状态码。400 可能是表单结构错误，401 为鉴权失败，403 为无管理权限或跨站写入，409 为冲突，413 为超限，415 表示没有使用 multipart/form-data，422 为参数、媒体或能力不满足，503 为存储或探测工具异常。错误信息在 detail，可能为字符串或数组。
- 下列示例复用前文的 id。轮询间隔可按需调整。最终检查 error、warnings 和 artifacts。成功也可能因没有有效语音而出现 empty 且无文件。progress.percent 为空表示缺少可信比例。stage_seconds 为当次执行已经结束的阶段累计时间。

```bash
while true; do
  task=$(curl -fsS "${auth[@]}" "$API/tasks/$id") || break
  jq '{status,stage,progress,error,warnings}' <<<"$task"
  case $(jq -r .status <<<"$task") in
    succeeded|failed|canceled) break ;;
  esac
  sleep 5
done
jq '{stage_seconds,attempts,artifacts}' <<<"$task"
jq -r '.artifacts[] | [.id,.name] | @tsv' <<<"$task" |
while IFS=$'\t' read -r artifact name; do
  curl -fsS "${auth[@]}" "$API/tasks/$id/artifacts/$artifact" -o "$id-$name"
done
```

只想获取索引时访问 GET /tasks/{id}/artifacts。POST /tasks/{id}/cancel 可取消排队或执行中的任务，整理产物期间不可取消。POST /tasks/{id}/retry 仅用于失败任务，沿用任务 ID 并增加 attempt。详情中 translation_retry 为 true 时仅重试翻译，否则需要输入仍可用。DELETE /tasks/{id} 清除终态任务、上传副本和产物。以上相对地址均以 /api/v1 为前缀。

### 队列与复用输入（v0.9.0）

- PATCH /tasks/{id}/queue 只调整等待中的任务，JSON 示例 `{"action":"priority","priority":20}`。front 置顶并设为 100，back 置尾并设为 -100，priority 调整为 -100 至 100。调整不会抢占已经运行的进程。pause / resume 切换 held，暂停时仍计入 queued，维护前请恢复或取消挂起任务。列表排序独立于调度顺序。
- POST /tasks/{id}/resubmit 从已结束任务复用保留的上传文件，支持 Idempotency-Key。无请求体时沿用原请求，传 JSON 时按原任务种类接受完整的转写或字幕翻译参数，省略的参数按当前服务配置解析。标签默认继承，传空数组清除。返回 202 和新任务，source_task_id 指向来源。上传目录须支持硬链接，原任务删除后新输入仍有效。统计目录占用时共享文件可能重复计数。
- GET /tasks 的 task_id、client_id 是精确筛选条件，可与其他筛选叠加。
- Web 界面支持一次选择同类文件或拖入任务列表，按顺序逐个上传。批量上传期间显示单文件进度，部分失败时仅重试失败项。表头边界支持拖动调整和双击适配当前页内容，右键表头选择显示列。多选后可批量增删标签。选中项的媒体时长仅合计已知部分。

### SSE 任务事件订阅（v0.13.0）

`GET /api/v1/events` 建立长连接，响应为 UTF-8 的 `text/event-stream`。沿用第 1 节的 API 和 auth 变量。可在提交任务前先打开一个终端观察全部任务，用 Ctrl+C 退出。

```bash
curl -fsSN "${auth[@]}" "$API/events"
```

已知任务 ID 时，下面的命令只接收该任务后续的进度和三种结束事件。任务可能在连接之前就已结束，收到 stream.ready 后请同时读取 `GET /tasks/{id}` 确认当前状态。

```bash
curl -fsSN "${auth[@]}" -G "$API/events" \
  --data-urlencode "task_id=$id" \
  --data-urlencode event=task.progress --data-urlencode event=task.succeeded \
  --data-urlencode event=task.failed --data-urlencode event=task.canceled
```

可组合 task_id、client_id、task_type（transcribe 或 translate）、tag 四个精确匹配条件。tag 留空表示无标签，标签变更同时匹配修改前后的标签。指定任务条件后不会收到服务级事件。重复 event 参数取并集，省略时订阅除 resources.sample 以外的所有类型。控制事件始终发送。筛选条件仅用于减少流量，不能隔离用户权限。

| 事件名 | 用途 | 断线补发 |
|---|---|---|
| task.created、task.started、task.stage_changed | 创建、每次尝试首次执行、后续阶段变化 | 支持 |
| task.updated、task.paused、task.resumed、task.retried | 标签、排队、其他状态变更、挂起、恢复和重试 | 支持 |
| transcription.completed、translation.completed | 完成对应阶段，组合任务可能仍有后续工作 | 支持 |
| task.succeeded、task.failed、task.canceled、task.deleted | 本次执行结束、任务删除 | 支持 |
| task.progress | 当前阶段的进度和 ETA，字段同任务 progress | 仅实时 |
| scheduler.changed、settings.changed、service.status | 调度模式、设置修订号、服务状态变化（不含资源样本，disk 仅含 blocked） | 仅实时 |
| resources.sample | 显式订阅后接收最新资源 sample | 仅实时 |
| stream.ready、stream.reset | 完成回放并进入实时订阅、需要重取快照 | 控制事件 |

每帧以空行结束。event 是事件名，data 为一行 JSON。以下为简化示例。

```text
id: 42
event: task.succeeded
data: {"event":"task.succeeded","event_id":"27f0a1","task_id":"d1","attempt":1,"status":"succeeded","stage":"completed"}

```

持久化事件携带 event_id、occurred_at（UTC）、task_id，通常还有 task_type、client_id、attempt、status、stage、tags、error 和 artifacts。删除任务会清除该任务的旧事件，删除通知只保留事件标识、类型、时间和任务 ID。事件不携带输入文件名、字幕正文、供应商配置或密钥。标签和 client_id 对所有有任务读取权限的订阅者可见。Webhook 与 SSE 中同一次业务事件共用 event_id，可用于去重。Webhook 管理页的投递记录 ID 只标识单个目标的一次投递记录。

#### 续订与状态同步

1. 首次连接省略游标，直接从当前位置开始。先建立订阅，收到 stream.ready 后请求列表或详情，缓存请求期间的事件并在快照返回后处理。浏览器同源 EventSource 自动携带会话 Cookie，使用 addEventListener 监听各个命名事件。外部程序使用 Authorization Bearer 头，禁止在 URL 中传密钥。
2. 保存已成功处理的 SSE `id`，它是全局递增的十进制游标，与 JSON 的 event_id 用途不同。重连时用同一组筛选条件发送 `Last-Event-ID` 请求头或 `?after=42`，请求头优先。浏览器原生重连自动携带游标。服务按顺序补发游标之后的匹配事件，再发送带当前游标的 stream.ready。实时样本没有独立 id，允许合并或跳过，恢复时通过 REST 获取最新值。
3. 游标超前、相距超过 1000 条全局记录、历史因过期或删除而不完整，或删除标记缺少筛选信息时，服务发送 stream.reset，附带 reason 和新 cursor。丢弃旧缓存，等待紧随其后的 stream.ready，重新获取快照后再保存新游标。更换过滤条件时也应重新建立快照。升级前的任务不会补建事件。
4. 推荐客户端按 3 秒间隔退避重连。约 15 秒无数据会收到注释心跳。401 时更新凭据，422 时检查事件名和游标，429 时等待连接名额，503 时可退回轮询。退出、会话过期、密钥轮换及开启鉴权后，已失效凭据对应的连接会关闭。单连接最多排队 128 条，持续消费过慢会断开。需要可靠离线通知时请同时考虑 Webhook。

在「服务设置 → 服务配置 → 调度与存储 → 事件订阅」修改 execution.sse_enabled（默认开启）、sse_max_connections（默认 100，范围 1–1000）和 sse_retention_days（默认 7 天，范围 1–90）。降低上限仅限制新连接。关闭订阅后保留事件记录和原有 REST 查询。反向代理应关闭该路由的响应缓冲和缓存，读取超时应大于心跳间隔。多标签页场景建议使用 HTTP/2 反向代理，减少浏览器同源连接数限制的影响。

### Webhook 通知（v0.10.0）

管理员在「服务设置 → Webhook」建立目标，或 GET /admin/webhooks 查看配置及最近 100 条投递，PUT /admin/webhooks 创建或更新，DELETE /admin/webhooks/{name} 移除。保存示例（secret 请换成独立随机值）：

```json
{"name":"library","url":"https://example.org/hooks/tasks","secret":"replace-with-a-random-secret","enabled":true,"automatic":false,"events":["task.succeeded","task.failed"]}
```

未配置时不发送。所有创建入口均可在请求参数中传 `"webhooks":["library"]`，省略时使用管理员标为 automatic 的已启用目标，空数组显式关闭。GET /capabilities 的 webhooks 只列出启用目标名及是否默认。任务创建时绑定目标，停用、删除或更换地址后不将旧任务发往其他地址。已发出的请求无法撤回。启用前请限制管理面板访问并确认接收方可信。

事件包括 task.started、transcription.completed、translation.completed、task.succeeded、task.failed、task.canceled。每次尝试开始时发送一次 started。组合任务转写完毕时已回到等待翻译队列。HTTP POST 内容示例：

```json
{"event_id":"e1","event":"task.succeeded","task_id":"t1","attempt":1,"status":"succeeded","stage":"completed","task_type":"transcribe","client_id":"clip1","tags":["demo"],"error":null,"artifacts":[]}
```

实际 artifacts 可包含字幕文件标识、格式、大小、语言等元数据。不会发送媒体、输入文件名、字幕正文、认证凭据或翻译上下文。接收方应验证 X-Webhook-Timestamp（Unix 秒）新鲜度，使用目标密钥的 UTF-8 字节计算 HMAC-SHA256，输入为时间戳、英文句点、未经重新序列化的 HTTP 原始请求体拼接的字节。将 `sha256=` 加小写十六进制摘要与 X-Webhook-Signature 作恒定时间比较。按 X-Webhook-ID（即 event_id）去重，按 attempt 区分重试。

任务变化与投递记录同事务持久化。返回 2xx 代表成功，其他状态或网络错误分别等待 10、60、300、1800 秒重试，不跟随重定向。可能重复或乱序，不影响任务结果。任务历史删除时同步移除该任务的投递记录及未发送通知。

### 历史统计与 ETA 校准（v0.11.0）

GET /api/v1/statistics?days=7&offset=480 按 UTC+8 的今天及之前 6 个自然日汇总已结束任务。days 可用 1 至 365，0 为全部保留历史。offset 是 UTC 偏移分钟数，默认 0。Web UI 采用浏览器当前偏移。

- 按任务结束日期归组，重试只统计最后一次尝试。counts、errors 统计状态和失败原因。failure_rate = 失败 /（成功 + 失败），不计已取消。mean_wait_seconds 是已开始过的任务在各阶段的累计排队时间均值。
- 速度仅统计成功且工作量已知的样本。media_seconds 是总媒体秒数，rtf 为转写运行秒数 / 媒体秒数，speed 为其倒数。throughput 将重叠的运行区间合并后再计算倍速。translated_lines 和 lines_per_minute 分别为翻译条数和每分钟翻译条数。groups 按流水线或翻译服务、模型、设备或目标语言、线程数和并发峰值分组。配置分组的并发峰值不代表全程并发。无速度样本时对应比值为空。
- 服务启动后逐个读取旧任务仍保留的媒体时长，缺失文件不会重传。历史记录删除后不再参与统计。
- 每阶段在进度 25% 至 80% 之间记录第一次有效实时预测。eta_errors 分别报告阶段与整项任务的样本量及平均绝对误差（秒）。整项任务扣除阶段间等待，同一组合任务可贡献两次估算。此前版本的任务无误差样本。
- 在最近 64 项成功任务中，匹配相同配置与并发峰值，至少 3 个有效样本才校准。以实际剩余时长与原始预测之比的中位数作系数，限制在 0.75 至 1.25。不会基于已校准数值重复放大修正。
