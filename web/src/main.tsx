import { AccessSettings, Login, useAccess } from "./access";
import React, { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
type Dict = Record<string, any>;
const labels: Dict = {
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
  japanese: "日语",
  english: "英语",
  chinese: "中文",
  korean: "韩语",
  native: "原文",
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
  translation_failed: "翻译失败，请检查供应商配置",
  input_changed: "输入文件已变化，请重新提交",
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
const states = Object.keys(labels).slice(0, 9);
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
        : JSON.stringify(d.detail || r.status),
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
}: {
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
            {text(v)}
          </option>
        ))}
      </select>
    </label>
  );
}
function Submit({
  caps,
  settings,
  done,
}: {
  caps: Dict;
  settings: Dict;
  done: (id: string) => void;
}) {
  const [upload, setUpload] = useState(false),
    [mode, modeSet] = useState(settings.defaults.pipeline),
    [lang, setLang] = useState(settings.defaults.language),
    [model, setModel] = useState(""),
    [device, setDevice] = useState(settings.execution.device),
    [fmt, setFmt] = useState(settings.defaults.output_format),
    [out, setOut] = useState("原文"),
    [provider, setProvider] = useState(""),
    [tm, setTm] = useState(""),
    [tone, setTone] = useState("standard"),
    [extra, setExtra] = useState<Dict>({}),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState("");
  const idem = useRef(crypto.randomUUID?.() ?? Math.random().toString(36));
  const pipe = caps.pipelines[mode],
    models = Object.keys(pipe.models).filter(
      (k) =>
        pipe.models[k].available && pipe.models[k].languages.includes(lang),
    );
  const zh = out === "原文 + 中文";
  async function send(ev: React.FormEvent<HTMLFormElement>) {
    ev.preventDefault();
    setBusy(true);
    setErr("");
    const f = new FormData(ev.currentTarget);
    const opts = {
      input: upload
        ? { type: "upload" }
        : { type: "path", path: f.get("path") },
      priority: Number(f.get("priority")),
      task_type: out === "直接转英文" ? "direct-to-english" : "transcribe",
      engine: {
        pipeline: mode,
        language: lang,
        device,
        ...(model && { model }),
        ...extra,
      },
      translation: zh
        ? { enabled: true, provider, model: tm || undefined, tone }
        : { enabled: false },
      output: { format: fmt, signature: f.has("signature") },
    };
    const form = new FormData();
    if (upload) {
      form.set("file", f.get("file")!);
      form.set("request", JSON.stringify(opts));
    }
    try {
      done(
        (
          await api("tasks", {
            method: "POST",
            headers: {
              ...(!upload && { "Content-Type": "application/json" }),
              "Idempotency-Key": idem.current,
            },
            body: upload ? form : JSON.stringify(opts),
          })
        ).id,
      );
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="card"
      onSubmit={send}
      onChange={() =>
        (idem.current = crypto.randomUUID?.() ?? Math.random().toString(36))
      }
    >
      <h2>输入文件</h2>
      <div className="tabs">
        {["服务端路径", "上传音频"].map((v, i) => (
          <button
            type="button"
            className={upload === !!i ? "chosen" : ""}
            key={v}
            onClick={() => setUpload(!!i)}
          >
            {v}
          </button>
        ))}
      </div>
      {upload ? (
        <input
          aria-label="音频"
          type="file"
          accept="audio/*"
          required
          name="file"
        />
      ) : (
        <input
          aria-label="路径"
          name="path"
          placeholder="/media/example.mp4"
          required
        />
      )}
      <p>
        {upload
          ? "最大 " + settings.storage.max_upload_mb + " MB"
          : "允许的服务端目录 " +
            settings.storage.allowed_input_roots.join("、")}
      </p>
      <h2>识别与输出</h2>
      <div className="grid">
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
          blank="服务默认"
        />
        <Select
          title="设备"
          options={["auto", ...caps.devices]}
          value={device}
          change={setDevice}
        />
        <Select
          title="目标字幕"
          options={[
            "原文",
            ...(mode !== "qwen" ? ["直接转英文"] : []),
            ...(lang !== "chinese" ? ["原文 + 中文"] : []),
          ]}
          value={out}
          change={setOut}
        />
        <Select
          title="字幕格式"
          options={caps.formats}
          value={fmt}
          change={setFmt}
        />
      </div>
      {(!pipe.available || !models.length) && (
        <p className="error">
          当前组合不可用 · {pipe.missing.join("、") || "没有匹配语言的权重"}
        </p>
      )}
      {zh && (
        <>
          <p className="warn">
            翻译会将原文字幕发送至所选服务。
            {!Object.keys(caps.providers).length &&
              "管理员尚未启用可用的翻译服务。"}
          </p>
          <div className="grid">
            <Select
              title="翻译服务"
              value={provider}
              options={Object.keys(caps.providers)}
              blank="请选择"
              change={(v) => {
                setProvider(v);
                setTm("");
              }}
            />
            <Select
              title="翻译模型"
              value={tm}
              options={caps.providers[provider]?.models || []}
              blank="默认模型"
              change={setTm}
            />
            <Select
              title="风格"
              value={tone}
              options={["standard", "contextual", "pornify"]}
              change={setTone}
            />
          </div>
        </>
      )}
      <details>
        <summary>高级参数</summary>
        <div className="grid">
          <label>
            优先级
            <input
              type="number"
              name="priority"
              defaultValue={0}
              min={-100}
              max={100}
            />
          </label>
          {Object.entries(pipe.parameters).map(([k, f]: [string, any]) => {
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
          })}
          <label>
            <span>
              <input type="checkbox" defaultChecked name="signature" />{" "}
              保留引擎签名
            </span>
          </label>
        </div>
      </details>
      {err && <p className="error">{err}</p>}
      <button
        className="primary"
        disabled={
          busy || !pipe.available || !models.length || (zh && !provider)
        }
      >
        {busy ? "正在提交…" : "加入队列"}
      </button>
    </form>
  );
}
function Badge({ t }: { t: Dict }) {
  return <span className={"badge " + t.status}>{text(t.status)}</span>;
}
function progress(t: Dict) {
  return (
    text(t.stage) +
    (t.progress.total_scenes
      ? " · " + t.progress.current_scene + "/" + t.progress.total_scenes
      : "")
  );
}
function App() {
  const { access, refresh: refreshAuth, logout, problem } = useAccess();
  const allowed = access && (!access.enabled || access.authenticated);
  const [view, go] = useState("概览"),
    [id, setId] = useState(""),
    [status, setStatus] = useState<Dict>({}),
    [settings, config] = useState<Dict>(),
    [caps, cap] = useState<Dict>(),
    [list, rows] = useState<Dict>({ items: [] }),
    [task, detail] = useState<Dict>(),
    [filter, select] = useState(""),
    [page, offset] = useState(0),
    [err, error] = useState(""),
    [tick, refresh] = useState(0);
  useEffect(() => {
    if (!allowed) {
      config(undefined);
      cap(undefined);
      detail(undefined);
      rows({ items: [] });
      return;
    }
    let live = true,
      timer: number;
    async function load() {
      try {
        const [s, c, a, l, t] = await Promise.all([
          api("status"),
          api("settings"),
          api("capabilities"),
          api(
            "tasks?limit=20&offset=" +
              page * 20 +
              (filter ? "&status=" + filter : ""),
          ),
          view === "详情" ? api("tasks/" + id) : null,
        ]);
        if (!live) return;
        setStatus(s);
        config(c);
        cap(a);
        rows(l);
        detail(t);
        if (view === "概览" || view === "任务列表" || (t && !terminal(t)))
          timer = window.setTimeout(load, 3000);
      } catch (e) {
        if (live) error(String(e));
      }
    }
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [allowed, view, page, filter, id, tick]);
  function goto(v: string) {
    go(v);
    error("");
    select("");
    offset(0);
    detail(undefined);
    refresh((x) => x + 1);
  }
  function open(id: string) {
    setId(id);
    goto("详情");
  }
  async function action(a: string) {
    if (
      a === "delete" &&
      !confirm("清除任务记录、上传副本和所有字幕？原始媒体不受影响。")
    )
      return;
    try {
      await api("tasks/" + id + (a === "delete" ? "" : "/" + a), {
        method: a === "delete" ? "DELETE" : "POST",
      });
      goto(a === "delete" ? "任务列表" : "详情");
    } catch (e) {
      error(String(e));
    }
  }
  async function download(a: Dict) {
    try {
      const blob = await api("tasks/" + id + "/artifacts/" + a.id, {}, true);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = id + "-" + a.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) {
      error(String(e));
    }
  }
  if (problem)
    return (
      <main>
        <p className="error">{problem}</p>
        <button onClick={refreshAuth}>重试</button>
      </main>
    );
  if (!access) return <main>正在连接服务…</main>;
  if (!allowed) return <Login refresh={refreshAuth} />;
  const counts = status.counts || {};
  return (
    <>
      <header>
        <nav>
          <b>
            WhisperJAV <small>HEADLESS</small>
          </b>
          {["概览", "任务列表", "服务设置"].map((v) => (
            <button
              key={v}
              onClick={() => goto(v)}
              className={v === view ? "chosen" : ""}
            >
              {v}
            </button>
          ))}
          {access.enabled && <button onClick={logout}>退出</button>}
        </nav>
      </header>
      <main>
        <section>
          <h1>{view === "详情" ? "任务详情" : view}</h1>
          {view !== "提交任务" && (
            <button className="primary" onClick={() => goto("提交任务")}>
              ＋ 提交任务
            </button>
          )}
        </section>
        {err && (
          <p className="error">
            {err} <button onClick={() => goto(view)}>刷新</button>
          </p>
        )}
        {settings && caps && (
          <>
            {view === "概览" && (
              <>
                <p>
                  <i className={status.ready ? "on" : ""} />{" "}
                  {status.ready ? "服务已就绪" : "引擎未就绪"} · WhisperJAV{" "}
                  {caps.version} · {caps.devices.join(" / ").toUpperCase()}
                </p>
                <div className="metrics">
                  {Object.entries({
                    执行中: Object.values(
                      status.active as Record<string, number>,
                    ).reduce((a, b) => a + b, 0),
                    排队中: counts.queued,
                    已完成: counts.succeeded,
                    失败: counts.failed,
                  }).map(([k, v]) => (
                    <div className="card" key={k}>
                      {k}
                      <strong>{v || 0}</strong>
                    </div>
                  ))}
                </div>
                <p>
                  并发上限　CPU {status.limits.cpu}　GPU {status.limits.cuda}
                  　翻译 {status.limits.translation}
                </p>
              </>
            )}
            {["概览", "任务列表"].includes(view) && (
              <div className="card">
                <section>
                  <h2>
                    {view === "概览" ? "最近任务" : "全部任务"} · {list.total}
                  </h2>
                  <Select
                    title=""
                    options={states}
                    blank="全部状态"
                    change={(v) => {
                      select(v);
                      offset(0);
                    }}
                    value={filter}
                  />
                </section>
                {!list.items.length && (
                  <p className="empty">没有符合条件的任务</p>
                )}
                {list.items.map((t: Dict) => (
                  <button className="row" key={t.id} onClick={() => open(t.id)}>
                    <div>
                      {t.input_name}
                      <small>{when(t.created_at)}</small>
                    </div>
                    <div>
                      {t.effective.pipeline}
                      <small>{t.effective.model}</small>
                    </div>
                    <span>{progress(t)}</span>
                    <Badge t={t} />
                  </button>
                ))}
                {list.total > 20 && (
                  <section>
                    <button disabled={!page} onClick={() => offset(page - 1)}>
                      上一页
                    </button>
                    {page + 1}
                    <button
                      disabled={(page + 1) * 20 >= list.total}
                      onClick={() => offset(page + 1)}
                    >
                      下一页
                    </button>
                  </section>
                )}
              </div>
            )}
            {view === "提交任务" && (
              <Submit settings={settings} caps={caps} done={open} />
            )}
            {view === "详情" && task && (
              <div className="card">
                <section>
                  <h2>{task.input_name}</h2>
                  <Badge t={task} />
                </section>
                <p>{task.id}</p>
                <p>
                  {progress(task)} · 第 {task.attempt} 次执行 ·{" "}
                  {when(task.created_at)}
                </p>
                <p>
                  {task.request.input.path || "上传音频"} ·{" "}
                  {task.effective.device} · {task.effective.threads} 线程
                </p>
                {task.error && <p className="error">{text(task.error)}</p>}
                {task.warnings.map((w: string) => (
                  <p className="warn" key={w}>
                    {text(w)}
                  </p>
                ))}
                {task.artifacts.map((a: Dict) => (
                  <button key={a.id} onClick={() => download(a)}>
                    ↓ {a.partial ? "部分译文 · " : ""}
                    {a.name} · {a.size} B
                  </button>
                ))}
                <details>
                  <summary>生效参数和提交内容</summary>
                  <pre>
                    {JSON.stringify([task.effective, task.request], null, 2)}
                  </pre>
                </details>
                <details>
                  <summary>执行记录</summary>
                  {Object.entries(task.stage_seconds || {}).map(([s, v]) => (
                    <p key={s}>
                      {text(s)} · {String(v)} 秒
                    </p>
                  ))}
                  {task.attempts.map((a: Dict) => (
                    <p key={a.attempt}>
                      #{a.attempt} {text(a.status)}　{when(a.started_at)} —{" "}
                      {when(a.ended_at)}　{text(a.error)}
                    </p>
                  ))}
                </details>
                {!terminal(task) && (
                  <button
                    disabled={["canceling", "finalizing"].includes(task.status)}
                    onClick={() => action("cancel")}
                  >
                    取消任务
                  </button>
                )}
                {task.status === "failed" && (
                  <button
                    disabled={!task.input_available && !task.translation_retry}
                    onClick={() => action("retry")}
                  >
                    {task.translation_retry ? "重试翻译" : "重新执行"}
                  </button>
                )}
                {terminal(task) && (
                  <button className="danger" onClick={() => action("delete")}>
                    清理任务
                  </button>
                )}
              </div>
            )}
            {view === "服务设置" && (
              <>
                <AccessSettings access={access} refresh={refreshAuth} />
                <div className="card">
                  <h2>ASR 引擎选项</h2>
                  <p>
                    在提交任务时选择识别流水线。下方列出服务支持的模式和本机可用情况。
                  </p>
                  {Object.entries(caps.pipelines).map(
                    ([k, p]: [string, any]) => (
                      <details key={k}>
                        <summary>
                          {k} ·{" "}
                          {p.available
                            ? "可用"
                            : "缺少 " + p.missing.join("、")}
                        </summary>
                        <pre>{JSON.stringify(p, null, 2)}</pre>
                      </details>
                    ),
                  )}
                </div>
                <div className="card">
                  <h2>服务配置 · 只读</h2>
                  <pre>
                    {JSON.stringify(
                      { ...settings, providers: caps.providers },
                      null,
                      2,
                    )}
                  </pre>
                  <a href="/docs">API 文档 ↗</a>
                </div>
              </>
            )}
          </>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
