import {
  ContextMenu,
  menuPosition,
  useColumnOrder,
  type MenuPosition,
} from "./table";
import { advance, withProgress, useTaskEvents } from "./events";
import { TagInput, parseTags, type TagIndex } from "./tags";
import { languageNames, TranslationTuning } from "./translation";
import { Icon } from "./icon";
import { ServiceEditor } from "./service";
import { AccessSettings, Login, useAccess } from "./access";
import React, { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
type Dict = Record<string, any>;
const labels: Dict = {
  transcribe: "转写",
  translate: "翻译",
  queued: "排队中",
  preparing: "准备中",
  running: "运行中",
  translating: "翻译中",
  finalizing: "整理中",
  canceling: "取消中",
  succeeded: "已完成",
  failed: "失败",
  canceled: "已取消",
  extracting: "提取音频",
  scene_detection: "检测场景",
  starting: "启动引擎",
  loading_model: "加载模型",
  transcribing: "识别语音",
  postprocessing: "字幕后处理",
  validating: "校验产物",
  completed: "处理完成",
  waiting_translation: "等待翻译",
  interrupted: "服务中断",
  native: "原文",
  ...languageNames,
  aggressive: "积极",
  conservative: "保守",
  semantic: "语义",
  sensitivity: "灵敏度",
  vad_threshold: "VAD 阈值",
  vad_version: "Silero 版本",
  compute_type: "计算精度",
  scene_detection_method: "场景检测",
  speech_pad_ms: "语音边缘填充 (ms)",
  model_refresh_audio_minutes: "模型刷新间隔 (分钟)",
  scene_clustering_threshold: "场景聚类阈值",
  empty: "没有有效字幕",
  suspect: "覆盖偏低，请复核",
  translation_incomplete: "部分字幕未翻译",
  local_translation_stalled:
    "本地翻译长时间没有完成新字幕，请检查 CPU 负载或调整无进展超时后重试",
  local_engine_unavailable: "本地推理启动失败，请检查引擎与内存",
  local_model_missing: "内置模型未挂载",
  local_model_invalid: "内置模型待校验或校验失败",
  local_checkpoint_invalid: "翻译断点不匹配，请重新提交",
  local_disk_full: "磁盘可用空间不足",
  local_input_too_long: "字幕条目超过模型上下文",
  invalid_output: "字幕格式或时间轴校验失败，请核对输入和产物",
  local_fresh_start: "无可用断点，已从头翻译",
  local_kana: "译文仍含假名，请复核",
  local_length: "部分译文长度异常，请复核",
  local_repeat: "部分译文重复，请复核",
  translation_failed: "翻译失败，请检查供应商配置",
  input_missing: "上传文件已清理或不可用，请重新提交",
  engine_failed: "引擎执行失败",
  bad_manifest: "没有可验证的引擎运行清单",
  missing_output: "未找到完整的原文字幕",
  conversion_failed: "格式转换失败",
  translation_missing: "翻译未生成有效字幕",
  translation_config_changed: "翻译配置已变更，请核对供应商",
  engine_config_changed: "识别环境已变更，请核对模型和设备",
  timeout: "执行超时",
  worker_error: "执行环境异常，请检查任务阶段与服务日志",
  standard: "标准",
  contextual: "结合语境",
  pornify: "强化成人表达",
  service_interrupted: "服务中断，可重新执行",
  nothing_to_translate: "没有可翻译内容",
};
const states = [
  "queued",
  "running",
  "canceling",
  "succeeded",
  "failed",
  "canceled",
];
const terminal = (t: Dict) =>
  ["failed", "canceled", "succeeded"].includes(t.status);
const when = (x: string) =>
  x ? new Date(x).toLocaleString("zh-CN", { hour12: false }) : "—";
const text = (x: string) => labels[x] ?? x;
async function api(path: string, init: RequestInit = {}, blob = false) {
  const r = await fetch("/api/v1/" + path, {
    ...init,
    headers: {
      ...init.headers,
    },
  });
  if (!r.ok) {
    if (r.status === 401) window.dispatchEvent(new Event("auth-required"));
    const d = await r.json().catch(() => ({}));
    throw Error(
      typeof d.detail === "string"
        ? d.detail
        : Array.isArray(d.detail)
          ? d.detail
              .map(
                (item: Dict) => item.loc.slice(1).join(".") + " · " + item.msg,
              )
              .join("，")
          : String(r.status),
    );
  }
  return blob ? r.blob() : r.json();
}
function Select({
  title,
  value,
  options,
  change,
  blank,
  display = text,
}: {
  display?: (v: string) => string;
  title: string;
  value: string;
  options: string[];
  change: (v: string) => void;
  blank?: string;
}) {
  return (
    <label>
      {title}
      <select value={value} onChange={(e) => change(e.target.value)}>
        {blank && <option value="">{blank}</option>}
        {options.map((v) => (
          <option key={v} value={v}>
            {display(v)}
          </option>
        ))}
      </select>
    </label>
  );
}
import { Resources, ResourceBadge, TaskResources } from "./resources";
import { Statistics } from "./statistics";
import { Webhooks } from "./webhooks";
import { uploads, upload, type UploadItem } from "./upload";
function Submit({
  reuse,
  dropped,
  tagIndex,
  source,
  caps,
  settings,
  done,
  pending,
}: {
  caps: Dict;
  settings: Dict;
  source?: Dict;
  reuse?: Dict;
  dropped?: File[];
  tagIndex: TagIndex;
  done: (id: string) => void;
  pending: (v: boolean) => void;
}) {
  const initial = reuse?.request,
    eff = reuse?.effective,
    tr0 = initial?.translation;
  const [batch, setBatch] = useState<UploadItem[]>(() =>
    uploads(dropped ?? []),
  );
  const [tagText, setTagText] = useState<string>(
    (reuse ?? source)?.tags.join(", ") ?? "",
  );
  const [subtitle, chooseSubtitle] = useState(
    !!source ||
      reuse?.task_type === "translate" ||
      !!dropped?.[0]?.name.match(/\.(vtt|srt)$/i),
  );
  const [mode, modeSet] = useState(eff?.pipeline ?? settings.defaults.pipeline),
    [lang, setLang] = useState(
      eff?.language ??
        (subtitle
          ? settings.translation.default_source
          : settings.defaults.language),
    ),
    [model, setModel] = useState(eff?.model ?? ""),
    [device, setDevice] = useState(eff?.device ?? settings.execution.device),
    [fmt, setFmt] = useState(
      initial?.output?.format ?? settings.defaults.output_format,
    ),
    [out, setOut] = useState(
      eff?.direct_to_english
        ? "直接转英文"
        : tr0?.enabled
          ? "原文 + 译文"
          : "原文",
    ),
    [provider, setProvider] = useState(
      tr0?.provider ??
        (caps.providers[settings.translation.default_provider]
          ? settings.translation.default_provider
          : ""),
    ),
    [tm, setTm] = useState(tr0?.model ?? ""),
    [target, setTarget] = useState(
      tr0?.target ?? settings.translation.default_target,
    ),
    [tuning, setTuning] = useState<Dict>(
      Object.fromEntries(
        ["scene_threshold", "max_batch_size", "temperature", "top_p"]
          .filter((k) => tr0?.[k] != null)
          .map((k) => [k, tr0[k]]),
      ),
    ),
    [tone, setTone] = useState(tr0?.tone ?? settings.translation.tone),
    [extra, setExtra] = useState<Dict>(eff?.options ?? {}),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState("");
  const idem = useRef(crypto.randomUUID?.() ?? Math.random().toString(36));
  const pipe = caps.pipelines[mode],
    models = Object.keys(pipe.models).filter(
      (k) =>
        pipe.models[k].available && pipe.models[k].languages.includes(lang),
    );
  const defaultModel =
    mode === settings.defaults.pipeline &&
    lang === settings.defaults.language &&
    settings.defaults.model
      ? settings.defaults.model
      : mode === "balanced" && lang === "japanese"
        ? settings.defaults.balanced.japanese_model || models[0] || "无"
        : models[0] || "无";
  const translating = subtitle || out === "原文 + 译文";
  const sourceLang = source
    ? source.effective.direct_to_english
      ? "english"
      : source.effective.language
    : lang;
  const builtin = caps.providers[provider]?.type === "llama_cpp";
  const profileLabel = (key: string) =>
    builtin && caps.local_translation[key]
      ? caps.local_translation[key].label +
        " · " +
        caps.local_translation[key].model_id
      : key;
  const targetLang = builtin ? "chinese" : target === sourceLang ? "" : target;
  async function send(ev: React.FormEvent<HTMLFormElement>) {
    ev.preventDefault();
    setBusy(true);
    pending(true);
    setErr("");
    const f = new FormData(ev.currentTarget);

    const opts: Dict = {};
    if (caps.webhooks?.length) opts.webhooks = f.getAll("webhooks");
    const tags = parseTags(tagText);
    if (
      source
        ? JSON.stringify(tags) !== JSON.stringify(source.tags)
        : reuse || tags.length > 0
    )
      opts.tags = tags;
    if (f.get("client_id")) opts.client_id = f.get("client_id");
    if (Number(f.get("priority"))) opts.priority = Number(f.get("priority"));
    const d = settings.defaults,
      t = settings.translation;
    if (subtitle) {
      if (!source && lang !== t.default_source) opts.language = lang;
    } else {
      const engine: Dict = { ...extra };
      if (mode !== d.pipeline) engine.pipeline = mode;
      if (lang !== d.language) engine.language = lang;
      if (device !== settings.execution.device) engine.device = device;
      if (model) engine.model = model;
      if (out === "直接转英文") engine.direct_to_english = true;
      if (Object.keys(engine).length) opts.engine = engine;
    }
    if (translating) {
      const tr: Dict = {};
      if (!subtitle) tr.enabled = true;
      if (builtin || provider !== t.default_provider) tr.provider = provider;
      if (tm) tr.model = tm;
      if (targetLang !== t.default_target) tr.target = targetLang;
      if (!builtin) {
        if (tone !== t.tone) tr.tone = tone;
        for (const [k, v] of Object.entries(tuning))
          if (v !== undefined && v !== t[k]) tr[k] = v;
        for (const k of ["movie_title", "names", "plot"])
          if (f.get(k)) tr[k] = f.get(k);
      }
      if (Object.keys(tr).length) opts.translation = tr;
    }
    const output: Dict = {};
    if (fmt !== d.output_format) output.format = fmt;
    if (!subtitle && !f.has("signature")) output.signature = false;
    if (Object.keys(output).length) opts.output = output;
    const payload = Object.keys(opts).length ? JSON.stringify(opts) : undefined;
    if (batch.length > 1) {
      const next = batch.map((item) => ({ ...item }));
      try {
        for (const item of next) {
          if (item.id) continue;
          item.error = undefined;
          try {
            item.id = await upload(
              item,
              subtitle ? "translate" : "transcribe",
              payload,
              (n) => {
                item.progress = n;
                setBatch([...next]);
              },
            );
          } catch (ex) {
            item.error = String(ex);
          }
          setBatch([...next]);
        }
        if (next.every((item) => item.id)) done(next[next.length - 1].id!);
        else setErr("部分文件未提交，重试只处理失败文件。");
      } finally {
        setBusy(false);
        pending(false);
      }
      return;
    }
    const form = new FormData();
    if (!source && !reuse) {
      form.set("file", batch[0]?.file ?? f.get("file")!);
      if (payload) form.set("request", payload);
    }
    const route = reuse
      ? "tasks/" + reuse.id + "/resubmit"
      : source
        ? "tasks/" + source.id + "/translate"
        : subtitle
          ? "translate"
          : "transcribe";
    try {
      const t = await api(route, {
        method: "POST",
        headers: {
          "Idempotency-Key": idem.current,
          ...((source || reuse) && { "Content-Type": "application/json" }),
        },
        body: reuse ? (payload ?? "{}") : source ? payload : form,
      });
      done(t.id);
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
      pending(false);
    }
  }
  return (
    <form
      className="submit"
      onSubmit={send}
      onChange={() =>
        (idem.current = crypto.randomUUID?.() ?? Math.random().toString(36))
      }
    >
      <fieldset disabled={busy} className="submitFields">
        {reuse ? (
          <p>
            复用「{reuse.input_name}」创建新任务。参数已按原任务填入，可修改。
          </p>
        ) : source ? (
          <p>
            使用「{source.input_name}」的原文字幕创建独立翻译任务。源语言为
            {text(
              source.effective.direct_to_english
                ? "english"
                : source.effective.language,
            )}
            。
          </p>
        ) : (
          <>
            <div className="tabs">
              {["音视频转写", "字幕翻译"].map((title, i) => (
                <button
                  type="button"
                  disabled={busy}
                  key={title}
                  className={subtitle === !!i ? "chosen" : ""}
                  onClick={() => {
                    if (subtitle === !!i) return;
                    setBatch([]);
                    chooseSubtitle(!!i);
                    setLang(
                      i
                        ? settings.translation.default_source
                        : settings.defaults.language,
                    );
                    setTarget(settings.translation.default_target);
                    setTuning({});
                    setOut("原文");
                    setExtra({});
                    setModel("");
                    setErr("");
                    idem.current =
                      crypto.randomUUID?.() ?? Math.random().toString(36);
                  }}
                >
                  {title}
                </button>
              ))}
            </div>
            <h2>{subtitle ? "上传 SRT 或 VTT 字幕" : "上传音频或视频"}</h2>
            <input
              key={String(subtitle)}
              aria-label={subtitle ? "字幕文件" : "音频或视频"}
              type="file"
              multiple
              required={!batch.length}
              name="file"
              accept={(subtitle
                ? caps.subtitle_extensions
                : [...caps.audio_extensions, ...caps.video_extensions]
              ).join(",")}
              onChange={(e) => {
                const el = e.currentTarget;
                setBatch(uploads(Array.from(el.files ?? [])));
                setErr("");
                el.setCustomValidity(
                  (el.files?.length === 1 ? el.files[0].size : 0) >
                    settings.storage.max_upload_mb * 1024 ** 2
                    ? "文件超过上传上限"
                    : "",
                );
              }}
            />
            <p>
              可多选，按顺序逐个上传，每个最大 {settings.storage.max_upload_mb}{" "}
              MiB。
              {subtitle ? "字幕须为 UTF-8 编码。" : "视频须包含音轨。"}
            </p>
          </>
        )}
        {batch.length > 0 && (
          <div className="uploadList">
            {batch.map((item) => (
              <div key={item.key}>
                {item.file.name} ·{" "}
                {item.id ? "已提交" : (item.error ?? item.progress + "%")}
              </div>
            ))}
          </div>
        )}
        <TagInput
          index={tagIndex}
          value={tagText}
          change={(v) => {
            setTagText(v);
            idem.current = crypto.randomUUID?.() ?? Math.random().toString(36);
          }}
        />
        <h2>{subtitle ? "翻译与输出" : "识别与输出"}</h2>
        <div className="grid defaults">
          {!subtitle && (
            <Select
              title="目标字幕"
              options={[
                "原文",
                ...(mode !== "qwen" ? ["直接转英文"] : []),
                "原文 + 译文",
              ]}
              value={out}
              change={setOut}
            />
          )}{" "}
          <Select
            title="字幕格式"
            options={caps.formats}
            value={fmt}
            change={setFmt}
          />
        </div>
        {!subtitle && (
          <details>
            <summary>
              自定义转写参数 · {mode} · {text(lang)} · {model || defaultModel} ·{" "}
              {device}
            </summary>
            <div className="grid">
              {" "}
              <Select
                title="流水线"
                options={Object.keys(caps.pipelines)}
                value={mode}
                change={(v) => {
                  modeSet(v);
                  setModel("");
                  setExtra({});
                  setOut("原文");
                }}
              />
              <Select
                title="源语言"
                options={caps.languages}
                value={lang}
                change={(v) => {
                  setLang(v);
                  setModel("");
                  setOut("原文");
                }}
              />
              <Select
                title="模型"
                options={models}
                value={model}
                change={setModel}
                blank={"默认 · " + defaultModel}
              />
              <Select
                title="设备"
                options={["auto", ...caps.devices]}
                value={device}
                change={setDevice}
              />
            </div>
          </details>
        )}{" "}
        {!subtitle && (!pipe.available || !models.length) && (
          <p className="error">
            当前组合不可用 · {pipe.missing.join("、") || "没有匹配语言的权重"}
          </p>
        )}
        {translating && (
          <>
            <p className="warn">
              {builtin
                ? sourceLang === "japanese"
                  ? "本机 CPU 翻译 · 日语 → 简体中文"
                  : "内置翻译仅支持日语，请修改源语言或选择其他翻译服务。"
                : "原文字幕及填写的上下文将发送至所选翻译服务。"}
              {!Object.keys(caps.providers).length &&
                "管理员尚未启用可用的翻译服务。"}
            </p>
            {!targetLang && (
              <p className="error">
                请展开自定义翻译参数，选择不同的目标语言。
              </p>
            )}
            <details>
              <summary>
                自定义翻译参数 · {text(sourceLang)} →{" "}
                {text(targetLang) || "请选择"} · {provider || "未配置"} ·{" "}
                {profileLabel(tm || caps.providers[provider]?.default_model)}{" "}
                {!builtin && text(tone)}
              </summary>
              <div className="grid">
                {subtitle && !source && (
                  <Select
                    title="字幕源语言"
                    options={caps.translation_sources}
                    value={lang}
                    change={setLang}
                  />
                )}
                <Select
                  title="目标语言"
                  options={
                    builtin
                      ? ["chinese"]
                      : caps.translation_targets.filter(
                          (v: string) => v !== sourceLang,
                        )
                  }
                  value={targetLang}
                  change={setTarget}
                  blank="请选择不同的目标语言"
                />
                <Select
                  title="翻译服务"
                  value={provider}
                  options={Object.keys(caps.providers)}
                  blank={provider ? undefined : "请选择"}
                  change={(v) => {
                    setProvider(v);
                    setTm("");
                  }}
                />
                <Select
                  title="翻译模型"
                  display={profileLabel}
                  value={tm}
                  options={caps.providers[provider]?.models || []}
                  blank={
                    "默认 · " +
                    profileLabel(
                      caps.providers[provider]?.default_model ?? "无",
                    )
                  }
                  change={setTm}
                />
                {!builtin && (
                  <Select
                    title="风格"
                    value={tone}
                    options={["standard", "contextual", "pornify"]}
                    change={setTone}
                  />
                )}
              </div>
            </details>
            {!builtin && (
              <>
                <details className="film-context">
                  <summary>上下文信息（可选）</summary>
                  <p>仅用于当前任务，随任务记录保存。</p>
                  <label>
                    影片标题
                    <input
                      name="movie_title"
                      defaultValue={tr0?.movie_title ?? ""}
                      maxLength={512}
                    />
                  </label>
                  <label>
                    人物名称
                    <textarea
                      name="names"
                      defaultValue={tr0?.names ?? ""}
                      rows={2}
                      maxLength={4096}
                    />
                  </label>
                  <label>
                    剧情简介
                    <textarea
                      name="plot"
                      defaultValue={tr0?.plot ?? ""}
                      rows={3}
                      maxLength={8192}
                    />
                  </label>
                </details>
                <TranslationTuning
                  values={tuning}
                  defaults={settings.translation}
                  change={(key, value) =>
                    setTuning({ ...tuning, [key]: value ?? undefined })
                  }
                />
              </>
            )}
          </>
        )}
        <details>
          <summary>高级参数</summary>
          {caps.webhooks?.length > 0 && (
            <>
              <p>Webhook 通知（发送任务标识、标签、状态和产物信息）</p>
              {caps.webhooks.map((h: Dict) => (
                <label key={h.name}>
                  <input
                    name="webhooks"
                    type="checkbox"
                    value={h.name}
                    defaultChecked={
                      initial?.webhooks?.includes(h.name) ?? h.automatic
                    }
                  />
                  {h.name}
                </label>
              ))}
            </>
          )}
          <div className="grid">
            <label>
              优先级
              <input
                type="number"
                name="priority"
                defaultValue={reuse?.priority ?? 0}
                min={-100}
                max={100}
              />
            </label>
            <label>
              客户端标识
              <input
                name="client_id"
                defaultValue={initial?.client_id ?? ""}
                maxLength={128}
              />
            </label>
            {!subtitle && (
              <>
                {Object.entries(pipe.parameters).map(
                  ([k, f]: [string, any]) => {
                    const set = (v: string) => {
                      let next = { ...extra };
                      if (!v) delete next[k];
                      else next[k] = Array.isArray(f) ? v : Number(v);
                      setExtra(next);
                    };
                    return Array.isArray(f) ? (
                      <Select
                        title={text(k)}
                        key={k}
                        value={extra[k] ?? ""}
                        options={f}
                        blank="默认"
                        change={set}
                      />
                    ) : (
                      <label key={k}>
                        {text(k)}
                        <input
                          placeholder="默认"
                          type="number"
                          min={f.min}
                          max={f.max}
                          step={f.type === "integer" ? 1 : "any"}
                          value={extra[k] ?? ""}
                          onChange={(e) => set(e.target.value)}
                        />
                      </label>
                    );
                  },
                )}
                <label>
                  <span>
                    <input
                      type="checkbox"
                      defaultChecked={initial?.output?.signature ?? true}
                      name="signature"
                    />{" "}
                    保留引擎签名
                  </span>
                </label>
              </>
            )}
          </div>
        </details>
      </fieldset>
      {err && <p className="error">{err}</p>}
      <button
        className="primary"
        disabled={
          busy ||
          (!subtitle && (!pipe.available || !models.length)) ||
          (translating &&
            (!targetLang ||
              !caps.providers[provider] ||
              (builtin &&
                (sourceLang !== "japanese" ||
                  !(tm || caps.providers[provider].default_model)))))
        }
      >
        {busy
          ? "正在提交…"
          : batch.some((i) => i.error)
            ? "重试失败文件"
            : "加入队列"}
      </button>
    </form>
  );
}
function Badge({ t }: { t: Dict }) {
  return <span className={"badge " + t.status}>{text(t.status)}</span>;
}
function languages(t: Dict) {
  const tr = t.request.translation;
  return (
    text(t.effective.language) +
    (t.task_type === "translate" || tr.enabled ? " → " + text(tr.target) : "")
  );
}
function duration(value?: number | null) {
  if (value == null) return "—";
  const seconds = Math.floor(value);
  return [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
}
function progress(t: Dict) {
  if (t.held) return "已暂停";
  const p = t.progress,
    asr = p.transcription ?? p,
    tr = p.translation;
  if (t.stage === "transcribing" && asr.total_scenes)
    return text(t.stage) + " · " + asr.current_scene + "/" + asr.total_scenes;
  if (t.stage === "translating" && tr?.total_lines)
    return text(t.stage) + " · " + tr.completed_lines + "/" + tr.total_lines;
  return text(t.stage);
}
function TaskProgress({ task: t }: { task: Dict }) {
  const p = t.progress;
  const phases: [string, Dict][] = [];
  if (p.transcription) phases.push(["转写", p.transcription]);
  if (p.translation) phases.push(["翻译", p.translation]);
  if (!phases.length)
    phases.push([t.task_type === "translate" ? "翻译" : "转写", p]);
  return (
    <div className="meters">
      {phases.map(([name, phase]) => {
        const percent = phase.percent ?? (t.status === "queued" ? 0 : null);
        const label = percent == null ? "—" : percent + "%";
        return (
          <span
            key={name}
            role="progressbar"
            aria-label={name}
            aria-valuenow={percent ?? undefined}
            aria-valuetext={percent == null ? "暂无进度" : label}
            className={percent === 100 ? "finished" : ""}
          >
            <i style={{ width: (percent ?? 0) + "%" }} />
            <span>
              {phases.length > 1 ? name + " " : ""}
              {label}
            </span>
          </span>
        );
      })}
    </div>
  );
}
function remaining(t: Dict) {
  const p = t.progress;
  if (p.task_eta_seconds != null) return duration(p.task_eta_seconds);
  if (t.status !== "running" || p.eta_seconds != null) return "—";
  if (
    [
      "preparing",
      "starting",
      "extracting",
      "scene_detection",
      "loading_model",
    ].includes(t.stage) ||
    (["transcribing", "translating"].includes(t.stage) &&
      !p.percent &&
      p.elapsed_seconds < 60)
  )
    return "计算中";
  return "—";
}
function metrics(t: Dict) {
  const p = t.progress;
  const a = p.transcription,
    tr = p.translation;
  return {
    已耗时: duration(p.elapsed_seconds),
    阶段预计剩余: p.eta_seconds == null ? "—" : "约 " + duration(p.eta_seconds),
    任务预计剩余:
      p.task_eta_seconds == null
        ? remaining(t)
        : "约 " + duration(p.task_eta_seconds),
    预计完成时间: when(p.estimated_completion_at),
    ...(a && { 转写进度: a.percent == null ? "—" : a.percent + "%" }),
    ...(a?.total_scenes && {
      场景序号: a.current_scene + " / " + a.total_scenes,
    }),
    ...(a?.total_seconds != null && {
      已处理场景时长:
        duration(a.processed_seconds) + " / " + duration(a.total_seconds),
    }),
    ...(tr && { 翻译进度: tr.percent == null ? "—" : tr.percent + "%" }),
    ...(tr?.total_lines && {
      已翻译字幕: tr.completed_lines + " / " + tr.total_lines + " 条",
    }),
  };
}
function Modal({
  title,
  close,
  busy,
  children,
}: {
  title: string;
  close: () => void;
  busy: boolean;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      aria-label={title}
      ref={ref}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <header>
        <b>{title}</b>
        <button aria-label="关闭窗口" disabled={busy} onClick={close}>
          <Icon name="close" />
        </button>
      </header>
      <div className="content">{children}</div>
    </dialog>
  );
}
function Options({
  save,
  dirty,
  busy,
  caps,
  settings,
  access,
}: {
  caps: Dict;
  settings: Dict;
  save: (s: Dict) => Promise<Dict>;
  dirty: (v: boolean) => void;
  busy: boolean;
  access: ReturnType<typeof useAccess>;
}) {
  const [tab, change] = useState("访问控制");
  return (
    <>
      <div className="tabs">
        {["访问控制", "ASR 引擎选项", "服务配置", "Webhook"].map((t) => (
          <button
            key={t}
            className={t === tab ? "chosen" : ""}
            disabled={busy}
            onClick={() => change(t)}
          >
            {t}
          </button>
        ))}
      </div>
      {tab === "访问控制" ? (
        <AccessSettings access={access.access!} refresh={access.refresh} />
      ) : tab === "ASR 引擎选项" ? (
        <div className="engines">
          <p>
            WhisperJAV {caps.version}　·　
            {caps.devices.join(" / ").toUpperCase()}　·　展开查看模型与参数
          </p>
          {Object.entries(caps.pipelines).map(([k, p]: [string, any]) => {
            const models = Object.entries<Dict>(p.models);
            const loaded = models.filter(([, m]) => m.available).length;
            const params = Object.entries<any>(p.parameters);
            return (
              <details key={k}>
                <summary>
                  <span className="engine-row">
                    <strong>
                      {k}
                      {k === settings.defaults.pipeline && <small>默认</small>}
                    </strong>
                    <span className="weight-count">
                      权重 {loaded}/{models.length}
                    </span>
                    <span className={p.available ? "good" : "warn"}>
                      {p.available ? "可用" : "缺少 " + p.missing.join("、")}
                    </span>
                  </span>
                </summary>
                <div className="model-row model-head">
                  <span>模型</span>
                  <span>支持语言</span>
                  <span>本地权重</span>
                </div>
                {models.map(([name, m]) => (
                  <div className="model-row" key={name}>
                    <b>{name}</b>
                    <span>{m.languages.map(text).join("、")}</span>
                    <span className={m.available ? "good" : "warn"}>
                      {m.available ? "已就绪" : "缺失"}
                    </span>
                  </div>
                ))}
                {!models.length && <p>尚未注册模型</p>}
                <details className="engine-options">
                  <summary>参数范围（{params.length}）与模型版本</summary>
                  {params.map(([key, value]) => (
                    <div className="option-row" key={key}>
                      <code>{key}</code>
                      <span>
                        {Array.isArray(value)
                          ? value.join(" / ")
                          : (value.type === "integer" ? "整数 " : "") +
                            value.min +
                            " – " +
                            value.max}
                      </span>
                    </div>
                  ))}
                  {models.length > 0 && <h2>注册版本</h2>}
                  {models.map(([name, m]) => (
                    <div className="option-row" key={name}>
                      <b>{name}</b>
                      <code>{m.version}</code>
                    </div>
                  ))}
                  <p>
                    基准测试记录　CPU {p.cpu_benchmark ? "已测" : "未测"}　CUDA{" "}
                    {p.cuda_benchmark ? "已测" : "未测"}
                  </p>
                </details>
              </details>
            );
          })}
        </div>
      ) : null}
      {tab === "Webhook" && <Webhooks api={api} />}
      <div hidden={tab !== "服务配置"}>
        <ServiceEditor
          active={tab === "服务配置"}
          providerAction={(action, body) =>
            api("admin/translation/" + action, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body),
            })
          }
          settings={settings}
          caps={caps}
          authenticated={access.access!.authenticated}
          save={save}
          dirty={dirty}
          busy={busy}
        />
      </div>
    </>
  );
}
const columns: Record<
  string,
  { title: string; cell: (t: Dict) => React.ReactNode }
> = {
  name: {
    title: "名称",
    cell: (t) => <td title={t.input_name}>{t.input_name}</td>,
  },
  task_type: { title: "类型", cell: (t) => <td>{text(t.task_type)}</td> },
  progress: {
    title: "进度",
    cell: (t) => (
      <td>
        <TaskProgress task={t} />
      </td>
    ),
  },
  status: {
    title: "状态",
    cell: (t) => (
      <td>
        <Badge t={t} />
        {(t.error || t.warnings.length > 0) && (
          <span
            className="warn"
            title={[t.error, ...t.warnings]
              .filter(Boolean)
              .map(text)
              .join("、")}
          >
            {" "}
            <Icon name="warning" />
          </span>
        )}
      </td>
    ),
  },
  stage: {
    title: "处理阶段",
    cell: (t) => <td title={progress(t)}>{progress(t)}</td>,
  },
  tags: {
    title: "标签",
    cell: (t) => (
      <td title={t.tags.join("、")} className="tagCell">
        {t.tags.length
          ? t.tags.map((v: string) => <span key={v}>{v}</span>)
          : "—"}
      </td>
    ),
  },
  elapsed: {
    title: "已耗时",
    cell: (t) => <td>{duration(t.progress.elapsed_seconds)}</td>,
  },
  eta: {
    title: "预计剩余",
    cell: (t) => (
      <td
        title={
          t.progress.estimated_completion_at
            ? "预计完成 " +
              when(t.progress.estimated_completion_at) +
              "（不含排队）"
            : t.progress.eta_seconds != null
              ? "当前阶段约剩 " +
                duration(t.progress.eta_seconds) +
                "，后续阶段暂无估算"
              : undefined
        }
      >
        {remaining(t)}
      </td>
    ),
  },
  pipeline: {
    title: "流水线",
    cell: (t) => <td>{t.effective.pipeline ?? "—"}</td>,
  },
  model: {
    title: "模型",
    cell: (t) => (
      <td title={t.effective.model ?? t.request.translation.model}>
        {t.effective.model ?? t.request.translation.model}
      </td>
    ),
  },
  language: {
    title: "语言",
    cell: (t) => <td title={languages(t)}>{languages(t)}</td>,
  },
  device: { title: "设备", cell: (t) => <td>{t.effective.device ?? "—"}</td> },
  priority: { title: "优先级", cell: (t) => <td>{t.priority}</td> },
  created_at: { title: "提交时间", cell: (t) => <td>{when(t.created_at)}</td> },
};
const defaultColumns = Object.keys(columns);
type Menu = MenuPosition &
  ({ type: "task"; id: string } | { type: "column"; key: string });
function Info({
  task: t,
  tab,
  download,
}: {
  task: Dict;
  tab: string;
  download: (a: Dict) => void;
}) {
  const e = t.effective,
    q = t.request;
  if (tab === "资源占用") return <TaskResources task={t} label={text} />;
  if (tab === "执行记录")
    return (
      <div className="history">
        <div>
          {Object.entries(t.stage_seconds).map(([s, v]) => (
            <span key={s}>
              {text(s)}　{String(v)} 秒
            </span>
          ))}
        </div>
        {t.attempts.map((a: Dict) => (
          <p key={a.attempt}>
            #{a.attempt}　{text(a.status)}　{when(a.started_at)} —{" "}
            {when(a.ended_at)}　{text(a.error)}
          </p>
        ))}
      </div>
    );
  if (tab === "生效参数" || tab === "提交内容")
    return <pre>{JSON.stringify(tab === "生效参数" ? e : q, null, 2)}</pre>;
  return (
    <>
      {t.error && <div className="error">{text(t.error)}</div>}
      {t.warnings.map((w: string) => (
        <div className="warn" key={w}>
          {text(w)}
        </div>
      ))}
      <div className="files">
        <b>字幕文件</b>
        {!t.artifacts.length
          ? "暂无可下载文件"
          : t.artifacts.map((a: Dict) => (
              <button key={a.id} onClick={() => download(a)}>
                <Icon name="download" />
                {a.partial ? "部分译文 · " : ""}
                {a.name} ({a.size} B)
              </button>
            ))}
      </div>
      <dl>
        {Object.entries({
          当前阶段: progress(t),
          ...metrics(t),
          "任务 ID": t.id,
          任务类型: text(t.task_type),
          ...(t.source_task_id && { "来源任务 ID": t.source_task_id }),
          标签: t.tags.join("、") || "—",
          客户端标识: q.client_id || "—",
          输入: t.input_name,
          语言: languages(t),
          执行次数: t.attempt,
          ...(t.task_type === "transcribe" && {
            引擎: e.pipeline + " / " + e.model,
            设备: e.device + " · " + e.threads + " 线程",
          }),
          ...(e.local_translation && {
            内置模型:
              e.local_translation.model_id +
              " · " +
              e.local_translation.threads +
              " 线程",
            恢复条数: t.progress.translation?.restored_lines ?? 0,
            ...(t.progress.translation?.failed_line && {
              失败条目: t.progress.translation.failed_line,
            }),
          }),
          ...(q.translation.provider && {
            翻译服务: q.translation.provider + " / " + q.translation.model,
          }),
          输出:
            (t.task_type === "translate"
              ? text(q.translation.target)
              : q.translation.enabled
                ? "原文 + " + text(q.translation.target)
                : e.direct_to_english
                  ? "直接转英文"
                  : "原文") +
            " · " +
            q.output.format,
          开始时间: when(t.started_at),
          结束时间: when(t.ended_at),
        }).map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{String(v)}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}
function App() {
  const access = useAccess();
  if (access.problem)
    return (
      <main className="login">
        {access.problem}
        <button onClick={access.refresh}>重试</button>
      </main>
    );
  if (!access.access) return <main>正在连接服务…</main>;
  if (access.access.enabled && !access.access.authenticated)
    return <Login refresh={access.refresh} />;
  return <Workspace access={access} />;
}
const modes: Record<string, string> = {
  normal: "正常调度",
  paused: "暂停调度",
  pause_asr: "暂停转写",
  pause_translation: "暂停翻译",
  maintenance: "维护模式",
};
function Scheduler({ status, reload }: { status: Dict; reload: () => void }) {
  const [error, fail] = useState(""),
    [busy, setBusy] = useState(false),
    [usage, setUsage] = useState<Dict>();
  const gib = (n: number) => (n / 1024 ** 3).toFixed(2) + " GiB";
  async function run(path: string, body?: Dict) {
    setBusy(true);
    fail("");
    try {
      const result = await api(
        "admin/" + path,
        body
          ? {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body),
            }
          : {},
      );
      if (result.usage) setUsage(result.usage);
      reload();
    } catch (e) {
      fail(String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="ops">
      <h2>
        {modes[status.scheduler]} ·{" "}
        {status.drained ? "队列已空" : "仍有未完成任务"}
      </h2>
      <p>
        暂停只阻止领取新阶段。维护模式拒收新任务，继续处理已有队列。重启后保留当前模式。
      </p>
      <div className="buttons">
        {Object.entries(modes).map(([mode, name]) => (
          <button
            key={mode}
            disabled={busy || mode === status.scheduler}
            onClick={() => run("scheduler", { mode })}
          >
            {mode === "normal" ? "恢复调度" : name}
          </button>
        ))}
      </div>
      <button
        className="danger"
        disabled={busy}
        onClick={() => {
          if (
            confirm(
              "暂停调度并取消正在执行的任务？正在校验或保存的任务将继续，已取消的进度将丢失。",
            )
          )
            run("scheduler", { mode: "paused", cancel_active: true });
        }}
      >
        暂停并停止运行任务
      </button>
      <h2>
        数据盘 ·{" "}
        {status.disk.blocked ? "空间不足" : "可用 " + gib(status.disk.free)} /{" "}
        {gib(status.disk.total)}
      </h2>
      <p>
        保留 {gib(status.disk.reserve)}
        ，低于阈值时停止接收和领取新任务。空间恢复后自动解除限制。
      </p>
      {usage && (
        <p>
          上传 {gib(usage.uploads)} · 任务目录 {gib(usage.tasks)} · 数据库{" "}
          {gib(usage.database)} · 模型缓存 {gib(usage.cache)}
        </p>
      )}
      <div className="buttons">
        <button disabled={busy} onClick={() => run("storage")}>
          统计目录占用
        </button>
        <button
          disabled={busy}
          onClick={() => {
            if (
              confirm(
                "按当前保留期限立即清理已过期的上传、临时文件、字幕和任务历史？此操作不可撤销。",
              )
            )
              run("storage/sweep", {});
          }}
        >
          清理过期数据
        </button>
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}
function Workspace({ access }: { access: ReturnType<typeof useAccess> }) {
  const [status, stats] = useState<Dict>(),
    [settings, configure] = useState<Dict>(),
    [caps, cap] = useState<Dict>(),
    [list, rows] = useState<Dict>({ items: [], total: 0 }),
    [ids, setIds] = useState<string[]>([]),
    [targets, setTargets] = useState<Dict[]>([]),
    [anchor, setAnchor] = useState(""),
    [detail, setDetail] = useState<Dict>(),
    [kind, setKind] = useState(""),
    [source, setSource] = useState<Dict>(),
    [filter, filterBy] = useState(""),
    [tagIndex, setTagIndex] = useState<TagIndex>({ items: [], untagged: 0 }),
    [tag, setTag] = useState<string | null>(null),
    [tagText, setTagText] = useState(""),
    [term, type] = useState(""),
    [search, query] = useState(""),
    [page, offset] = useState(0),
    [sort, order] = useState(() => {
      try {
        const k = localStorage.getItem("whisperjav.sort") || "";
        if (
          defaultColumns.includes(k) &&
          !["eta", "tags", "progress", "elapsed"].includes(k)
        )
          return k;
      } catch {}
      return "created_at";
    }),
    [desc, direction] = useState(() => {
      try {
        return localStorage.getItem("whisperjav.desc") !== "false";
      } catch {
        return true;
      }
    }),
    [tick, refresh] = useState(0),
    [tab, change] = useState("任务详情"),
    [modal, open] = useState(""),
    [busy, pending] = useState(false),
    [err, error] = useState(""),
    [failure, fail] = useState(""),
    [collapsed, collapse] = useState(false);
  useEffect(() => {
    try {
      localStorage.setItem("whisperjav.sort", sort);
      localStorage.setItem("whisperjav.desc", String(desc));
    } catch {}
  }, [sort, desc]);
  const [dropped, setDropped] = useState<File[]>([]);
  const [tagMode, setTagMode] = useState("添加");
  const [dirty, setDirty] = useState(false);
  async function saveSettings(body: Dict) {
    pending(true);
    try {
      const saved = await api("admin/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      configure(saved);
      reload();
      return saved;
    } finally {
      pending(false);
    }
  }
  const metadata = useRef({ revision: "", tags: "", at: 0 });
  const [visible, setVisible] = useState(!document.hidden);
  useEffect(() => {
    const changed = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, []);
  const size = 50;
  const reload = () => refresh((v) => v + 1);
  const id = ids[ids.length - 1] || "";
  const multi = ids.length > 1;
  const pageIds: string[] = list.items.map((row: Dict) => row.id);
  const selected: Dict[] = list.items.filter((row: Dict) =>
    ids.includes(row.id),
  );
  const task = detail?.id === id ? detail : undefined;
  const [listTick, refreshList] = useState(0);
  const connected = useTaskEvents(
    settings?.execution.sse_enabled === true,
    (changed) => {
      if (!changed.size || changed.has(id)) reload();
      else refreshList((v) => v + 1);
    },
    (data) => {
      if (data.event === "task.progress") {
        rows((prev) => ({
          ...prev,
          items: prev.items.map((t: Dict) => withProgress(t, data)),
        }));
        setDetail((prev) => withProgress(prev, data));
      } else if (data.event === "resources.sample") {
        stats((prev) => prev && { ...prev, resources: data.sample });
      } else if (data.event === "service.status") {
        const s = data.status;
        if (
          !status ||
          s.ready !== status.ready ||
          s.local_revision !== status.local_revision ||
          s.hooks_revision !== status.hooks_revision ||
          s.settings_revision !== status.settings_revision ||
          s.tag_revision !== status.tag_revision ||
          s.disk.blocked !== status.disk.blocked
        )
          refreshList((v) => v + 1);
        stats(
          (prev) =>
            prev && { ...prev, ...s, disk: { ...prev.disk, ...s.disk } },
        );
      }
    },
  );
  const running = Boolean(
    status?.counts.running || status?.waiting.translation,
  );
  useEffect(() => {
    if (!visible || !running) return;
    const timer = window.setInterval(() => {
      rows((prev) => ({ ...prev, items: prev.items.map(advance) }));
      setDetail(advance);
    }, 1000);
    return () => clearInterval(timer);
  }, [visible, running]);

  useEffect(() => {
    if (term === search) return;
    const timer = setTimeout(() => {
      query(term);
      offset(0);
      select("");
    }, 250);
    return () => clearTimeout(timer);
  }, [term, search]);
  useEffect(() => {
    let live = true,
      delay = 3000,
      timer: number;
    async function load() {
      try {
        const params = new URLSearchParams({
          limit: String(size),
          offset: String(page * size),
          search,
          sort,
          descending: String(desc),
          ...(tag !== null && { tag }),
          ...(kind && { task_type: kind }),
          ...(filter && { status: filter }),
        });
        const [s, l] = await Promise.all([
          api("status"),
          api("tasks?" + params),
        ]);
        if (!live) return;
        const key = [
          s.headless_version,
          s.local_revision,
          s.settings_revision,
          s.hooks_revision,
          s.ready,
        ].join(":");
        const stale =
          metadata.current.revision !== key ||
          Date.now() - metadata.current.at > 60000;
        const [c, a, tags] = await Promise.all([
          stale ? api("admin/settings") : null,
          stale ? api("capabilities") : null,
          stale || s.tag_revision !== metadata.current.tags
            ? api("tags")
            : null,
        ]);
        if (!live) return;
        stats(s);
        if (tags) {
          setTagIndex(tags);
          metadata.current.tags = s.tag_revision;
        }
        rows(l);
        if (c && a) {
          configure(c);
          cap(a);
          metadata.current.revision = key;
          metadata.current.at = Date.now();
        }
        delay = connected ? 60000 : s.drained ? 6000 : 3000;
        fail("");
        if (page && page * size >= l.total)
          offset(Math.max(0, Math.ceil(l.total / size) - 1));
        const visible = new Set(l.items.map((row: Dict) => row.id));
        setIds((prev) => prev.filter((key) => visible.has(key)));
        setAnchor((prev) => (visible.has(prev) ? prev : ""));
      } catch (ex) {
        if (live) fail(String(ex));
      }
      if (live) timer = window.setTimeout(load, visible ? delay : 45000);
    }
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [
    kind,
    tag,
    filter,
    search,
    page,
    sort,
    desc,
    tick,
    listTick,
    visible,
    connected,
  ]);
  useEffect(() => {
    if (!id) {
      setDetail(undefined);
      return;
    }
    let live = true,
      delay = 3000,
      timer: number;
    async function load() {
      try {
        const t = await api("tasks/" + id);
        if (live) {
          setDetail(t);
          delay =
            connected && (terminal(t) || tab !== "资源占用")
              ? 60000
              : terminal(t)
                ? 12000
                : 3000;
        }
      } catch (ex) {
        if (live) {
          error(String(ex));
          setDetail(undefined);
        }
      }
      if (live) timer = window.setTimeout(load, visible ? delay : 45000);
    }
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [id, tick, visible, connected, tab]);
  function show(name: string) {
    if (!name && modal === "服务设置") {
      metadata.current.at = 0;
      reload();
    }
    error("");
    setDropped([]);
    setSource(
      ["追加翻译", "编辑标签", "修改参数重新提交", "重新提交"].includes(name)
        ? task
        : undefined,
    );
    if (name === "编辑标签") {
      setTagMode("添加");
      setTagText(multi ? "" : task!.tags.join(", "));
    }
    setTargets(name ? selected : []);
    open(name);
  }
  function select(key: string) {
    setAnchor(key);
    setIds(key ? [key] : []);
  }
  function choose(key: string, ev?: React.MouseEvent | React.KeyboardEvent) {
    const additive = ev?.ctrlKey || ev?.metaKey;
    const start = pageIds.indexOf(anchor);
    if (ev?.shiftKey && start >= 0) {
      const end = pageIds.indexOf(key);
      const range = pageIds.slice(
        Math.min(start, end),
        Math.max(start, end) + 1,
      );
      // Keep the focused task last, including when extending upwards.
      const keys = new Set(additive ? [...ids, ...range] : range);
      keys.delete(key);
      setIds([...keys, key]);
    } else if (additive) {
      setAnchor(key);
      setIds(ids.includes(key) ? ids.filter((k) => k !== key) : [...ids, key]);
    } else select(key);
    error("");
    collapse(false);
  }
  function submitted(key: string) {
    show("");
    filterBy("");
    setTag(null);
    setKind("");
    type("");
    query("");
    offset(0);
    order("created_at");
    direction(true);
    choose(key);
    change("任务详情");
    reload();
  }
  function filterTag(name: string | null) {
    setTag(name);
    offset(0);
    select("");
    error("");
  }
  async function saveTags(e: React.FormEvent) {
    e.preventDefault();
    if (!source || busy) return;
    pending(true);
    error("");
    try {
      const batchTags = targets.length > 1;
      const tags = parseTags(tagText);
      const jobs = targets;
      const failed: Dict[] = [];
      let reason = "";
      for (const row of jobs) {
        try {
          const result = await api("tasks/" + row.id + "/tags", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              tags: !batchTags
                ? tags
                : tagMode === "添加"
                  ? [...new Set([...row.tags, ...tags])]
                  : row.tags.filter((name: string) => !tags.includes(name)),
              expected_tags: row.tags,
            }),
          });
          setDetail((prev) =>
            prev?.id === result.id ? { ...prev, tags: result.tags } : prev,
          );
        } catch (ex) {
          failed.push(row);
          reason = String(ex);
        }
      }
      if (failed.length)
        error(failed.length + " 项更新失败，请刷新后检查。" + reason);
      else show("");
      reload();
    } catch (ex) {
      error(String(ex));
    } finally {
      pending(false);
    }
  }
  async function action() {
    pending(true);
    error("");
    const remove = modal === "清理任务";
    const failures: Dict[] = [];
    const messages: string[] = [];
    const suffix = remove ? "" : modal === "取消任务" ? "/cancel" : "/retry";
    for (const target of targets) {
      try {
        await api("tasks/" + target.id + suffix, {
          method: remove ? "DELETE" : "POST",
        });
      } catch (ex) {
        failures.push(target);
        messages.push(target.input_name + "：" + String(ex));
      }
    }
    pending(false);
    if (failures.length) {
      setTargets(failures);
      error(messages.join("；"));
    } else {
      show("");
      setDetail(undefined);
      if (remove) select("");
    }
    reload();
  }
  async function download(a: Dict) {
    try {
      const blob = await api("tasks/" + id + "/artifacts/" + a.id, {}, true);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = id + "-" + a.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (ex) {
      error(String(ex));
    }
  }
  const counts = status?.counts || {},
    total = states.reduce((n, s) => n + (counts[s] || 0), 0);
  const retry = task?.translation_retry ? "重试翻译" : "重新执行";
  const layout = useColumnOrder(defaultColumns);
  const [menu, setMenu] = useState<Menu>();
  const closeMenu = React.useCallback(() => setMenu(undefined), []);
  async function copyValue(value: string) {
    try {
      await navigator.clipboard.writeText(value);
    } catch {
      prompt("请复制以下内容", value);
    }
  }
  async function adjust(action: string) {
    const value =
      action === "priority"
        ? prompt("新优先级（-100 至 100）", String(task?.priority ?? 0))
        : "";
    if (value === null) return;
    if (
      action === "priority" &&
      (!/^-?\d+$/.test(value) || Math.abs(Number(value)) > 100)
    ) {
      error("优先级必须是 -100 到 100 的整数");
      return;
    }
    const failures = [];
    for (const row of selected)
      try {
        await api("tasks/" + row.id + "/queue", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            action,
            priority: value ? Number(value) : undefined,
          }),
        });
      } catch (e) {
        failures.push(row.input_name + "：" + String(e));
      }
    error(failures.join("；"));
    reload();
  }
  async function cloneTask() {
    if (!source) return;
    pending(true);
    try {
      const result = await api("tasks/" + source.id + "/resubmit", {
        method: "POST",
      });
      submitted(result.id);
    } catch (e) {
      error(String(e));
    } finally {
      pending(false);
    }
  }
  function taskActions(inMenu: boolean) {
    return (
      <>
        {" "}
        <button
          role={inMenu ? "menuitem" : undefined}
          disabled={multi || !task?.can_translate}
          title="选中有可用原文字幕的已结束转写任务"
          onClick={() => show("追加翻译")}
        >
          <Icon name="translate" />
          追加翻译
        </button>
        <button
          role={inMenu ? "menuitem" : undefined}
          disabled={!task}
          onClick={() => show("编辑标签")}
        >
          <Icon name="tags" />
          编辑标签
        </button>
        {inMenu ? <hr /> : <i />}
        <button
          role={inMenu ? "menuitem" : undefined}
          disabled={
            !task ||
            selected.length !== ids.length ||
            selected.some(
              (row) =>
                terminal(row) ||
                row.status === "canceling" ||
                ["validating", "finalizing"].includes(row.stage),
            )
          }
          onClick={() => show("取消任务")}
        >
          <Icon name="stop" />
          取消任务
        </button>
        <button
          role={inMenu ? "menuitem" : undefined}
          disabled={
            multi ||
            task?.status !== "failed" ||
            (!task.input_available && !task.translation_retry)
          }
          onClick={() => show(retry)}
        >
          <Icon name="retry" />
          {retry}
        </button>
        <button
          role={inMenu ? "menuitem" : undefined}
          disabled={
            !task || selected.length !== ids.length || !selected.every(terminal)
          }
          onClick={() => show("清理任务")}
        >
          <Icon name="trash" />
          清理任务
        </button>
      </>
    );
  }
  function rowMenu(
    e: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>,
    key: string,
  ) {
    if (ids.includes(key)) setIds([...ids.filter((k) => k !== key), key]);
    else select(key);
    error("");
    setMenu({ ...menuPosition(e), type: "task", id: key });
  }
  function columnMenu(
    e: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>,
    key: string,
  ) {
    setMenu({ ...menuPosition(e), type: "column", key });
  }
  function contextMenu() {
    if (!menu) return null;
    if (menu.type === "column") {
      const i = layout.order.indexOf(menu.key);
      return (
        <ContextMenu label="列设置" position={menu} close={closeMenu}>
          <button
            role="menuitem"
            disabled={i === 0}
            onClick={() => layout.move(menu.key, i - 1)}
          >
            向左移动一列
          </button>
          <button
            role="menuitem"
            disabled={i === layout.order.length - 1}
            onClick={() => layout.move(menu.key, i + 1)}
          >
            向右移动一列
          </button>
          <hr />
          <button role="menuitem" onClick={() => show("显示列")}>
            选择显示列
          </button>
          <button role="menuitem" onClick={layout.reset}>
            恢复默认列顺序
          </button>
        </ContextMenu>
      );
    }
    if (menu.id !== id) return null;
    return (
      <ContextMenu label="任务操作" position={menu} close={closeMenu}>
        {multi ? (
          <div className="selectionCount">已选 {ids.length} 项</div>
        ) : (
          <>
            <button
              role="menuitem"
              onClick={() => {
                change("任务详情");
                collapse(false);
              }}
            >
              <Icon name="list" />
              任务详情
            </button>
            {task?.artifacts.map((a: Dict) => (
              <button key={a.id} role="menuitem" onClick={() => download(a)}>
                <Icon name="download" />
                下载{a.partial ? "部分译文 " : " "}
                {a.name}
              </button>
            ))}
            <hr />
          </>
        )}
        {selected.length > 0 &&
          selected.every((t) => t.status === "queued") && (
            <>
              {Object.entries({
                front: "移至队首",
                back: "移至队尾",
                priority: "修改优先级",
                pause: "暂停任务",
                resume: "恢复任务",
              }).map(([k, label]) => (
                <button role="menuitem" key={k} onClick={() => adjust(k)}>
                  {label}
                </button>
              ))}
              <hr />
            </>
          )}
        {!multi && task && (
          <>
            {terminal(task) &&
              task.input_available &&
              ["重新提交", "修改参数重新提交"].map((label) => (
                <button role="menuitem" key={label} onClick={() => show(label)}>
                  {label}
                </button>
              ))}
            <button role="menuitem" onClick={() => copyValue(task.id)}>
              复制任务 ID
            </button>
            <button
              role="menuitem"
              onClick={() =>
                copyValue(
                  JSON.stringify({ ...task.request, tags: task.tags }, null, 2),
                )
              }
            >
              复制任务参数
            </button>
          </>
        )}
        {taskActions(true)}
      </ContextMenu>
    );
  }
  const online = status?.ready && !failure;
  return (
    <main className="workspace">
      <header>
        <strong>
          <img
            className="logo"
            alt=""
            src={new URL("./logo.svg", import.meta.url).href}
          />
          <span>
            WhisperJAV{" "}
            <small>
              Headless
              {status?.headless_version && ` v${status.headless_version}`}
            </small>
          </span>
        </strong>
        <span className="spacer" />
        <a href="/docs" target="_blank" rel="noreferrer">
          <Icon name="book" />
          API 文档
        </a>
        <button disabled={!caps} onClick={() => show("服务设置")}>
          <Icon name="settings" />
          服务设置
        </button>
        {access.access?.enabled && (
          <button onClick={access.logout}>
            <Icon name="logout" />
            退出
          </button>
        )}
      </header>
      <nav>
        <button
          className="primary"
          disabled={!caps}
          onClick={() => show("提交任务")}
        >
          <Icon name="plus" />
          提交任务
        </button>
        {taskActions(false)}
        <button disabled={!status} onClick={() => show("性能统计")}>
          <Icon name="signal" />
          性能统计
        </button>
        <button disabled={!status} onClick={() => show("调度管理")}>
          <Icon name="settings" />
          调度管理
        </button>
        <i />
        <button
          onClick={() => {
            error("");
            metadata.current.at = 0;
            reload();
          }}
        >
          <Icon name="refresh" />
          刷新
        </button>
        <span className="spacer" />
        <label className="find">
          <Icon name="search" />
          <input
            type="search"

            placeholder="名称、标签、ID 或客户端标识"
            aria-label="搜索任务"
            value={term}
            maxLength={256}
            onChange={(e) => type(e.target.value)}
          />
        </label>
      </nav>
      {(failure || (!modal && err)) && (
        <div role="alert" className="error">
          {failure || err}
        </div>
      )}
      <div className="layout">
        <aside>
          <h2>任务类型</h2>
          {["", "transcribe", "translate"].map((k) => (
            <button
              key={k}
              className={kind === k ? "chosen" : ""}
              aria-pressed={kind === k}
              onClick={() => {
                setKind(k);
                offset(0);
                select("");
                error("");
              }}
            >
              <Icon
                name={
                  k === "transcribe"
                    ? "transcribe"
                    : k === "translate"
                      ? "translate"
                      : "list"
                }
              />
              {k ? text(k) + "任务" : "全部任务"}
              <span className="spacer" />
              <small>{k ? status?.by_type[k] || 0 : total}</small>
            </button>
          ))}
          <h2>任务状态</h2>
          {["", ...states].map((s) => (
            <button
              key={s}
              className={filter === s ? "chosen" : ""}
              aria-pressed={filter === s}
              onClick={() => {
                filterBy(s);
                offset(0);
                select("");
                error("");
              }}
            >
              {s ? <span className={"dot " + s} /> : <Icon name="signal" />}
              {s ? text(s) : "全部状态"}
              <span className="spacer" />
              <small>{s ? counts[s] || 0 : total}</small>
            </button>
          ))}
          <h2>标签</h2>
          {[
            { name: null, count: total },
            { name: "", count: tagIndex.untagged },
            ...tagIndex.items,
            ...(tag && !tagIndex.items.some((item) => item.name === tag)
              ? [{ name: tag, count: 0 }]
              : []),
          ].map(({ name, count }) => (
            <button
              key={JSON.stringify(name)}
              className={tag === name ? "chosen" : ""}
              aria-pressed={tag === name}
              onClick={() => filterTag(name)}
            >
              <Icon name="tags" />
              <span className="tagName" title={name ?? undefined}>
                {name === null ? "全部标签" : name || "无标签"}
              </span>
              <span className="spacer" />
              <small>{count}</small>
            </button>
          ))}
        </aside>
        <div className="pane">
          <div
            className="tableScroll"
            onDragOver={(e) => {
              if (e.dataTransfer.types.includes("Files")) e.preventDefault();
            }}
            onDrop={(e) => {
              if (!e.dataTransfer.files.length) return;
              e.preventDefault();
              if (caps) {
                show("提交任务");
                setDropped(Array.from(e.dataTransfer.files));
              }
            }}
          >
            <table aria-label="任务列表" style={{ minWidth: layout.width }}>
              <thead>
                <tr>
                  {layout.order.map((k) => {
                    const title = columns[k].title;
                    const sortable = ![
                      "tags",
                      "progress",
                      "elapsed",
                      "eta",
                    ].includes(k);
                    return (
                      <th
                        key={k}
                        data-column={k}
                        {...layout.header(k)}
                        className={sortable ? undefined : "metric"}
                        tabIndex={sortable ? -1 : 0}
                        aria-haspopup="menu"
                        onContextMenu={(e) => columnMenu(e, k)}
                        onKeyDown={(e) => {
                          if (
                            e.key === "ContextMenu" ||
                            (e.shiftKey && e.key === "F10")
                          )
                            columnMenu(e, k);
                        }}
                        aria-sort={
                          sortable
                            ? sort === k
                              ? desc
                                ? "descending"
                                : "ascending"
                              : "none"
                            : undefined
                        }
                      >
                        {layout.handle(k)}
                        {sortable ? (
                          <button
                            onClick={() => {
                              order(k);
                              direction(k === sort ? !desc : false);
                              offset(0);
                              select("");
                            }}
                          >
                            {title}
                            {sort === k && <Icon name={desc ? "down" : "up"} />}
                          </button>
                        ) : (
                          title
                        )}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody
                onKeyDown={(ev) => {
                  if (ev.key === "Escape") select("");
                  if (
                    (ev.ctrlKey || ev.metaKey) &&
                    ev.key.toLowerCase() === "a"
                  ) {
                    ev.preventDefault();
                    setIds(pageIds);
                    setAnchor(pageIds[0]);
                  }
                }}
              >
                {list.items.map((t: Dict) => (
                  <tr
                    key={t.id}
                    aria-selected={ids.includes(t.id)}
                    tabIndex={0}
                    aria-haspopup="menu"
                    onContextMenu={(e) => rowMenu(e, t.id)}
                    onClick={(ev) => choose(t.id, ev)}
                    onKeyDown={(ev) => {
                      if (
                        ev.key === "ContextMenu" ||
                        (ev.shiftKey && ev.key === "F10")
                      ) {
                        rowMenu(ev, t.id);
                        return;
                      }
                      if (ev.key === "Enter" || ev.key === " ") {
                        ev.preventDefault();
                        choose(t.id, ev);
                      }
                      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
                        ev.preventDefault();
                        const next =
                          ev.key === "ArrowDown"
                            ? ev.currentTarget.nextElementSibling
                            : ev.currentTarget.previousElementSibling;
                        if (next instanceof HTMLElement) {
                          next.focus();
                          choose(
                            pageIds[
                              ev.currentTarget.sectionRowIndex +
                                (ev.key === "ArrowDown" ? 1 : -1)
                            ],
                            ev,
                          );
                        }
                      }
                    }}
                  >
                    {layout.order.map((k) => (
                      <React.Fragment key={k}>
                        {columns[k].cell(t)}
                      </React.Fragment>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {!list.items.length && (
              <div className="empty">
                {!status ? (
                  "正在读取任务…"
                ) : filter || kind || search || tag !== null ? (
                  "没有匹配的任务"
                ) : (
                  <>
                    暂无任务，点击{" "}
                    <button disabled={!caps} onClick={() => show("提交任务")}>
                      提交任务
                    </button>{" "}
                    添加音频或视频
                  </>
                )}
              </div>
            )}
          </div>
          <div className="pager">
            共 {list.total} 项{" "}
            {ids.length > 0 && (
              <span aria-live="polite">
                已选 {ids.length} 项
                {selected.some((t) => t.effective.media_seconds)
                  ? " · 媒体 " +
                    duration(
                      selected.reduce(
                        (n, t) => n + (t.effective.media_seconds ?? 0),
                        0,
                      ),
                    )
                  : ""}
              </span>
            )}{" "}
            <span className="spacer" />
            {list.total > size && (
              <>
                <button
                  disabled={!page}
                  onClick={() => {
                    select("");
                    offset(page - 1);
                  }}
                >
                  上一页
                </button>
                {page + 1} / {Math.ceil(list.total / size)}
                <button
                  disabled={(page + 1) * size >= list.total}
                  onClick={() => {
                    select("");
                    offset(page + 1);
                  }}
                >
                  下一页
                </button>
              </>
            )}
          </div>
          {id && (
            <section className="inspector">
              <div className="tabs">
                {[
                  "任务详情",
                  "生效参数",
                  "提交内容",
                  "资源占用",
                  "执行记录",
                ].map((v) => (
                  <button
                    key={v}
                    className={tab === v && !collapsed ? "chosen" : ""}
                    onClick={() => {
                      change(v);
                      collapse(false);
                    }}
                  >
                    {v}
                  </button>
                ))}
                <span className="spacer" />
                <button onClick={() => collapse(!collapsed)}>
                  {collapsed ? "展开" : "收起"}
                </button>
              </div>
              {!collapsed && (
                <div className="details">
                  {task ? (
                    <Info task={task} tab={tab} download={download} />
                  ) : (
                    "正在读取详情…"
                  )}
                </div>
              )}
            </section>
          )}
        </div>
      </div>
      <footer>
        <span className="readiness">
          <span className={"dot " + (online ? "succeeded" : "failed")} />
          {failure
            ? "连接异常"
            : online
              ? "服务已就绪"
              : status
                ? "服务未就绪"
                : "连接中"}
        </span>
        {status && (
          <>
            {(status.scheduler !== "normal" || status.disk.blocked) && (
              <button onClick={() => show("调度管理")}>
                {status.disk.blocked ? "磁盘空间不足" : modes[status.scheduler]}
              </button>
            )}
            {[...status.devices, "translation"].map((k) => (
              <span key={k}>
                {k === "translation" ? "翻译" : k.toUpperCase()}{" "}
                {status.active[k] || 0}/{status.limits[k]}
                {status.waiting[k] > 0 && " · 等待 " + status.waiting[k]}
              </span>
            ))}
            <ResourceBadge
              point={status.resources}
              open={() => show("资源监控")}
            />
            <span className="wide">
              {connected ? "SSE 已连接" : "轮询更新"}
            </span>
            <span className="wide">
              每任务 {settings?.execution.cpu_threads_per_task} 线程
            </span>
            <span className="spacer" />
            <span>{access.access?.enabled ? "已登录" : "未启用鉴权"}</span>
            {caps?.version && (
              <a
                className="upstream"
                href="https://github.com/meizhong986/WhisperJAV"
                target="_blank"
                rel="noopener noreferrer"
              >
                基于 WhisperJAV {caps.version}
              </a>
            )}
          </>
        )}
      </footer>
      {contextMenu()}
      {modal && (
        <Modal
          title={modal}
          close={() => {
            if (!dirty || confirm("放弃尚未保存的服务配置？")) {
              setDirty(false);
              show("");
            }
          }}
          busy={busy}
        >
          {modal === "资源监控" ? (
            <Resources
              api={api}
              connected={connected}
              sample={status?.resources}
            />
          ) : modal === "性能统计" ? (
            <Statistics api={api} duration={duration} label={text} />
          ) : modal === "显示列" ? (
            <section className="grid">
              {defaultColumns.map((k) => (
                <label key={k}>
                  <input
                    type="checkbox"
                    checked={layout.order.includes(k)}
                    disabled={k === "name"}
                    onChange={() => layout.toggle(k)}
                  />
                  {columns[k].title}
                </label>
              ))}
            </section>
          ) : modal === "调度管理" ? (
            <Scheduler status={status!} reload={reload} />
          ) : modal === "修改参数重新提交" ||
            modal === "提交任务" ||
            modal === "追加翻译" ? (
            <Submit
              tagIndex={tagIndex}
              dropped={dropped}
              reuse={modal === "修改参数重新提交" ? source : undefined}
              source={modal === "追加翻译" ? source : undefined}
              caps={caps!}
              settings={settings!}
              done={submitted}
              pending={pending}
            />
          ) : modal === "编辑标签" && source ? (
            <form onSubmit={saveTags} className="editTags">
              {targets.length > 1 ? (
                <>
                  <b>已选 {targets.length} 项</b>
                  <Select
                    title="操作"
                    options={["添加", "移除"]}
                    value={tagMode}
                    change={setTagMode}
                  />
                </>
              ) : (
                <b>{source.input_name}</b>
              )}
              <TagInput value={tagText} change={setTagText} index={tagIndex} />
              <p>
                最多 32 个标签，每个最多 64 个字符。留空保存可清除全部标签。
              </p>
              {err && (
                <p role="alert" className="error">
                  {err}
                </p>
              )}
              <div className="buttons">
                <button disabled={busy} className="primary">
                  保存标签
                </button>
                <button type="button" disabled={busy} onClick={() => show("")}>
                  返回
                </button>
              </div>
            </form>
          ) : modal === "服务设置" ? (
            <Options
              save={saveSettings}
              dirty={setDirty}
              busy={busy}
              caps={caps!}
              settings={settings!}
              access={access}
            />
          ) : (
            <>
              <p>
                <b>
                  {targets.length === 1
                    ? targets[0].input_name
                    : "已选 " + targets.length + " 项"}
                </b>
              </p>
              {targets.length > 1 && (
                <ul className="targetList">
                  {targets.map((t) => (
                    <li key={t.id}>{t.input_name}</li>
                  ))}
                </ul>
              )}
              <p>
                {modal === "重新提交"
                  ? "按原请求创建新任务，未指定的参数采用当前默认值。涉及翻译时可能产生费用。"
                  : modal === "清理任务"
                    ? "将永久移除任务记录、上传副本和所有字幕。本地文件不受影响。"
                    : modal === "取消任务"
                      ? "确认停止所选任务？取消后如需再次处理，请重新提交。"
                      : modal === "重试翻译"
                        ? "将原文字幕重新发送到已配置的翻译服务。"
                        : "将使用原参数重新排队执行。"}
              </p>
              {err && <p className="error">{err}</p>}
              <div className="buttons">
                <button
                  className={modal === "清理任务" ? "danger" : "primary"}
                  disabled={busy || !targets.length}
                  onClick={modal === "重新提交" ? cloneTask : action}
                >
                  确认{modal}
                </button>
                <button disabled={busy} onClick={() => show("")}>
                  返回
                </button>
              </div>
            </>
          )}
        </Modal>
      )}
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
