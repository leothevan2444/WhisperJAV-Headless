export type TagIndex = {
  untagged: number;
  items: { name: string; count: number }[];
};

export function parseTags(value: string) {
  return Array.from(
    new Set(
      value
        .split(/[,，]/)
        .map((t) => t.trim())
        .filter(Boolean),
    ),
  );
}

export function TagInput({
  value,
  change,
  index,
}: {
  value: string;
  change: (v: string) => void;
  index: TagIndex;
}) {
  const selected = parseTags(value);
  const choices = index.items.filter((t) => !selected.includes(t.name));
  return (
    <div className="tagInput">
      <label>
        任务标签
        <input
          value={value}
          onChange={(e) => change(e.target.value)}
          placeholder="输入标签，多个标签用逗号分隔"
        />
      </label>
      {selected.length > 0 && (
        <div className="tagChoices">
          {selected.map((name) => (
            <button
              type="button"
              key={name}
              aria-label={"移除标签 " + name}
              onClick={() =>
                change(selected.filter((t) => t !== name).join(", "))
              }
            >
              {name} ×
            </button>
          ))}
          <button type="button" onClick={() => change("")}>
            清空标签
          </button>
        </div>
      )}
      {choices.length > 0 && (
        <div className="tagChoices">
          已有标签
          {choices.map(({ name }) => (
            <button
              type="button"
              key={name}
              onClick={() => change([...selected, name].join(", "))}
            >
              {name}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
