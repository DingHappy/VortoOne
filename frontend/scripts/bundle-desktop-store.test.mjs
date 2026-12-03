import assert from "node:assert/strict";
import { test } from "node:test";
import { appxManifest, msixVersion, storeIdentity } from "./bundle-desktop-store.mjs";

test("Store versions sort in the same order as stable product versions", () => {
  assert.equal(msixVersion("0.3.21"), "1.3.21.0");
  assert.equal(msixVersion("1.0.0"), "2.0.0.0");
  assert.throws(() => msixVersion("0.3.21-dev.1"), /x.y.z/);
  assert.throws(() => msixVersion("65535.0.0"), /65535/);
  assert.throws(() => msixVersion("0.65536.0"), /65535/);
});

test("submission requires the Partner Center identity and rejects the test name", () => {
  assert.throws(() => storeIdentity({}, false), /Partner Center/);
  const env = {
    VORTOONE_STORE_PACKAGE_NAME: "Publisher.VortoOne",
    VORTOONE_STORE_PUBLISHER: "CN=Partner Center",
    VORTOONE_STORE_PUBLISHER_DISPLAY_NAME: "Vorto & Team",
  };
  const submission = storeIdentity(env, false);
  const disposable = storeIdentity(env, true);
  assert.notEqual(submission.name, disposable.name);
  assert.throws(() => storeIdentity({ ...env, VORTOONE_STORE_PACKAGE_NAME: disposable.name }, false), /Partner Center/);
  const manifest = appxManifest(submission, "1.3.21.0", "vortoone.exe", "VortoOne");
  assert.match(manifest, /Name="Publisher\.VortoOne" Publisher="CN=Partner Center"/);
  assert.match(manifest, /<PublisherDisplayName>Vorto &amp; Team<\/PublisherDisplayName>/);
  assert.match(manifest, /Executable="vortoone\.exe"/);
  assert.match(manifest, /uap10:RuntimeBehavior="packagedClassicApp" uap10:TrustLevel="mediumIL"/);
  assert.match(manifest, /<rescap:Capability Name="runFullTrust"/);
});
