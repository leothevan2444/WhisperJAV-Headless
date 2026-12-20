import { useEffect, useEffectEvent, useState } from "react";

type Dict = Record<string, any>;
const changes = [
  "task.created",
  "task.started",
  "task.stage_changed",
  "task.updated",
  "task.paused",
  "task.resumed",
  "task.retried",
  "task.deleted",
  "task.succeeded",
  "task.failed",
  "task.canceled",
  "transcription.completed",
  "translation.completed",
  "scheduler.changed",
  "settings.changed",
];
const samples = ["task.progress", "service.status", "resources.sample"];
const query = new URLSearchParams();
for (const name of [...changes, ...samples]) query.append("event", name);

export function useTaskEvents(
  enabled: boolean,
  onChange: (ids: Set<string>) => void,
  onSample: (data: Dict) => void,
) {
  const [connected, setConnected] = useState(false);
  const changed = useEffectEvent(onChange);
  const sample = useEffectEvent(onSample);
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      setConnected(false);
      return;
    }
    let source: EventSource, retry: number, batch: number | undefined;
    const ids = new Set<string>();
    function schedule(message: Event) {
      const data = JSON.parse((message as MessageEvent).data);
      if (data.task_id) ids.add(data.task_id);
      if (batch !== undefined) return;
      batch = window.setTimeout(() => {
        batch = undefined;
        if (!document.hidden) changed(ids);
        ids.clear();
      }, 250);
    }
    function connect() {
      source = new EventSource("/api/v1/events?" + query);
      // REST snapshots on ready also cover resets and missed volatile samples.
      source.addEventListener("stream.ready", () => {
        setConnected(true);
        changed(new Set());
      });
      source.addEventListener("stream.reset", () => setConnected(false));
      for (const name of changes) source.addEventListener(name, schedule);
      for (const name of samples)
        source.addEventListener(name, (event) => {
          if (!document.hidden)
            sample(JSON.parse((event as MessageEvent).data));
        });
      source.onerror = () => {
        setConnected(false);
        // Native reconnect keeps Last-Event-ID. HTTP errors may close permanently.
        if (source.readyState === EventSource.CLOSED)
          retry = window.setTimeout(connect, 15000);
      };
    }
    connect();
    return () => {
      source.close();
      clearTimeout(retry);
      clearTimeout(batch);
    };
  }, [enabled]);
  return connected;
}

export function withProgress(row: Dict | undefined, event: Dict) {
  if (
    !row ||
    row.id !== event.task_id ||
    row.attempt !== event.attempt ||
    row.status !== "running" ||
    row.stage !== event.stage
  )
    return row;
  return { ...row, progress: event.progress };
}

export function advance(row: Dict | undefined) {
  if (
    !row ||
    (row.status !== "running" && !(row.status === "queued" && row.started_at))
  )
    return row;
  const progress = { ...row.progress };
  progress.elapsed_seconds++;
  for (const k of ["eta_seconds", "task_eta_seconds"])
    progress[k] = progress[k] > 1 ? progress[k] - 1 : null;
  if (progress.task_eta_seconds == null)
    progress.estimated_completion_at = null;
  return { ...row, progress };
}
