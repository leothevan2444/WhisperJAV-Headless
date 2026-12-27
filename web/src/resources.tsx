import { useEffect, useState } from "react";

type Dict = Record<string, any>;
export function memory(n?: number) {
  if (n == null) return "—";
  const index = Math.min(
    4,
    Math.floor(Math.log(Math.max(n, 1)) / Math.log(1024)),
  );
  return (
    (n / 1024 ** index).toFixed(index === 0 ? 0 : 2) +
    " " +
    ["B", "KiB", "MiB", "GiB", "TiB"][index]
  );
}
export function cores(n?: number) {
  return n == null ? "—" : n.toFixed(2) + " 核";
}
const io = (n: number) => (n == null ? "—" : memory(n) + "/s");
const percent = (n: number) => (n == null ? "—" : n.toFixed(1) + "%");
const timeAt = (at: number) =>
  new Date(at * 1000).toLocaleTimeString("zh-CN", { hour12: false });
export function ResourceBadge({
  point,
  open,
}: {
  point?: Dict;
  open: () => void;
}) {
  return (
    <button className="resourceBadge" aria-label="资源监控" onClick={open}>
      CPU {cores(point?.cpu_cores)} · 内存 {memory(point?.memory_bytes)}
      {point?.gpu_percent != null && " · GPU " + percent(point.gpu_percent)}
    </button>
  );
}

export function TaskResources({
  task,
  label,
}: {
  task: Dict;
  label: (s: string) => string;
}) {
  if (!task.resources?.length)
    return (
      <p>
        {task.status === "running"
          ? "正在等待进程采样…"
          : "没有资源样本。旧任务或执行时间较短的任务可能没有记录。"}
      </p>
    );
  return (
    <div className="resourceDetail">
      {task.resources.map((attempt: Dict) => (
        <section key={attempt.attempt}>
          <b>
            第 {attempt.attempt} 次执行 · {attempt.total.samples} 次采样
          </b>
          <div className="statsScroll">
            <table>
              <thead>
                <tr>
                  {[
                    "阶段",
                    "平均 CPU",
                    "峰值 CPU",
                    "累计 CPU 秒",
                    "平均内存",
                    "峰值内存",
                    "磁盘读取",
                    "磁盘写入",
                  ].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[attempt.total, ...attempt.stages].map((row: Dict, i) => (
                  <tr key={i}>
                    <td>{i ? label(row.stage) : "合计"}</td>
                    <td>{cores(row.avg_cpu)}</td>
                    <td>{cores(row.peak_cpu)}</td>
                    <td>{row.cpu_seconds.toFixed(2)}</td>
                    <td>{memory(row.avg_rss)}</td>
                    <td>{memory(row.peak_rss)}</td>
                    <td>{memory(row.read_bytes)}</td>
                    <td>{memory(row.write_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
      <p>
        统计任务进程及同一会话的子进程。内存为 RSS
        之和，可能重复计入共享页。共享本地翻译进程的
        CPU、内存和磁盘读写按采样时的参与任务数均摊。短进程或采样之间的峰值可能遗漏。
      </p>
    </div>
  );
}

type Line = { key: string; name: string; color: string };
function Chart({
  lines,
  points,
  format,
  start,
  end,
  gap,
}: {
  lines: Line[];
  points: Dict[];
  format: (n: number) => string;
  start: number;
  end: number;
  gap: number;
}) {
  const [hover, show] = useState<number>();
  const x = (p: Dict) =>
    Math.max(0, (p.at - start) / Math.max(1, end - start)) * 600;
  const high = Math.max(
    0,
    ...lines.flatMap((l) => points.map((p) => p[l.key] ?? 0)),
  );
  const y = (n: number) => 86 - (n / Math.max(0.01, high)) * 80;
  const current =
    hover == null
      ? points.at(-1)
      : points.reduce(
          (best, p) =>
            Math.abs(x(p) - hover) < Math.abs(x(best) - hover) ? p : best,
          points[0],
        );
  return (
    <div className="chart">
      <div>
        {lines.map((l) => (
          <b key={l.key} style={{ color: l.color }}>
            {l.name} {format(current?.[l.key])}
          </b>
        ))}
        <span>{current && timeAt(current.at)}</span>
      </div>
      <svg
        viewBox="0 0 600 90"
        preserveAspectRatio="none"
        role="img"
        aria-label={lines.map((l) => l.name).join("、") + "历史曲线"}
        onPointerMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          show(((e.clientX - r.left) * 600) / r.width);
        }}
        onPointerLeave={() => show(undefined)}
      >
        {[6, 26, 46, 66, 86].map((n) => (
          <path
            d={"M0 " + n + "H600"}
            key={n}
            stroke="#cfdae3"
            strokeWidth=".7"
          />
        ))}
        {lines.map((l) => {
          let last = 0;
          const d = points
            .map((p) => {
              const value = p[l.key];
              if (value == null) {
                last = 0;
                return "";
              }
              const cmd = p.at - last > gap ? "M" : "L";
              last = p.at;
              return cmd + x(p).toFixed(2) + " " + y(value).toFixed(2);
            })
            .join("");
          return (
            <path
              key={l.key}
              d={d}
              fill="none"
              stroke={l.color}
              strokeWidth="1.5"
              vectorEffect="non-scaling-stroke"
            />
          );
        })}
        {current && (
          <>
            <path
              d={"M" + x(current) + " 0V90"}
              stroke="#72899f"
              strokeDasharray="3 2"
            />
            {lines.map(
              (l) =>
                current[l.key] != null && (
                  <circle
                    key={l.key}
                    cx={x(current)}
                    cy={y(current[l.key])}
                    r="2.8"
                    fill={l.color}
                  />
                ),
            )}
          </>
        )}
      </svg>
      <small>
        {timeAt(start)}
        <span>
          图中最大值{" "}
          {points.some((p) => lines.some((l) => p[l.key] != null))
            ? format(high)
            : "—"}
        </span>
        {timeAt(end)}
      </small>
    </div>
  );
}
export function Resources({
  api,
  connected,
  sample,
}: {
  api: (path: string) => Promise<Dict>;
  connected: boolean;
  sample?: Dict;
}) {
  const [minutes, range] = useState(60),
    [data, update] = useState<Dict>(),
    [error, fail] = useState("");
  useEffect(() => {
    let live = true,
      timer: number;
    let points: Dict[] = [];
    async function load() {
      try {
        const after = points.at(-1)?.at ?? 0;
        const response = await api(
          "resources?minutes=" +
            minutes +
            "&after=" +
            Math.max(0, after - (minutes === 60 ? 0 : 60)),
        );
        if (live) {
          const replaceFrom = response.points[0]?.at ?? Infinity;
          points = points
            .filter(
              (p) =>
                p.at >= response.until - minutes * 60 && p.at < replaceFrom,
            )
            .concat(response.points);
          update({ ...response, points });
          fail("");
        }
      } catch (e) {
        if (live) fail(String(e));
      }
      if (live)
        timer = window.setTimeout(
          load,
          document.hidden
            ? 45000
            : connected
              ? 60000
              : minutes === 60
                ? 5000
                : 30000,
        );
    }
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [minutes, connected]);
  useEffect(() => {
    if (!connected || !sample) return;
    update((prev) => {
      if (!prev || prev.latest?.at >= sample.at) return prev;
      const points = prev.resolution
        ? prev.points
        : [
            ...prev.points.filter(
              (p: Dict) => p.at >= sample.at - minutes * 60 && p.at < sample.at,
            ),
            sample,
          ];
      return { ...prev, points, latest: sample, until: sample.at };
    });
  }, [connected, sample, minutes]);
  const p = data?.latest;
  const end = data?.until ?? Date.now() / 1000;
  const chart = {
    points: data?.points ?? [],
    start: end - minutes * 60,
    end,
    gap: data?.resolution ? 120 : Math.max(35, (data?.interval ?? 15) * 2.5),
  };
  return (
    <section className="monitor">
      <div className="tabs">
        {[60, 360, 1440].map((n) => (
          <button
            key={n}
            className={minutes === n ? "chosen" : ""}
            onClick={() => {
              if (n !== minutes) {
                update(undefined);
                range(n);
              }
            }}
          >
            近 {n / 60} 小时
          </button>
        ))}
        <span className="spacer" />
        {minutes === 60 ? "原始采样" : "分钟均值"}
      </div>
      {error && <p className="error">{error}</p>}
      {!data ? (
        <p>正在读取采样…</p>
      ) : (
        <>
          <div className="liveNumbers">
            <span>
              CPU <b>{cores(p?.cpu_cores)}</b> / {cores(p?.cpu_limit)}{" "}
              {p?.cpu_limit &&
                p?.cpu_cores != null &&
                "（" + percent((100 * p.cpu_cores) / p.cpu_limit) + "）"}
            </span>
            <span>
              内存 <b>{memory(p?.memory_bytes)}</b>
              {p?.memory_limit ? " / " + memory(p.memory_limit) : ""}
            </span>
            <span>
              读取 <b>{io(p?.read_bps)}</b>
            </span>
            <span>
              写入 <b>{io(p?.write_bps)}</b>
            </span>
            {p?.gpu_percent != null && (
              <>
                <span>
                  GPU <b>{percent(p.gpu_percent)}</b>
                </span>
                <span>
                  显存 <b>{memory(p.vram_bytes)}</b> / {memory(p.vram_limit)}
                </span>
              </>
            )}
          </div>
          <Chart
            {...chart}
            lines={[{ name: "CPU", key: "cpu_cores", color: "#1565a7" }]}
            format={cores}
          />
          <Chart
            {...chart}
            lines={[
              { name: "容器内存", key: "memory_bytes", color: "#147767" },
            ]}
            format={memory}
          />
          <Chart
            {...chart}
            lines={[
              { name: "读取", key: "read_bps", color: "#3665ae" },
              { name: "写入", key: "write_bps", color: "#a95610" },
            ]}
            format={io}
          />
          {(p?.gpu_percent != null ||
            chart.points.some((v: Dict) => v.gpu_percent != null)) && (
            <>
              <Chart
                {...chart}
                lines={[{ name: "GPU", key: "gpu_percent", color: "#7452a0" }]}
                format={percent}
              />
              <Chart
                {...chart}
                lines={[{ name: "显存", key: "vram_bytes", color: "#147767" }]}
                format={memory}
              />
            </>
          )}
          <p>
            CPU、内存和磁盘 I/O 来自容器，内存包含文件缓存。GPU
            统计可见设备整体。移入曲线查看采样值，缺少数据时显示「—」。
          </p>
        </>
      )}
    </section>
  );
}
