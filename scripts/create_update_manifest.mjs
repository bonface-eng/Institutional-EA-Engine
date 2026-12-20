import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const root = process.cwd();
const version = JSON.parse(fs.readFileSync(path.join(root, "release-version.json"), "utf8")).version;
const changelog = fs.readFileSync(path.join(root, "CHANGELOG.md"), "utf8");
const heading = new RegExp(`^## \\[${version.replaceAll(".", "\\.")}\\] - .+$`, "m");
const match = heading.exec(changelog);
if (!match) throw new Error(`CHANGELOG.md must contain a release entry for ${version}`);
const rest = changelog.slice(match.index + match[0].length);
const notes = rest.split(/^## /m)[0].replace(/^\s*#+\s*/gm, "").trim();
if (!notes) throw new Error(`CHANGELOG.md entry for ${version} is empty`);
const releaseTag = process.env.RELEASE_TAG || `v${version}`;
if (releaseTag !== `v${version}`) throw new Error(`Release tag ${releaseTag} does not match canonical version v${version}`);
const privatePem = process.env.UPDATE_SIGNING_PRIVATE_KEY;
const publicKey = process.env.UPDATE_SIGNING_PUBLIC_KEY;
if (!privatePem || !publicKey) throw new Error("UPDATE_SIGNING_PRIVATE_KEY and UPDATE_SIGNING_PUBLIC_KEY CI secrets are required");
const privateKey = crypto.createPrivateKey(privatePem);
const derivedPublicKey = crypto.createPublicKey(privateKey).export({ format: "der", type: "spki" }).subarray(-32).toString("base64");
if (derivedPublicKey !== publicKey.replace(/\s/g, "")) throw new Error("The configured Ed25519 public and private keys do not match");
const artifactsDir = path.resolve(process.argv[2] || "release-artifacts");
const assetNames = {
  windows: "InstitutionalEA-Setup.exe",
  android: "InstitutionalEA.apk",
  macos: "InstitutionalEA.dmg",
  web: `InstitutionalEA-Web-${version}.tar.gz`,
};
const platforms = {};
for (const [platform, name] of Object.entries(assetNames)) {
  const file = path.join(artifactsDir, name);
  if (!fs.existsSync(file)) continue;
  const bytes = fs.readFileSync(file);
  platforms[platform] = {
    download_url: `https://github.com/gackstone/Institutional-EA/releases/download/${releaseTag}/${name}`,
    sha256: crypto.createHash("sha256").update(bytes).digest("hex"),
    size_bytes: bytes.length,
  };
}
if (!platforms.android) throw new Error("Release requires an Android APK artifact");
const date = process.env.RELEASED_AT || new Date().toISOString();
const manifest = {
  version,
  min_supported_version: process.env.MIN_SUPPORTED_VERSION || "1.0.0",
  released_at: date,
  channel: "stable",
  release_notes: notes.slice(0, 4000),
  critical: process.env.UPDATE_CRITICAL === "true",
  platforms,
  signature_algorithm: "Ed25519",
};
const stable = (value) => Array.isArray(value) ? `[${value.map(stable).join(",")}]` :
  value && typeof value === "object" ? `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stable(value[key])}`).join(",")}}` : JSON.stringify(value);
manifest.signature = crypto.sign(null, Buffer.from(stable(manifest)), privateKey).toString("base64");
fs.writeFileSync(path.join(artifactsDir, "latest.json"), `${JSON.stringify(manifest, null, 2)}\n`, { mode: 0o600 });
console.log(`Created signed latest.json for ${version} (${Object.keys(platforms).join(", ")})`);
