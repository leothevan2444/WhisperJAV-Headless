import { useState, useEffect } from "react";

type Dict = Record<string, any>;
export type ProviderAction = (
  action: "models" | "test",
  body: Dict,
) => Promise<Dict>;
export function Providers({
  tr,
  presets,
  change,
  call,
  dirty,
  fail,
  report,
  clear,
}: {
  tr: Dict;
  presets: Dict;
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
  const services = tr.providers;
  const enabled = Object.keys(services).filter((k) => services[k].enabled);
  function blank(type: string) {
    const preset = presets[type];
    return {
      type,
      enabled: false,
      endpoint: preset.endpoint,
      default_model: preset.default_model,
      models: [],
      max_retries: 3,
      rate_limit: null,
    };
  }
  function update(k: string, patch: Dict | null) {
    change((t) => {
      if (patch)
        t.providers[k] = {
          ...(services[k] ?? blank(patch.type ?? k)),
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
                {k} · {services[k].default_model}
              </option>
            ))}
          </select>
        </label>
      </div>
      <h2>模型供应商</h2>
      <p>
        展开服务填写配置并启用。首个启用的服务自动成为默认值。保存配置不会发起请求。刷新模型会访问所选服务，测试连接会立即发送一条合成字幕，可能产生费用。
      </p>
      {Array.from(
        new Set([...Object.keys(presets), ...Object.keys(services)]),
      ).map((k) => {
        const p: Dict = services[k] ?? blank(k),
          preset = presets[p.type],
          local = ["custom", "ollama"].includes(p.type);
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
              　{p.default_model}
            </summary>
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
                    {choices.length ? "选择以填入默认模型" : "可刷新或手动输入"}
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
                    onChange={(e) => update(k, { enabled: e.target.checked })}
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
                        update(k, { clear_key: e.target.checked, api_key: "" })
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
                    onChange={(e) => update(k, { modelText: e.target.value })}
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
                      update(k, { rate_limit: e.target.valueAsNumber || null })
                    }
                  />
                </label>
              </div>
            </details>
            <div className="buttons">
              <button
                type="button"
                disabled={!!pending}
                onClick={() => run("models", k, p)}
              >
                刷新模型
              </button>
              <button
                type="button"
                disabled={!!pending || dirty || !p.enabled}
                onClick={() => run("test", k, p)}
              >
                测试连接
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
            {Object.keys(presets).map((k) => (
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
