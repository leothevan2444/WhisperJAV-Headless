import { useState, useEffect } from "react";
type Dict = Record<string, any>;
const eventLabels: Record<string, string> = {
  "task.started": "开始执行",
  "task.failed": "任务失败",
  "task.canceled": "任务取消",
  "task.succeeded": "任务成功",
  "translation.completed": "翻译完成",
  "transcription.completed": "转写完成",
};
const blank = {
  name: "",
  url: "",
  secret: "",
  enabled: false,
  automatic: false,
  events: ["task.succeeded", "task.failed"],
};
export function Webhooks({
  api,
}: {
  api: (path: string, init?: RequestInit) => Promise<Dict>;
}) {
  const [data, setData] = useState<Dict>(),
    [form, setForm] = useState<Dict>(blank),
    [editing, edit] = useState(false),
    [error, fail] = useState(""),
    [busy, start] = useState(false);
  async function load(method = "GET") {
    start(true);
    fail("");
    try {
      if (
        method === "PUT" &&
        !editing &&
        data?.hooks.some((h: Dict) => h.name === form.name)
      )
        throw Error("名称已存在，请选择已有目标");
      const result = await api(
        "admin/webhooks" + (method === "DELETE" ? "/" + form.name : ""),
        {
          method,
          headers: { "Content-Type": "application/json" },
          body:
            method === "PUT"
              ? JSON.stringify({ ...form, secret: form.secret || undefined })
              : undefined,
        },
      );
      setData(result);
      if (method !== "GET") {
        edit(false);
        setForm(blank);
      }
    } catch (ex) {
      fail(String(ex));
    } finally {
      start(false);
    }
  }
  useEffect(() => {
    load();
  }, []);
  return (
    <section className="ops">
      <p>
        仅向受信任的地址推送任务状态、客户端标识、标签及字幕产物信息。不会发送字幕正文。请优先使用
        HTTPS。
      </p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {data && (
        <>
          <div className="buttons">
            {data.hooks.map((hook: Dict) => (
              <button
                key={hook.name}
                onClick={() => {
                  setForm({ ...hook, secret: "" });
                  edit(true);
                  fail("");
                }}
              >
                {hook.name} · {hook.enabled ? "启用" : "停用"}
              </button>
            ))}
            <button
              onClick={() => {
                edit(false);
                setForm(blank);
              }}
            >
              新增目标
            </button>
          </div>
          <form
            onSubmit={(ev) => {
              ev.preventDefault();
              load("PUT");
            }}
          >
            <fieldset disabled={busy}>
              <div className="grid">
                <label>
                  目标名称
                  <input
                    required
                    pattern="[A-Za-z0-9_\-]+"
                    maxLength={48}
                    readOnly={editing}
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                  />
                </label>
                <label>
                  接收地址
                  <input
                    type="url"
                    required
                    placeholder="https://…"
                    value={form.url}
                    onChange={(e) => setForm({ ...form, url: e.target.value })}
                  />
                </label>
                <label>
                  签名密钥
                  <input
                    type="password"
                    autoComplete="new-password"
                    minLength={16}
                    required={!editing}
                    placeholder={editing ? "留空保留" : "至少 16 个字符"}
                    value={form.secret}
                    onChange={(e) =>
                      setForm({ ...form, secret: e.target.value })
                    }
                  />
                </label>
              </div>
              <p>
                更换地址时须重新填写密钥。停用、删除或更换地址会停止向原目标投递待发送通知。
              </p>
              <div className="grid">
                {data.events.map((k: string) => (
                  <label key={k}>
                    <input
                      type="checkbox"
                      checked={form.events.includes(k)}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          events: e.target.checked
                            ? [...form.events, k]
                            : form.events.filter((v: string) => v !== k),
                        })
                      }
                    />
                    {eventLabels[k]}
                  </label>
                ))}
              </div>
              <div className="buttons">
                <label>
                  <input
                    type="checkbox"
                    checked={form.enabled}
                    onChange={(e) =>
                      setForm({ ...form, enabled: e.target.checked })
                    }
                  />
                  启用
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={form.automatic}
                    onChange={(e) =>
                      setForm({ ...form, automatic: e.target.checked })
                    }
                  />
                  默认通知新任务
                </label>
                <button disabled={!form.events.length} className="primary">
                  保存目标
                </button>
                {editing && (
                  <button
                    className="danger"
                    type="button"
                    onClick={() => {
                      if (confirm("删除该通知目标？")) load("DELETE");
                    }}
                  >
                    删除目标
                  </button>
                )}
              </div>
            </fieldset>
          </form>
          <h2>
            最近投递{" "}
            <button disabled={busy} onClick={() => load()}>
              刷新记录
            </button>
          </h2>
          {!data.records.length && <p>暂无投递记录</p>}
          {data.records.map((d: Dict) => (
            <p key={d.id} title={d.task_id}>
              {new Date(d.created * 1000).toLocaleString()} · {d.name} ·{" "}
              {d.task_id.slice(0, 8)} · {eventLabels[d.event]} · {d.tries} 次 ·{" "}
              {d.result}
              {d.next_try ? " · 待发送" : ""}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
