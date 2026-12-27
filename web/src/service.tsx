import { Providers, type ProviderAction } from "./providers";
import { languageNames, TranslationTuning } from "./translation";
import { useSettingsNotice } from "./useSettingsNotice";
import { useState, useRef } from "react";

type Dict = Record<string, any>;
const captions: Record<string, string> = {
  ...languageNames,
  aggressive: "积极",
  conservative: "保守",
  standard: "标准",
  contextual: "结合语境",
  pornify: "强化成人表达",
  semantic: "语义",
  auto: "自动",
};
const splitModels = (s: string) =>
  s
    .split(/[,，]/)
    .map((m) => m.trim())
    .filter(Boolean);

function Choice({
  label,
  value,
  items,
  set,
  blank,
}: {
  label: string;
  value: string | null;
  items: string[];
  set: (v: string) => void;
  blank?: string;
}) {
  return (
    <label>
      {label}
      <select value={value ?? ""} onChange={(e) => set(e.target.value)}>
        {blank && <option value="">{blank}</option>}
        {items.map((s) => (
          <option key={s} value={s}>
            {captions[s] || s}
          </option>
        ))}
      </select>
    </label>
  );
}

type Props = {
  providerAction: ProviderAction;
  active: boolean;
  settings: Dict;
  caps: Dict;
  authenticated: boolean;
  save: (body: Dict) => Promise<Dict>;
  dirty: (v: boolean) => void;
  busy: boolean;
};
export function ServiceEditor({
  providerAction,
  active,
  settings,
  caps,
  authenticated,
  save,
  dirty,
  busy,
}: Props) {
  const [draft, setDraft] = useState<Dict>(),
    [group, tab] = useState("调度与存储");
  const { message, error, clear, report, fail } = useSettingsNotice(active);
  const activeRef = useRef(false);
  activeRef.current = active && group === "字幕翻译";
  const current = draft ?? settings;
  const { defaults: d, translation: tr, execution: x, retention: r } = current;
  const minimumDays = Math.max(
    r.uploads_days,
    r.artifacts_days,
    r.logs_days,
    Math.ceil(r.failed_temp_hours / 24),
  );
  const retentionError = Object.values(r).some(
    (value) => !Number.isSafeInteger(value) || Number(value) < 1,
  )
    ? "调度与存储中的保留期限必须为正整数"
    : r.history_days < minimumDays
      ? `任务历史至少需保留 ${minimumDays} 天，不能短于其他保留期限`
      : "";
  const b = d.balanced;
  const stale = draft && draft.revision !== settings.revision;
  function edit(change: (s: Dict) => void) {
    const next = structuredClone(current);
    change(next);
    setDraft(next);
    dirty(true);
    clear();
  }
  function reset() {
    setDraft(undefined);
    dirty(false);

    clear();
  }
  function numbers(section: string, labels: Record<string, string>) {
    return Object.entries(labels).map(([k, l]) => (
      <label key={k}>
        {l}
        <input
          type="number"
          required
          min={["min_free_mb", "recovery_attempts"].includes(k) ? 0 : 1}
          max={
            (
              {
                sse_max_connections: 1000,
                sse_retention_days: 90,
                recovery_attempts: 10,
                sample_seconds: 60,
                idle_sample_seconds: 300,
                raw_hours: 168,
                minute_days: 365,
              } as Record<string, number>
            )[k]
          }
          step={1}
          value={current[section][k]}
          onChange={(e) =>
            edit(
              (s) =>
                (s[section][k] =
                  e.target.value === "" ? "" : Number(e.target.value)),
            )
          }
        />
      </label>
    ));
  }
  function models(pipeline: string, language: string) {
    return Object.entries(caps.pipelines[pipeline].models)
      .filter(
        ([, v]: [string, any]) => v.available && v.languages.includes(language),
      )
      .map(([k]) => k);
  }
  async function submit() {
    if (!draft || stale || busy || retentionError) return;
    clear();
    if (tr.default_source === tr.default_target) {
      tab("字幕翻译");
      fail("字幕默认源语言与默认目标语言必须不同");
      return;
    }
    const body = structuredClone(draft);
    body.translation.scene_threshold ??= 60;
    body.translation.max_batch_size ??= 30;
    for (const [key, p] of Object.entries(body.translation.providers) as [
      string,
      Dict,
    ][]) {
      p.default_model = p.default_model?.trim() || null;
      p.models = [
        ...new Set(
          [
            p.default_model,
            ...(p.modelText === undefined
              ? p.models
              : splitModels(p.modelText)),
          ].filter(Boolean),
        ),
      ];
      if (p.enabled && !p.default_model) {
        tab("字幕翻译");
        fail(key + " 至少需要一个模型");
        return;
      }
      delete p.modelText;
      if (!p.api_key) delete p.api_key;
    }
    if (
      (Object.keys(r).some((k) => r[k] < settings.retention[k]) ||
        x.sse_retention_days < settings.execution.sse_retention_days) &&
      !confirm("缩短保留期限可能在下次清理时永久删除已有文件或记录。确认保存？")
    )
      return;
    try {
      await save(body);
      reset();
      report("配置已保存并生效");
    } catch (e) {
      fail(String(e));
    }
  }
  return (
    <div className="editor">
      {!authenticated && (
        <p className="warn">未启用鉴权，所有可连接用户均可修改服务配置。</p>
      )}
      <div className="tabs">
        {["调度与存储", "转写默认值", "字幕翻译"].map((t) => (
          <button
            key={t}
            className={t === group ? "chosen" : ""}
            disabled={busy}
            onClick={() => {
              if (group !== t) clear();
              tab(t);
            }}
          >
            {t}
          </button>
        ))}
      </div>
      <fieldset disabled={busy}>
        {group === "调度与存储" && (
          <>
            <h2>执行资源</h2>
            <div className="grid">
              {numbers("execution", {
                max_cpu_tasks: "CPU 最大并发",
                cpu_threads_per_task: "每任务线程数",
                max_gpu_tasks: "GPU 最大并发",
                max_translation_tasks: "翻译最大并发",
              })}
              {numbers("storage", {
                max_upload_mb: "上传上限 (MiB)",
                min_free_mb: "数据盘保留 (MiB)",
              })}
              {numbers("execution", { recovery_attempts: "中断自动恢复次数" })}
              <Choice
                label="日志级别"
                items={["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]}
                value={current.logging.level}
                set={(v) => edit((s) => (s.logging.level = v))}
              />
            </div>
            <p>
              翻译最大并发由本地和外部服务共用。内置模型每路保留 4096
              个上下文令牌，增加并发会占用更多内存。调整槽位后，当前本地任务结束再重新加载模型。降低并发不会中断正在运行的任务。线程数仅对新任务生效。中断恢复
              0 表示关闭，最多 10 次，重新翻译可能重复计费。
            </p>
            <h2>事件订阅（SSE）</h2>
            <div className="grid">
              <Choice
                label="实时订阅"
                value={x.sse_enabled ? "开启" : "关闭"}
                items={["开启", "关闭"]}
                set={(v) =>
                  edit((s) => (s.execution.sse_enabled = v === "开启"))
                }
              />
              {numbers("execution", {
                sse_max_connections: "最大连接数",
                sse_retention_days: "事件保留（天）",
              })}
            </div>
            <p>
              每个管理面板使用一条连接。关闭后面板改为轮询，任务事件仍按期限保留。
            </p>
            <h2>资源监控</h2>
            <div className="grid">
              {numbers("execution", {
                sample_seconds: "运行采样间隔（秒）",
                idle_sample_seconds: "空闲采样间隔（秒）",
                raw_hours: "原始采样保留（小时）",
                minute_days: "分钟汇总保留（天）",
              })}
            </div>
            <p>任务资源汇总跟随任务历史保留。采样间隔越短，记录越多。</p>
            <h2>超时（秒）</h2>
            <div className="grid">
              {numbers("execution", {
                task_timeout_seconds: "识别超时",
                translation_timeout_seconds: "翻译总超时",
                local_translation_stall_seconds: "本地翻译无进展超时",
                cancel_timeout_seconds: "取消等待",
              })}
            </div>
            <p>
              翻译总超时限制每次翻译的总时长。本地翻译每完成一条字幕就重置无进展计时，加载模型和重试均计入。新设置从下一次执行生效。
            </p>
            <h2>保留期限</h2>
            <div className="grid">
              {numbers("retention", {
                uploads_days: "上传文件（天）",
                artifacts_days: "字幕产物（天）",
                logs_days: "执行日志（天）",
                history_days: "任务历史（天）",
                failed_temp_hours: "失败临时文件（小时）",
              })}
            </div>
            <p>
              删除任务历史会同时清理相关文件。任务历史的保留期限须覆盖其他各项。
            </p>
          </>
        )}
        {group === "转写默认值" && (
          <>
            <h2>新任务默认参数</h2>
            <div className="grid">
              <Choice
                label="默认流水线"
                value={d.pipeline}
                items={Object.keys(caps.pipelines).filter(
                  (k) => caps.pipelines[k].available || k === d.pipeline,
                )}
                set={(v) =>
                  edit((s) => {
                    s.defaults.pipeline = v;
                    s.defaults.model = null;
                  })
                }
              />
              <Choice
                label="默认源语言"
                items={caps.languages}
                value={d.language}
                set={(v) =>
                  edit((s) => {
                    s.defaults.language = v;
                    s.defaults.model = null;
                  })
                }
              />
              <Choice
                label="默认模型"
                blank="自动选择"
                items={models(d.pipeline, d.language)}
                value={d.model}
                set={(v) => edit((s) => (s.defaults.model = v || null))}
              />
              <Choice
                label="执行设备"
                items={["auto", ...caps.devices]}
                value={x.device}
                set={(v) => edit((s) => (s.execution.device = v))}
              />
              <Choice
                label="灵敏度"
                items={["aggressive", "balanced", "conservative"]}
                value={d.sensitivity}
                set={(v) => edit((s) => (s.defaults.sensitivity = v))}
              />
              <Choice
                label="默认字幕格式"
                items={caps.formats}
                value={d.output_format}
                set={(v) => edit((s) => (s.defaults.output_format = v))}
              />
            </div>
            {!models(d.pipeline, d.language).length && (
              <p className="error">当前流水线没有匹配该语言的可用模型。</p>
            )}
            <h2>Balanced 专用参数</h2>
            <div className="grid">
              <Choice
                label="日语候选模型"
                items={models("balanced", "japanese")}
                value={b.japanese_model}
                blank="自动选择"
                set={(v) =>
                  edit((s) => {
                    if (v) s.defaults.balanced.japanese_model = v;
                    else delete s.defaults.balanced.japanese_model;
                  })
                }
              />
              <Choice
                label="CPU 计算精度"
                items={["auto", "int8", "int8_float32", "float32"]}
                value={b.cpu_compute_type}
                blank="引擎默认"
                set={(v) =>
                  edit((s) => {
                    if (v) s.defaults.balanced.cpu_compute_type = v;
                    else delete s.defaults.balanced.cpu_compute_type;
                  })
                }
              />
              <Choice
                label="场景检测"
                items={
                  caps.pipelines.balanced.parameters.scene_detection_method
                }
                value={b.scene_detection_method}
                blank="引擎默认"
                set={(v) =>
                  edit((s) => {
                    const opts = s.defaults.balanced;
                    if (v) opts.scene_detection_method = v;
                    else delete opts.scene_detection_method;
                    if (v && v !== "semantic")
                      delete opts.scene_clustering_threshold;
                  })
                }
              />
              <Choice
                label="VAD 版本"
                items={caps.pipelines.balanced.parameters.vad_version}
                value={b.vad_version}
                blank="引擎默认"
                set={(v) =>
                  edit((s) => {
                    if (v) s.defaults.balanced.vad_version = v;
                    else delete s.defaults.balanced.vad_version;
                  })
                }
              />
              {Object.entries({
                vad_threshold: "日语 VAD 阈值",
                speech_pad_ms: "语音填充 (ms)",
                model_refresh_audio_minutes: "模型刷新（分钟）",
                scene_clustering_threshold: "场景聚类阈值",
              }).map(([k, title]) => {
                const rule = caps.pipelines.balanced.parameters[k];
                if (
                  k === "scene_clustering_threshold" &&
                  b.scene_detection_method &&
                  b.scene_detection_method !== "semantic"
                )
                  return null;
                return (
                  <label key={k}>
                    {title}
                    <input
                      type="number"
                      min={rule.min}
                      max={rule.max}
                      step={rule.type === "integer" ? 1 : "any"}
                      placeholder="引擎默认"
                      value={b[k] ?? ""}
                      onChange={(e) =>
                        edit((s) => {
                          if (e.target.value === "")
                            delete s.defaults.balanced[k];
                          else s.defaults.balanced[k] = Number(e.target.value);
                        })
                      }
                    />
                  </label>
                );
              })}
            </div>
            <p>
              默认模型仅匹配上方的流水线和语言。自动选择时，Balanced
              日语优先使用日语候选模型。单次提交的显式参数优先。
            </p>
          </>
        )}
        {group === "字幕翻译" && (
          <>
            <p className="warn">
              只有任务明确请求翻译时才发送字幕。切换默认服务只影响新任务。原服务不可用、类型或地址改变、所选模型不再获许可时，排队任务将停止翻译。
            </p>
            <div className="grid">
              <Choice
                label="字幕默认源语言"
                value={tr.default_source}
                items={caps.translation_sources}
                set={(v) => edit((s) => (s.translation.default_source = v))}
              />
              <Choice
                label="默认目标语言"
                value={tr.default_target}
                items={caps.translation_targets}
                set={(v) => edit((s) => (s.translation.default_target = v))}
              />
              {tr.providers[tr.default_provider]?.type !== "llama_cpp" && (
                <Choice
                  label="翻译风格"
                  value={tr.tone}
                  items={["standard", "contextual", "pornify"]}
                  set={(v) => edit((s) => (s.translation.tone = v))}
                />
              )}
            </div>
            {tr.providers[tr.default_provider]?.type !== "llama_cpp" && (
              <TranslationTuning
                values={tr}
                change={(key, value) =>
                  edit((s) => (s.translation[key] = value))
                }
              />
            )}
            <Providers
              tr={tr}
              caps={caps}
              presets={caps.translation_presets}
              change={(fn) => edit((s) => fn(s.translation))}
              dirty={!!draft}
              call={providerAction}
              fail={(msg) => {
                if (activeRef.current) fail(msg);
              }}
              report={(msg) => {
                if (activeRef.current) report(msg);
              }}
              clear={clear}
            />
          </>
        )}
      </fieldset>
      <div className="savebar">
        {retentionError && (
          <p role="alert" className="error">
            {retentionError}
          </p>
        )}
        {stale && <p className="warn">配置已在其他窗口更新，请重新加载。</p>}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {message && (
          <p role="status" className="good">
            {message}
          </p>
        )}
        <div className="buttons">
          <button
            disabled={!draft || busy || !!stale || !!retentionError}
            className="primary"
            onClick={submit}
          >
            {busy ? "保存中…" : "保存配置"}
          </button>
          <button disabled={!draft || busy} onClick={reset}>
            {stale ? "重新加载" : "撤销更改"}
          </button>
          {draft && <span>尚未保存</span>}
        </div>
      </div>
    </div>
  );
}
