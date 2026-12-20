const SECRET_KEY = /(?:api[_-]?key|token|auth(?:orization)?|password|passwd|secret|private[_-]?key)/i;

/** Redacts credentials and account identifiers before logs leave the app. */
export function redactLogText(input: string): string {
  let text = String(input ?? "");
  // Authorization headers and bearer credentials (including accidental raw tokens).
  text = text.replace(/\bBearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [REDACTED]");
  text = text.replace(/\b(Basic)\s+[A-Za-z0-9+/=]+/gi, "$1 [REDACTED]");
  // Key/value secrets in JSON, query strings, headers, and plain text.
  text = text.replace(
    /(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|device[_-]?token|token|authorization|password|passwd|secret|client[_-]?secret|private[_-]?key)["']?\s*[:=]\s*)(["'])(.*?)\2/gi,
    "$1[REDACTED]"
  );
  text = text.replace(
    /(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|device[_-]?token|token|authorization|password|passwd|secret|client[_-]?secret|private[_-]?key)["']?\s*[:=]\s*["']?)([^\s,"';&}]+)/gi,
    "$1[REDACTED]"
  );
  // Mask account values while retaining their last four digits for support correlation.
  text = text.replace(
    /(["']?(?:account(?:[_ -]?number)?|login)["']?\s*[:=]\s*["']?)(\d{5,})(?=["'\s,;&}]|$)/gi,
    (_match, prefix: string, value: string) => `${prefix}****${value.slice(-4)}`
  );
  // Common labelled MT5 login/account forms.
  text = text.replace(/\b(account|login)\s+#?(\d{5,})/gi, (_match, label: string, value: string) => `${label} ****${value.slice(-4)}`);
  return text;
}

/** Structured log records are sanitized without dropping useful diagnostics. */
export function redactLogValue<T>(value: T): T {
  if (typeof value === "string") return redactLogText(value) as T;
  if (Array.isArray(value)) return value.map((item) => redactLogValue(item)) as T;
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      out[key] = SECRET_KEY.test(key)
        ? "[REDACTED]"
        : /account(?:[_ -]?number)?|login/i.test(key) && /^\d{5,}$/.test(String(item ?? ""))
        ? `****${String(item).slice(-4)}`
        : redactLogValue(item);
    }
    return out as T;
  }
  return value;
}
