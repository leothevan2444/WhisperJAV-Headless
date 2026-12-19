import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

const storageKey = "whisperjav.taskColumns";
export function useColumnOrder(defaults: string[]) {
  const [order, setOrder] = useState<string[]>(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(storageKey) ?? "null");
      if (Array.isArray(stored)) {
        const valid = stored.filter((k) => defaults.includes(k));
        if (valid.includes("elapsed") && !valid.includes("eta"))
          valid.splice(valid.indexOf("elapsed") + 1, 0, "eta");
        return Array.from(new Set([...valid, ...defaults]));
      }
    } catch {
      /* Browser storage may be unavailable. */
    }
    return defaults;
  });
  const [prefs, setPrefs] = useState<{
    widths: Record<string, number>;
    hidden: string[];
  }>(() => {
    try {
      const saved = JSON.parse(
        localStorage.getItem(storageKey + ".view") ?? "null",
      );
      if (saved && Array.isArray(saved.hidden) && saved.widths)
        return {
          ...saved,
          hidden: saved.hidden.filter((k: string) => k !== "name"),
        };
    } catch {}
    return { widths: {}, hidden: [] };
  });
  function persist(next: typeof prefs) {
    setPrefs(next);
    try {
      localStorage.setItem(storageKey + ".view", JSON.stringify(next));
    } catch {}
  }
  const visible = order.filter((k) => !prefs.hidden.includes(k));
  function toggle(key: string) {
    persist({
      ...prefs,
      hidden: visible.includes(key)
        ? [...prefs.hidden, key]
        : prefs.hidden.filter((k) => k !== key),
    });
  }
  const sizes: Record<string, number> = {
    name: 250,
    task_type: 65,
    stage: 150,
    model: 140,
    priority: 72,
    device: 72,
    language: 132,
    progress: 180,
    tags: 130,
    created_at: 168,
  };
  const width = visible.reduce(
    (sum, k) => sum + (prefs.widths[k] ?? sizes[k] ?? 92),
    0,
  );
  function resize(key: string, value: number) {
    persist({
      ...prefs,
      widths: { ...prefs.widths, [key]: Math.max(55, Math.min(950, value)) },
    });
  }
  function handle(key: string) {
    return (
      <span
        className="resize"
        draggable
        onDragStart={(e) => {
          e.preventDefault();
          e.stopPropagation();
        }}
        onDoubleClick={(e) => {
          const th = e.currentTarget.parentElement as HTMLTableCellElement;
          const rows = Array.from(th.closest("table")!.rows);
          const ctx = document.createElement("canvas").getContext("2d")!;
          ctx.font = getComputedStyle(th).font || "14px sans-serif";
          resize(
            key,
            Math.max(
              ...rows.map(
                (row) =>
                  ctx.measureText(row.cells[th.cellIndex].innerText).width + 38,
              ),
            ),
          );
        }}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          e.preventDefault();
          e.stopPropagation();
          const node = e.currentTarget,
            x = e.clientX,
            w = node.parentElement!.offsetWidth;
          node.setPointerCapture(e.pointerId);
          node.onpointermove = (move) => resize(key, w + move.clientX - x);
          node.onlostpointercapture = () => {
            node.onpointermove = null;
          };
        }}
      />
    );
  }
  const [drag, setDrag] = useState<string>();
  const [target, setTarget] = useState<string>();
  function save(keys: string[]) {
    setOrder(keys);
    try {
      localStorage.setItem(storageKey, JSON.stringify(keys));
    } catch {
      /* Keep session order. */
    }
  }
  function move(key: string, to: number) {
    if (to < 0 || to >= visible.length || visible[to] === key) return;
    to = order.indexOf(visible[to]);
    const next = order.filter((k) => k !== key);
    next.splice(to, 0, key);
    save(next);
  }
  function clear() {
    setDrag(undefined);
    setTarget(undefined);
  }
  function header(key: string): React.ThHTMLAttributes<HTMLTableCellElement> {
    return {
      draggable: true,
      title: "拖动调整列顺序，右键打开列菜单",
      onDragStart: (e) => {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", key);
        setDrag(key);
      },
      onDragOver: (e) => {
        if (drag) {
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
          setTarget(key);
        }
      },
      onDrop: (e) => {
        if (drag) {
          e.preventDefault();
          move(drag, visible.indexOf(key));
          clear();
        }
      },
      onDragEnd: clear,
      style: {
        width: prefs.widths[key],
        ...(drag && target === key && drag !== key
          ? {
              boxShadow:
                "inset " +
                (order.indexOf(drag) < order.indexOf(key) ? "-3" : "3") +
                "px 0 var(--blue)",
            }
          : {}),
      },
    };
  }
  return {
    order: visible,
    header,
    handle,
    width,
    move,
    toggle,
    reset: () => {
      save(defaults);
      persist({ hidden: [], widths: {} });
    },
  };
}

export type MenuPosition = { x: number; y: number; anchor: HTMLElement };
export function menuPosition(
  event: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>,
): MenuPosition {
  event.preventDefault();
  const anchor = event.currentTarget;
  const rect = anchor.getBoundingClientRect();
  if ("clientX" in event && (event.clientX || event.clientY))
    return { x: event.clientX, y: event.clientY, anchor };
  return { x: Math.max(4, rect.left) + 12, y: rect.bottom, anchor };
}

export function ContextMenu({
  position,
  label,
  close,
  children,
}: {
  position: MenuPosition;
  label: string;
  close: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current!;
    const place = () => {
      el.style.left =
        Math.max(
          4,
          Math.min(position.x, window.innerWidth - el.offsetWidth - 4),
        ) + "px";
      el.style.top =
        Math.max(
          4,
          Math.min(position.y, window.innerHeight - el.offsetHeight - 4),
        ) + "px";
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(el);
    el.querySelector<HTMLButtonElement>("button:enabled")?.focus({
      preventScroll: true,
    });
    const outside = (ev: Event) => {
      if (!el.contains(ev.target as Node)) close();
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("scroll", outside, true);
    window.addEventListener("resize", close);
    window.addEventListener("blur", close);
    return () => {
      observer.disconnect();
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("scroll", outside, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("blur", close);
    };
  }, [position, close]);
  return (
    <div
      ref={ref}
      role="menu"
      aria-label={label}
      className="contextMenu"
      onContextMenu={(e) => e.preventDefault()}
      onClick={(e) => {
        if ((e.target as Element).closest("button:enabled")) {
          close();
          position.anchor.focus({ preventScroll: true });
        }
      }}
      onKeyDown={(e) => {
        if (["Escape", "Tab"].includes(e.key)) {
          e.preventDefault();
          close();
          position.anchor.focus({ preventScroll: true });
          return;
        }
        if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
        e.preventDefault();
        const buttons = Array.from(
          ref.current!.querySelectorAll<HTMLButtonElement>("button:enabled"),
        );
        const i = buttons.indexOf(document.activeElement as HTMLButtonElement);
        buttons[
          e.key === "Home"
            ? 0
            : e.key === "End"
              ? buttons.length - 1
              : (i + (e.key === "ArrowDown" ? 1 : -1) + buttons.length) %
                buttons.length
        ]?.focus();
      }}
    >
      {children}
    </div>
  );
}
