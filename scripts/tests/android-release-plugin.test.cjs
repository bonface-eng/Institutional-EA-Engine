const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const withAndroidReleaseMetadata = require("../../apps/mobile/plugins/withAndroidReleaseMetadata.cjs");

test("Android config plugin writes the requested version and production cleartext policy", async () => {
  const projectRoot = path.resolve("apps/mobile");
  const config = withAndroidReleaseMetadata({
    version: "1.3.9",
    android: { versionCode: 1003009 },
    mods: {},
    modRequest: { projectRoot },
  });
  const gradleInput = {
    ...config,
    modRequest: { projectRoot },
    modResults: { contents: "defaultConfig {\n  versionCode 1\n  versionName \"1.0\"\n}" },
  };
  const gradleOutput = await config.mods.android.appBuildGradle(gradleInput);
  assert.match(gradleOutput.modResults.contents, /versionCode 1003009/);
  assert.match(gradleOutput.modResults.contents, /versionName "1\.3\.9"/);

  const manifestInput = {
    ...config,
    modRequest: { projectRoot },
    modResults: { manifest: { application: [{ $: { "android:name": ".MainApplication" } }] } },
  };
  const manifestOutput = await config.mods.android.manifest(manifestInput);
  assert.equal(manifestOutput.modResults.manifest.application[0].$["android:usesCleartextTraffic"], "false");
});
