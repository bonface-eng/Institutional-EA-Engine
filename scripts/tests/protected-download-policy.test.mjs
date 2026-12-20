import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { isEligibleDownloadSubscription, isSafePrivateObjectPath } from "../../supabase/functions/_shared/downloadPolicy.mjs";

const NOW = Date.parse("2026-12-04T00:00:00.000Z");

test("only active subscriptions with a future valid expiry are eligible for downloads", () => {
  assert.equal(isEligibleDownloadSubscription({ status: "active", expires_at: "2026-12-05T00:00:00.000Z" }, NOW), true);
  assert.equal(isEligibleDownloadSubscription({ status: "active", expires_at: "2026-12-04T00:00:00.000Z" }, NOW), false);
  assert.equal(isEligibleDownloadSubscription({ status: "active", expires_at: "invalid" }, NOW), false);
  assert.equal(isEligibleDownloadSubscription({ status: "active", expires_at: null }, NOW), false);
  assert.equal(isEligibleDownloadSubscription({ status: "payment_under_review", expires_at: "2027-01-01T00:00:00.000Z" }, NOW), false);
  assert.equal(isEligibleDownloadSubscription(null, NOW), false);
});

test("private release paths reject absolute paths and traversal", () => {
  assert.equal(isSafePrivateObjectPath("InstitutionalEA-Setup.exe"), true);
  assert.equal(isSafePrivateObjectPath("releases/1.3.10/InstitutionalEA.apk"), true);
  assert.equal(isSafePrivateObjectPath("/InstitutionalEA-Setup.exe"), false);
  assert.equal(isSafePrivateObjectPath("../outside.exe"), false);
  assert.equal(isSafePrivateObjectPath("releases/../outside.exe"), false);
  assert.equal(isSafePrivateObjectPath("releases\\outside.exe"), false);
  assert.equal(isSafePrivateObjectPath(null), false);
});

test("protected download endpoint authenticates before issuing short-lived private links", () => {
  const endpointPath = fileURLToPath(new URL("../../supabase/functions/protected-installer-download/index.ts", import.meta.url));
  const configPath = fileURLToPath(new URL("../../supabase/config.toml", import.meta.url));
  const source = readFileSync(endpointPath, "utf8");
  const config = readFileSync(configPath, "utf8");
  const authCheck = source.indexOf("requireAuthenticatedUser(req)");
  const signedLink = source.indexOf("createSignedUrl(");
  assert.ok(authCheck >= 0 && signedLink > authCheck);
  assert.match(config, /\[functions\.protected-installer-download\][\s\S]*?verify_jwt\s*=\s*false/);
  assert.ok(source.includes('"Cache-Control": "no-store, private"'));
  assert.match(source, /\r?\n\s*60,\r?\n/);
  assert.match(source, /registry\.find\(\(item\) => item\.id === body\.platform\)/);
  assert.doesNotMatch(source, /body\.objectPath|body\.downloadUrl/);
});
