import assert from "node:assert/strict";
import test from "node:test";
import { createEventLogFilename, formatEventLogs } from "../eventLogExport.ts";
import type { ControlLogEntry } from "../../types/index.ts";

const entries: ControlLogEntry[] = [
  { id: "one", timestamp: "not-a-date", severity: "INFO", component: "Engine", message: "Started" },
  { id: "two", timestamp: "not-a-date", severity: "ERROR", component: "Risk", message: "Stopped" },
];

test("formats event logs in display order with CRLF line endings", () => {
  assert.equal(formatEventLogs(entries), "not-a-date [INFO] [Engine] Started\r\nnot-a-date [ERROR] [Risk] Stopped");
});

test("creates the local-time Windows filename", () => {
  const date = new Date(2026, 0, 2, 3, 4, 5);
  assert.equal(createEventLogFilename(date), "event-logs-2026-01-02_03-04-05.txt");
});
