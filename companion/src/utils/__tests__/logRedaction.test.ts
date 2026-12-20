import test from "node:test";
import assert from "node:assert/strict";
import { redactLogText, redactLogValue } from "../logRedaction.ts";

test("redactLogText removes credentials and masks labelled account numbers", () => {
  const clean = redactLogText(
    'Authorization: Bearer abc.def.token api_key=sk_live_123 password="p a s s" account_number=123456789 login 987654321'
  );
  assert.doesNotMatch(clean, /abc\.def|sk_live|p a s s|123456789|987654321/);
  assert.match(clean, /Authorization: \[REDACTED\]/);
  assert.match(clean, /account_number=\*\*\*\*6789/);
  assert.match(clean, /login \*\*\*\*4321/);
});

test("redactLogValue sanitizes nested objects and arrays", () => {
  const clean = redactLogValue({
    message: "refresh_token=abc123",
    account_number: "001234567",
    nested: [{ Authorization: "Bearer top.secret" }],
  });
  assert.equal(clean.message, "refresh_token=[REDACTED]");
  assert.equal(clean.account_number, "****4567");
  assert.equal(clean.nested[0].Authorization, "[REDACTED]");
  assert.doesNotMatch(JSON.stringify(clean), /abc123|top\.secret|001234567/);
});
