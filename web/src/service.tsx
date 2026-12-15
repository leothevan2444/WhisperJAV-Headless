import { useState } from "react";

type Dict = Record<string, any>;
const captions: Record<string, string> = {
  japanese: "日语",
  chinese: "中文",
  english: "英语",
  korean: "韩语",
  aggressive: "积极",
  conservative: "保守",
  standard: "标准",
  contextual: "结合语境",
  pornify: "强化成人表达",
  semantic: "语义",
  auto: "自动",
};
const types = [
  "deepseek",
  "openrouter",
  "gemini",
  "claude",
  "gpt",
  "glm",
  "groq",
  "ollama",
  "custom",
];
const remote = (kind: string) => kind === "custom" || kind === "ollama";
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
  settings: Dict;
  caps: Dict;
  authenticated: boolean;
  save: (body: Dict) => Promise<Dict>;
  dirty: (v: boolean) => void;
  busy: boolean;
};
export function ServiceEditor({
  settings,
  caps,
  authenticated,
  save,
  dirty,
  busy,
}: Props) {
  const [draft, setDraft] = useState<Dict>(),
    [group, tab] = useState("调度与存储"),
    [name, rename] = useState(""),
    [error, fail] = useState(""),
    [message, report] = useState("");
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
  const providers: Record<string, Dict> = tr.providers;
  const stale = draft && draft.revision !== settings.revision;
  function edit(change: (s: Dict) => void) {
    const next = structuredClone(current);
    change(next);
    setDraft(next);
    dirty(true);
    fail("");
    report("");
  }
  function reset() {
    setDraft(undefined);
    dirty(false);
    rename("");
    report("");
    fail("");
  }
  function numbers(section: string, labels: Record<string, string>) {
    return Object.entries(labels).map(([k, l]) => (
      <label key={k}>
        {l}
        <input
          type="number"
          required
          min={1}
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
  function add() {
    const key = name.trim();
    if (
      !key ||
      Object.hasOwn(providers, key) ||
      ["__proto__", "constructor", "prototype"].includes(key)
    ) {
      fail("请输入不重复的服务名称");
      return;
    }
    edit(
      (s) =>
        (s.translation.providers[key] = {
          type: "custom",
          enabled: false,
          models: [],
          endpoint: null,
          has_key: false,
        }),
    );
    rename("");
  }
  function update(key: string, patch: Dict) {
    edit((s) => {
      const t = s.translation,
        p = t.providers[key];
      Object.assign(p, patch);
      if (t.default_provider === key) {
        if (!p.enabled) t.default_provider = null;
        if (!p.enabled || !p.models.includes(t.default_model))
          t.default_model = null;
      }
    });
  }
  async function submit() {
    if (!draft || stale || busy || retentionError) return;
    fail("");
    report("");
    const body = structuredClone(draft);
    for (const [key, p] of Object.entries(body.translation.providers) as [
      string,
      Dict,
    ][]) {
      if (!p.models.length) {
        tab("中文翻译");
        fail(key + " 至少需要一个模型");
        return;
      }
      delete p.modelText;
      if (!p.api_key) delete p.api_key;
    }
    if (
      Object.keys(r).some((k) => r[k] < settings.retention[k]) &&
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
        {["调度与存储", "转写默认值", "中文翻译"].map((t) => (
          <button
            key={t}
            className={t === group ? "chosen" : ""}
            onClick={() => tab(t)}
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
              {numbers("storage", { max_upload_mb: "上传上限 (MiB)" })}
              <Choice
                label="日志级别"
                items={["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]}
                value={current.logging.level}
                set={(v) => edit((s) => (s.logging.level = v))}
              />
            </div>
            <p>降低并发不会中断正在运行的任务。线程数仅对新任务生效。</p>
            <h2>超时（秒）</h2>
            <div className="grid">
              {numbers("execution", {
                task_timeout_seconds: "识别超时",
                translation_timeout_seconds: "翻译超时",
                cancel_timeout_seconds: "取消等待",
              })}
            </div>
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
        {group === "中文翻译" && (
          <>
            <p>
              <label>
                <input
                  type="checkbox"
                  checked={tr.enabled}
                  onChange={(e) =>
                    edit((s) => (s.translation.enabled = e.target.checked))
                  }
                />{" "}
                允许任务使用中文翻译
              </label>
            </p>
            <p className="warn">
              只有任务明确请求翻译时才发送字幕。更换或停用供应商可能使等待中的翻译失败。
            </p>
            <div className="grid">
              <Choice
                label="默认翻译服务"
                value={tr.default_provider}
                blank="提交时指定"
                items={Object.keys(providers).filter(
                  (k) => providers[k].enabled,
                )}
                set={(v) =>
                  edit((s) => {
                    s.translation.default_provider = v || null;
                    s.translation.default_model = null;
                  })
                }
              />
              <Choice
                label="默认翻译模型"
                value={tr.default_model}
                blank="首个许可模型"
                items={providers[tr.default_provider]?.models || []}
                set={(v) =>
                  edit((s) => (s.translation.default_model = v || null))
                }
              />
              <Choice
                label="翻译风格"
                value={tr.tone}
                items={["standard", "contextual", "pornify"]}
                set={(v) => edit((s) => (s.translation.tone = v))}
              />
            </div>
            <h2>翻译供应商</h2>
            <div className="buttons">
              <input
                aria-label="新服务名称"
                placeholder="新服务名称"
                maxLength={100}
                value={name}
                onChange={(e) => rename(e.target.value)}
              />
              <button onClick={add}>添加服务</button>
            </div>
            {Object.entries(providers).map(([k, p]) => (
              <div className="provider" key={k}>
                <div className="buttons">
                  <b>{k}</b>
                  <label>
                    <input
                      type="checkbox"
                      checked={p.enabled}
                      onChange={(e) => update(k, { enabled: e.target.checked })}
                    />{" "}
                    启用此服务
                  </label>
                  <span className="spacer" />
                  <button
                    className="danger"
                    onClick={() => {
                      if (confirm("移除翻译服务 " + k + "？保存配置后生效。"))
                        edit((s) => {
                          const t = s.translation;
                          delete t.providers[k];
                          if (t.default_provider === k) {
                            t.default_provider = null;
                            t.default_model = null;
                          }
                        });
                    }}
                  >
                    移除
                  </button>
                </div>
                <div className="grid">
                  <Choice
                    label="供应商类型"
                    value={p.type}
                    items={types}
                    set={(v) =>
                      update(k, {
                        type: v,
                        endpoint: null,
                        has_key: false,
                        api_key: "",
                        clear_key: true,
                      })
                    }
                  />
                  {remote(p.type) && (
                    <label className="long">
                      服务地址
                      <input
                        type="url"
                        placeholder="http://host:port/v1"
                        value={p.endpoint || ""}
                        onChange={(e) =>
                          update(k, {
                            endpoint: e.target.value || null,
                            has_key: false,
                            api_key: "",
                            clear_key: true,
                          })
                        }
                      />
                    </label>
                  )}
                  <label className="long">
                    许可模型（逗号分隔）
                    <input
                      value={p.modelText ?? p.models.join(", ")}
                      onChange={(e) =>
                        update(k, {
                          models: splitModels(e.target.value),
                          modelText: e.target.value,
                        })
                      }
                    />
                  </label>
                  <label>
                    供应商密钥
                    <input
                      type="password"
                      autoComplete="new-password"
                      placeholder={
                        p.has_key && !p.clear_key
                          ? "已设置，留空保留"
                          : "未设置"
                      }
                      value={p.api_key || ""}
                      onChange={(e) =>
                        update(k, { api_key: e.target.value, clear_key: false })
                      }
                    />
                  </label>
                  {p.has_key && (
                    <label>
                      <input
                        type="checkbox"
                        checked={!!p.clear_key}
                        onChange={(e) =>
                          update(k, {
                            clear_key: e.target.checked,
                            api_key: "",
                          })
                        }
                      />{" "}
                      清除已保存密钥
                    </label>
                  )}
                </div>
              </div>
            ))}
            <p>
              更改类型或地址后需要重新填写密钥。Custom 和 Ollama
              可按服务要求留空。保存不会发起测试请求。
            </p>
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
