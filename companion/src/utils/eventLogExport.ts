import type { ControlLogEntry } from "../types";

/** Formats logs in display order and with the same timestamp and fields as the UI. */
export function formatEventLogs(logs: readonly ControlLogEntry[]): string {
  return logs.map((log) => {
    const date = new Date(log.timestamp);
    const timestamp = Number.isNaN(date.getTime()) ? log.timestamp : date.toLocaleTimeString();
    return `${timestamp} [${log.severity}] [${log.component}] ${log.message}`;
  }).join("\r\n");
}

/** Produces the requested Windows-friendly local-time filename. */
export function createEventLogFilename(date = new Date()): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `event-logs-${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}_${pad(date.getHours())}-${pad(date.getMinutes())}-${pad(date.getSeconds())}.txt`;
}
