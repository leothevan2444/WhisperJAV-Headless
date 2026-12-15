import { useSettingsNotice } from "./useSettingsNotice";
import { Icon } from "./icon";
import { useState, useEffect, useRef } from "react";

export type Access = {
  enabled: boolean;
  authenticated: boolean;
  suffix: string | null;
};

async function auth(action: string, params?: Record<string, string>) {
  const r = await fetch("/api/v1/auth/" + action, {
    cache: "no-store",
    method: params ? "POST" : "GET",
    headers: params ? { "Content-Type": "application/json" } : {},
    body: params ? JSON.stringify(params) : undefined,
  });
  const data = await r.json();
  if (!r.ok) {
    if (r.status === 401) window.dispatchEvent(new Event("auth-required"));
    throw Error(typeof data.detail === "string" ? data.detail : "请检查输入");
  }
  return data;
}

export function useAccess() {
  const [access, set] = useState<Access>();
  const [problem, error] = useState("");
  async function refresh() {
    try {
      set(await auth("status"));
      error("");
    } catch (e) {
      error(String(e));
    }
  }
  useEffect(() => {
    sessionStorage.removeItem("token");
    refresh();
    window.addEventListener("auth-required", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("auth-required", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, []);
  async function logout() {
    try {
      await auth("logout", {});
      location.reload();
    } catch (e) {
      error(String(e));
    }
  }
  return { access, refresh, logout, problem };
}

export function Login({ refresh }: { refresh: () => Promise<void> }) {
  const [problem, error] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="login card"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        setBusy(true);
        try {
          await auth("login", {
            password: String(new FormData(form).get("pw")),
          });
          form.reset();
          await refresh();
        } catch (ex) {
          error(String(ex));
        } finally {
          setBusy(false);
        }
      }}
    >
      <h1>WhisperJAV Headless</h1>
      <p>Web UI</p>
      <label>
        Web 访问密码
        <input
          type="password"
          name="pw"
          autoComplete="current-password"
          required
          maxLength={256}
        />
      </label>
      {problem && (
        <p role="alert" className="error">
          {problem}
        </p>
      )}
      <button disabled={busy} className="primary">
        登录
      </button>
    </form>
  );
}

const actions = {
  enable: "启用鉴权",
  disable: "关闭鉴权",
  rotate: "重新生成 API Key",
  password: "修改 Web 密码",
};
type Action = keyof typeof actions;
export function AccessSettings({
  access,
  refresh,
}: {
  access: Access;
  refresh: () => Promise<void>;
}) {
  const [action, select] = useState<Action>();
  const keyField = useRef<HTMLInputElement>(null);
  const [secret, show] = useState("");
  const {
    message,
    error: problem,
    clear,
    report: notify,
    fail: error,
  } = useSettingsNotice();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    show("");
  }, [access.suffix]);
  function choose(a?: Action) {
    select(a);
    clear();
    show("");
  }
  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!action) return;
    const form = e.currentTarget;
    const data = new FormData(form);
    const password = String(data.get("password") || "");
    const next = String(data.get("next") || "");
    if (data.has("next") && (!next.trim() || next !== data.get("confirm"))) {
      error("请填写两次相同的非空密码");
      return;
    }
    clear();
    setBusy(true);
    try {
      await auth(
        action,
        action === "enable"
          ? { password: next }
          : action === "password"
            ? { password, new_password: next }
            : { password },
      );
      form.reset();
      choose();

      notify(
        action === "password"
          ? "密码已更新，其他会话已退出。API Key 不变。"
          : action === "disable"
            ? "鉴权已关闭，原密钥和登录会话已失效。"
            : action === "rotate"
              ? "已生成新 API Key，旧密钥已失效。"
              : "鉴权已启用，API Key 已生成。",
      );
      await refresh();
    } catch (ex) {
      error(String(ex));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="card access">
      <section>
        <h2>访问控制</h2>
        <span className={"badge " + (access.enabled ? "succeeded" : "queued")}>
          {access.enabled ? "已启用" : "未启用"}
        </span>
      </section>
      <p>
        {access.enabled
          ? "浏览器使用 Web 密码登录，程序使用独立的 API Key。"
          : "当前无需登录。任何能连接服务的人都能操作任务、下载字幕和更改设置。"}
      </p>
      {access.enabled && !action && (
        <div className="keybox">
          <span>API Key</span>
          {secret ? (
            <input
              ref={keyField}
              readOnly
              aria-label="API Key"
              value={secret}
              style={{ width: `calc(${secret.length + 1}ch + 20px)` }}
              onFocus={(e) => e.target.select()}
            />
          ) : (
            <code>••••••••{access.suffix}</code>
          )}
          <button
            title={secret ? "隐藏 API Key" : "显示 API Key"}
            aria-label={secret ? "隐藏 API Key" : "显示 API Key"}
            disabled={busy}
            onClick={async () => {
              choose();
              if (secret) return;
              setBusy(true);
              try {
                show((await auth("reveal", {})).api_key);
              } catch (ex) {
                error(String(ex));
              } finally {
                setBusy(false);
              }
            }}
          >
            <Icon name={secret ? "hide" : "show"} />
          </button>
          {secret && (
            <button
              title="复制 API Key"
              aria-label="复制 API Key"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(secret);
                  notify("已复制");
                } catch {
                  const el = keyField.current;
                  if (!el) return;
                  el.select();
                  notify(
                    document.execCommand("copy")
                      ? "已复制"
                      : "已选中，请手动复制",
                  );
                }
              }}
            >
              <Icon name="copy" />
            </button>
          )}
        </div>
      )}
      {!action && problem && (
        <p role="alert" className="error">
          {problem}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {!action && (
        <div className="buttons">
          {(access.enabled
            ? (["password", "rotate", "disable"] as const)
            : (["enable"] as const)
          ).map((a) => (
            <button
              key={a}
              disabled={busy}
              className={
                a === "disable" ? "danger" : a === "enable" ? "primary" : ""
              }
              onClick={() => choose(a)}
            >
              {actions[a]}
            </button>
          ))}
        </div>
      )}
      {action && (
        <form onSubmit={submit}>
          {action === "rotate" && (
            <p className="warn">
              确认后旧 Key 将立即失效，使用它的客户端需要更新。
            </p>
          )}
          {action === "disable" && (
            <p className="warn">
              关闭后，所有能访问该地址的人都可管理任务。现有 API Key 将作废。
            </p>
          )}
          <div className="grid">
            {action !== "enable" && (
              <label>
                当前 Web 密码
                <input
                  autoComplete="current-password"
                  type="password"
                  name="password"
                  required
                  maxLength={256}
                />
              </label>
            )}
            {(action === "enable" || action === "password") && (
              <>
                <label>
                  新 Web 密码
                  <input
                    autoComplete="new-password"
                    type="password"
                    name="next"
                    required
                    maxLength={256}
                  />
                </label>
                <label>
                  确认 Web 密码
                  <input
                    autoComplete="new-password"
                    type="password"
                    name="confirm"
                    required
                    maxLength={256}
                  />
                </label>
              </>
            )}
          </div>
          {problem && (
            <p role="alert" className="error">
              {problem}
            </p>
          )}
          <div className="buttons">
            <button
              disabled={busy}
              className={action === "disable" ? "danger" : "primary"}
            >
              确认{actions[action]}
            </button>
            <button type="button" disabled={busy} onClick={() => choose()}>
              取消
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
