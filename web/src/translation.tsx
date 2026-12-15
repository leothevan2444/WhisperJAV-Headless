export const languageNames = {
  japanese: "日语",
  korean: "韩语",
  chinese: "中文",
  english: "英语",
  indonesian: "印度尼西亚语",
  portuguese: "葡萄牙语",
  spanish: "西班牙语",
  french: "法语",
  italian: "意大利语",
  thai: "泰语",
};

const processing = [
  ["scene_threshold", "场景分隔阈值（秒）", 1, 300, "any"],
  ["max_batch_size", "每批最多字幕数", 1, 100, 1],
  ["temperature", "Temperature", 0, 2, "any"],
  ["top_p", "Top P", 0, 1, "any"],
] as const;

export function TranslationTuning({
  values,
  change,
  defaults,
}: {
  values: Record<string, any>;
  change: (key: string, value: number | null) => void;
  defaults?: Record<string, any>;
}) {
  return (
    <details className="tuning">
      <summary>高级翻译参数</summary>
      <div className="grid">
        {processing.map(([key, label, min, max, step]) => (
          <label key={key}>
            {label}
            <input
              type="number"
              min={min}
              max={max}
              step={step}
              value={values[key] ?? ""}
              placeholder={
                defaults
                  ? "默认 · " + (defaults[key] ?? "自动")
                  : key === "scene_threshold"
                    ? "60"
                    : key === "max_batch_size"
                      ? "30"
                      : "自动"
              }
              onChange={(e) =>
                change(
                  key,
                  e.target.value === "" ? null : e.target.valueAsNumber,
                )
              }
            />
          </label>
        ))}
      </div>
      <p>
        场景分隔按字幕间隔计算。采样参数留空时沿用默认值，实际支持情况取决于翻译服务。
      </p>
    </details>
  );
}
