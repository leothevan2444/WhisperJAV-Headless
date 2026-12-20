import { useEffect, useState } from "react";
import { memory, cores } from "./resources";
type Dict = Record<string, any>;
export function Statistics({
  api,
  duration,
  label,
}: {
  api: (path: string) => Promise<Dict>;
  duration: (seconds: number | null) => string;
  label: (s: string) => string;
}) {
  const [days, setDays] = useState(7),
    [data, setData] = useState<Dict>(),
    [err, fail] = useState(""),
    [tick, refresh] = useState(0);
  useEffect(() => {
    let live = true;
    setData(undefined);
    fail("");
    api(
      "statistics?days=" + days + "&offset=" + -new Date().getTimezoneOffset(),
    )
      .then((d) => {
        if (live) setData(d);
      })
      .catch((e) => {
        if (live) fail(String(e));
      });
    return () => {
      live = false;
    };
  }, [days, tick]);
  const number = (v: number | null, unit = "") =>
    v == null ? "—" : v.toFixed(2) + unit;
  return (
    <section className="statsView">
      <div className="tabs">
        {[1, 7, 30, 0].map((n) => (
          <button
            key={n}
            className={days === n ? "chosen" : ""}
            onClick={() => setDays(n)}
          >
            {n === 1 ? "今日" : n ? "近 " + n + " 天" : "全部历史"}
          </button>
        ))}
        <span className="spacer" />
        <button onClick={() => refresh(tick + 1)}>刷新统计</button>
      </div>
      {err ? (
        <p className="error">{err}</p>
      ) : !data ? (
        <p>正在统计…</p>
      ) : (
        <>
          <dl>
            {Object.entries({
              成功: data.counts.succeeded ?? 0,
              失败: data.counts.failed ?? 0,
              取消: data.counts.canceled ?? 0,
              失败率:
                data.failure_rate == null
                  ? "—"
                  : number(data.failure_rate * 100, "%"),
              平均排队: duration(data.mean_wait_seconds),
              已转写媒体: duration(data.media_seconds),
              平均转写速度: number(data.speed, "×"),
              并发吞吐: number(data.throughput, "×"),
              实时因子: number(data.rtf),
              已翻译字幕: data.translated_lines + " 条",
              翻译速度: number(data.lines_per_minute, " 条/分"),
            }).map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
          <h3>按执行配置统计</h3>
          <div className="statsScroll">
            <table>
              <thead>
                <tr>
                  {[
                    "流水线 / 服务",
                    "模型",
                    "设备 / 目标",
                    "线程",
                    "峰值并发",
                    "任务",
                    "平均速度",
                    "吞吐",
                    "采样任务",
                    "平均 CPU",
                    "峰值 CPU",
                    "平均 RSS",
                    "峰值 RSS",
                    "核时 / 媒体小时",
                  ].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.groups.map((g: Dict, i: number) => (
                  <tr key={i}>
                    {[
                      g.engine,
                      g.model,
                      g.device_or_target,
                      g.threads,
                      g.parallel,
                      g.count,
                      number(
                        g.speed,
                        g.phase === "translation" ? " 条/分" : "×",
                      ),
                      number(
                        g.throughput,
                        g.phase === "translation" ? " 条/分" : "×",
                      ),
                      g.resources?.tasks ?? 0,
                      cores(g.resources?.avg_cpu),
                      cores(g.resources?.peak_cpu),
                      memory(g.resources?.avg_rss),
                      memory(g.resources?.peak_rss),
                      number(g.resources?.cpu_per_media_hour),
                    ].map((v, j) => (
                      <td key={j}>{v ?? "—"}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            资源列仅汇总有采样的成功任务。峰值为单项任务最高采样值，平均值按采样时长加权。
          </p>
          <h3>预计剩余时间 · 平均绝对误差</h3>
          {Object.entries({
            task: "整项任务",
            transcription: "转写阶段",
            translation: "翻译阶段",
          }).map(([k, l]) => {
            const s = data.eta_errors[k];
            return (
              <p key={k}>
                {l}　
                {s
                  ? number(s.mean_absolute_seconds, " 秒") +
                    "（" +
                    s.samples +
                    " 个样本）"
                  : "暂无样本"}
              </p>
            );
          })}
          {Object.keys(data.errors).length > 0 && (
            <>
              <h3>失败原因</h3>
              {Object.entries(data.errors).map(([k, n]) => (
                <p key={k}>
                  {label(k)} · {String(n)} 项
                </p>
              ))}
            </>
          )}
          <p>
            按本地结束日期统计保留任务的最后一次尝试。速度仅统计成功且工作量已知的阶段。并发吞吐按重叠时间合并计算，不含空闲时间。失败率不含取消。
          </p>
        </>
      )}
    </section>
  );
}
