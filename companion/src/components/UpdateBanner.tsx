import React, { useEffect, useState } from "react";
import { ControlStatusPayload } from "../types";

const SNOOZE_KEY = "iea_update_snooze_v1";
const allowedDownload = (value?: string) => {
  try {
    const url = new URL(value || "");
    return url.protocol === "https:" && ["github.com", "arcadefx.live"].includes(url.hostname) && !url.username && !url.password;
  } catch { return false; }
};

export const UpdateBanner: React.FC<{ status: ControlStatusPayload | null }> = ({ status }) => {
  const update = status?.mt5?.update_status;
  const [now, setNow] = useState(Date.now());
  const [showNotes, setShowNotes] = useState(false);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  if (!update?.manifest_verified || !update.update_available || !update.latest_version ||
      !allowedDownload(update.download_url) || !/^[a-f0-9]{64}$/i.test(update.sha256 || "")) return null;
  const mandatory = Boolean(update.critical || update.mandatory);
  let snoozed = false;
  try {
    const raw = localStorage.getItem(SNOOZE_KEY);
    const saved = raw ? JSON.parse(raw) : null;
    snoozed = !mandatory && saved?.version === update.latest_version && Number(saved.until) > now;
  } catch { /* Ignore unavailable or stale preference storage. */ }
  if (snoozed) return null;
  const remind = () => {
    if (mandatory) return;
    try { localStorage.setItem(SNOOZE_KEY, JSON.stringify({ version: update.latest_version, until: Date.now() + 86_400_000 })); } catch {}
    setNow(Date.now());
  };
  return <section role="status" aria-live="polite" className={`mx-4 mt-3 rounded-xl border px-4 py-3 text-sm shrink-0 ${mandatory ? "bg-iea-dangerSoft border-iea-dangerBorder" : "bg-iea-accentSoft border-iea-accentBorder"}`}>
    <div className="flex flex-wrap items-center gap-3">
      <strong className="text-iea-textPrimary">{mandatory ? "Important update required" : `Update available: v${update.latest_version} (you have v${update.current_version || status?.mt5?.service_version || "unknown"})`}</strong>
      <button type="button" onClick={() => { if (allowedDownload(update.download_url)) window.open(update.download_url, "_blank", "noopener,noreferrer"); }} className="iea-pill-control px-3 py-1 font-semibold">Download</button>
      <button type="button" onClick={() => setShowNotes((value) => !value)} className="iea-pill-control px-3 py-1">What's new</button>
      {!mandatory && <button type="button" onClick={remind} className="iea-pill-control px-3 py-1">Remind me later</button>}
      <span className="text-[10px] font-mono text-iea-textSecondary">SHA-256 {update.sha256}</span>
    </div>
    {showNotes && <p className="mt-2 whitespace-pre-wrap text-xs text-iea-textSecondary">{update.release_notes || "Release notes are not available."}</p>}
  </section>;
};
