import { useState, useEffect } from "react";

type Dict = Record<string, any>;
export type ProviderAction = (
  action: "models" | "test",
  body: Dict,
) => Promise<Dict>;
export function Providers({
  tr,
  presets,
  caps,
  change,
  call,
  dirty,
  fail,
  report,
  clear,
}: {
  tr: Dict;
  presets: Dict;
  caps: Dict;
  change: (fn: (t: Dict) => void) => void;
  call: ProviderAction;
  dirty: boolean;
  fail: (s: string) => void;
  report: (s: string) => void;
  clear: () => void;
}) {
  const [name, rename] = useState(""),
    [kind, setKind] = useState("custom"),
    [pending, setPending] = useState(""),
    [suggest, setSuggest] = useState<Record<string, string[]>>({});
  const [scan, setScan] = useState<Dict | null>(null);
  useEffect(() => setScan(null), [caps.local_translation]);
  const profiles = scan ?? caps.local_translation;
  const services = tr.providers;
  const builtinId = Object.keys(services).find(
    (k) => services[k].type === "llama_cpp",
  );
  let builtinKey = builtinId ?? "llama_cpp";
  while (!builtinId && Object.hasOwn(services, builtinKey))
    builtinKey += "_local";
  const keys = new Set([
    ...Object.keys(presets).map((k) => (k === "llama_cpp" ? builtinKey : k)),
    ...Object.keys(services),
  ]);
  const enabled = Object.keys(services).filter((k) => services[k].enabled);
  function blank(type: string) {
    const preset = presets[type];
    const local = type === "llama_cpp";
    const installed = local
      ? preset.models.filter((m: string) => profiles[m].status === "ready")
      : [];
    return {
      type,
      enabled: false,
      endpoint: preset.endpoint,
      default_model: installed[0] ?? preset.default_model,
      models: installed,
      ...(local && {
        local: {
          threads: Math.min(8, caps.local_cpu_limit),
          idle_seconds: 300,
          startup_timeout_seconds: 120,
          request_timeout_seconds: 120,
          cpu_asr_limit: null,
        },
      }),
      max_retries: local ? 1 : 3,
      rate_limit: null,
    };
  }
  function update(k: string, patch: Dict | null) {
    change((t) => {
      if (patch)
        t.providers[k] = {
          ...(services[k] ??
            blank(patch.type ?? (k === builtinKey ? "llama_cpp" : k))),
          ...patch,
        };
      else delete t.providers[k];
      if (!t.providers[t.default_provider]?.enabled)
        t.default_provider =
          Object.keys(t.providers).find((n) => t.providers[n].enabled) ?? null;
    });
  }
  function add() {
    const key = name.trim();
    if (
      !key ||
      Object.hasOwn(services, key) ||
      key in presets ||
      key === "prototype"
    )
      return fail("请输入不重复的服务名称");
    update(key, blank(kind));
    rename("");
  }
  async function run(action: "models" | "test", k: string, p: Dict) {
    setPending(k);
    clear();
    try {
      const result = await call(
        action,
        action === "test"
          ? { provider: k }
          : {
              provider: k,
              type: p.type,
              endpoint: p.endpoint,
              api_key: p.api_key || undefined,
              clear_key: !!p.clear_key,
            },
      );
      if (action === "models") {
        if (result.local_translation) setScan(result.local_translation);
        setSuggest((prev) => ({ ...prev, [k]: result.models }));
        report("已读取 " + result.models.length + " 个候选模型，许可范围未变");
      } else report(k + " 测试成功 · " + result.model);
    } catch (e) {
      fail(String(e));
    } finally {
      setPending("");
    }
  }
  useEffect(() => {
    if (!dirty) setSuggest({});
  }, [dirty]);
  return (
    <>
      <div className="grid">
        <label>
          默认翻译服务
          <select
            disabled={!enabled.length}
            value={tr.default_provider ?? ""}
            onChange={(e) =>
              change((t) => (t.default_provider = e.target.value))
            }
          >
            {!enabled.length && <option value="">尚未配置可用服务</option>}
            {enabled.map((k) => (
              <option key={k} value={k}>
                {k} ·{" "}
                {services[k].type === "llama_cpp"
                  ? profiles[services[k].default_model]?.label
                  : services[k].default_model}
              </option>
            ))}
          </select>
        </label>
      </div>
      <h2>模型供应商</h2>
      <p>
        展开服务填写配置并启用。首个启用的服务自动成为默认值。保存配置不会发起请求。内置翻译仅使用本机
        CPU。其他供应商刷新模型会访问所选服务，测试连接会立即发送一条合成字幕，可能产生费用。
      </p>
      {Array.from(keys).map((k) => {
        const p: Dict =
            services[k] ?? blank(k === builtinKey ? "llama_cpp" : k),
          preset = presets[p.type],
          local = ["custom", "ollama"].includes(p.type);
        const builtin = p.type === "llama_cpp";
        const choices = Array.from(
          new Set<string>([
            ...(suggest[k] ?? []),
            ...preset.models,
            ...p.models,
          ]),
        );
        const selectModel = (model: string) =>
          update(k, { default_model: model, modelText: extras });
        const extras =
          p.modelText ??
          p.models.filter((m: string) => m !== p.default_model).join(", ");
        return (
          <details className="provider" key={k} data-provider={k}>
            <summary>
              {k === p.type ? preset.label : k + " · " + preset.label}　
              {p.enabled
                ? tr.default_provider === k
                  ? "默认"
                  : "已启用"
                : services[k]
                  ? "已停用"
                  : "未配置"}
              　{builtin ? profiles[p.default_model]?.label : p.default_model}
            </summary>
            {builtin ? (
              <LocalProvider
                profiles={profiles}
                p={p}
                cpu={caps.local_cpu_limit}
                change={(patch) => update(k, patch)}
              />
            ) : (
              <>
                <div className="grid">
                  {local && (
                    <label>
                      服务地址
                      <input
                        type="url"
                        placeholder="http://host:port/v1"
                        value={p.endpoint ?? ""}
                        onChange={(e) => {
                          setSuggest({ ...suggest, [k]: [] });
                          update(k, {
                            endpoint: e.target.value,
                            api_key: "",
                            clear_key: true,
                          });
                        }}
                      />
                    </label>
                  )}
                  <label>
                    供应商密钥
                    <input
                      type="password"
                      autoComplete="new-password"
                      value={p.api_key ?? ""}
                      placeholder={
                        p.has_key && !p.clear_key
                          ? "已保存，留空保留"
                          : local
                            ? "可选"
                            : "API Key"
                      }
                      onChange={(e) =>
                        update(k, { api_key: e.target.value, clear_key: false })
                      }
                    />
                  </label>
                  <label>
                    默认模型
                    <input
                      value={p.default_model ?? ""}
                      placeholder="输入模型 ID"
                      onChange={(e) => selectModel(e.target.value)}
                    />
                  </label>
                  <label>
                    候选模型
                    <select
                      value=""
                      disabled={!choices.length}
                      onChange={(e) => selectModel(e.target.value)}
                    >
                      <option value="" disabled>
                        {choices.length
                          ? "选择以填入默认模型"
                          : "可刷新或手动输入"}
                      </option>
                      {choices.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    <span>
                      <input
                        type="checkbox"
                        checked={p.enabled}
                        onChange={(e) =>
                          update(k, { enabled: e.target.checked })
                        }
                      />{" "}
                      启用此服务
                    </span>
                  </label>
                  {p.has_key && (
                    <label>
                      <span>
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
                      </span>
                    </label>
                  )}
                </div>
                <details>
                  <summary>高级设置</summary>
                  <div className="grid">
                    <label>
                      额外许可模型（逗号分隔）
                      <input
                        value={extras}
                        onChange={(e) =>
                          update(k, { modelText: e.target.value })
                        }
                      />
                    </label>
                    <label>
                      最大重试次数
                      <input
                        type="number"
                        min={1}
                        max={10}
                        value={p.max_retries}
                        onChange={(e) =>
                          update(k, { max_retries: e.target.valueAsNumber })
                        }
                      />
                    </label>
                    <label>
                      请求频率（次/分钟）
                      <input
                        type="number"
                        min={1}
                        max={1000}
                        placeholder="不限制"
                        value={p.rate_limit ?? ""}
                        onChange={(e) =>
                          update(k, {
                            rate_limit: e.target.valueAsNumber || null,
                          })
                        }
                      />
                    </label>
                  </div>
                </details>
              </>
            )}
            <div className="buttons">
              <button
                type="button"
                disabled={!!pending}
                onClick={() => run("models", k, p)}
              >
                {builtin ? "重新扫描" : "刷新模型"}
              </button>
              <button
                type="button"
                disabled={!!pending || dirty || !p.enabled}
                onClick={() => run("test", k, p)}
              >
                {builtin ? "测试本地翻译" : "测试连接"}
              </button>
              {services[k] && (
                <button
                  type="button"
                  onClick={() => {
                    if (confirm("移除翻译服务 " + k + "？保存配置后生效。"))
                      update(k, null);
                  }}
                >
                  移除配置
                </button>
              )}
            </div>
            {pending === k ? (
              <p>请求中…</p>
            ) : dirty ? (
              <p>保存后可测试连接</p>
            ) : null}
          </details>
        );
      })}
      <h2>添加同类型的其他服务</h2>
      <div className="grid">
        <label>
          新服务名称
          <input value={name} onChange={(e) => rename(e.target.value)} />
        </label>
        <label>
          供应商类型
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {Object.keys(presets)
              .filter((k) => k !== "llama_cpp")
              .map((k) => (
                <option key={k} value={k}>
                  {presets[k].label}
                </option>
              ))}
          </select>
        </label>
        <button type="button" onClick={add}>
          添加服务
        </button>
      </div>
    </>
  );
}

const statusLabels: Record<string, string> = {
  ready: "校验通过",
  missing: "未挂载",
  invalid: "校验失败",
  unchecked: "请重新扫描",
  checking: "校验中",
  engine_missing: "缺少推理引擎",
};
function LocalProvider({
  profiles,
  p,
  cpu,
  change,
}: {
  profiles: Dict;
  p: Dict;
  cpu: number;
  change: (patch: Dict) => void;
}) {
  return (
    <>
      <p>
        日语 → 简体中文 · 同模型、同线程配置共享推理进程 · 权重目录
        /models/translation/ · 勾选允许使用的档位
      </p>
      {Object.keys(profiles).map((k) => {
        const m = profiles[k],
          selected = p.default_model === k || p.models.includes(k);
        return (
          <label key={k}>
            <span>
              <input
                type="checkbox"
                checked={selected}
                disabled={
                  p.default_model === k || (!selected && m.status !== "ready")
                }
                onChange={(e) =>
                  change({
                    models: e.target.checked
                      ? [...p.models, k]
                      : p.models.filter((v: string) => v !== k),
                  })
                }
              />{" "}
              {m.label} · {m.model_id}.gguf · {statusLabels[m.status]}
            </span>
          </label>
        );
      })}
      <div className="grid">
        <label>
          <span>
            <input
              type="checkbox"
              checked={p.enabled}
              onChange={(e) => change({ enabled: e.target.checked })}
            />{" "}
            启用此服务
          </span>
        </label>
        <label>
          默认档位
          <select
            value={p.default_model}
            onChange={(e) => change({ default_model: e.target.value })}
          >
            {Object.keys(profiles).map((k) => (
              <option
                key={k}
                value={k}
                disabled={profiles[k].status !== "ready"}
              >
                {profiles[k].label}
              </option>
            ))}
          </select>
        </label>
        {Object.entries({
          threads: "共享翻译线程（上限 " + cpu + "）",
          cpu_asr_limit: "翻译时 CPU 转写路数上限",
          idle_seconds: "空闲卸载（秒，0 立即）",
          startup_timeout_seconds: "加载超时（秒）",
          request_timeout_seconds: "单句超时（秒）",
          max_retries: "单句最大重试次数",
        }).map(([k, label]) => (
          <label key={k}>
            {label}
            <input
              type="number"
              min={k === "idle_seconds" ? 0 : 1}
              max={
                k === "threads"
                  ? cpu
                  : k === "max_retries"
                    ? 10
                    : k === "idle_seconds"
                      ? 86400
                      : undefined
              }
              required={k !== "cpu_asr_limit"}
              placeholder="沿用全局并发"
              value={(k === "max_retries" ? p[k] : p.local[k]) ?? ""}
              onChange={(e) => {
                const value = e.target.value ? Number(e.target.value) : null;
                change(
                  k === "max_retries"
                    ? { [k]: value }
                    : { local: { ...p.local, [k]: value } },
                );
              }}
            />
          </label>
        ))}
      </div>
    </>
  );
}
