import { useEffect, useState } from "react";

export function useSettingsNotice(active = true) {
  const [notice, set] = useState<{ message?: string; error?: string }>();
  useEffect(() => {
    if (!notice) return;
    if (!active) {
      set(undefined);
      return;
    }
    const timer = window.setTimeout(() => set(undefined), 5000);
    return () => window.clearTimeout(timer);
  }, [notice, active]);

  return {
    ...notice,
    clear: () => set(undefined),
    report: (message: string) => set({ message }),
    fail: (error: string) => set({ error }),
  };
}
