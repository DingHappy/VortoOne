import { execFileSync } from "node:child_process";
import {
  copyFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync,
  readFileSync, renameSync, rmSync, writeFileSync,
} from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";
import { checkStableConfig, digestFile, portableResources } from "./desktop-dev-model.mjs";
import { png, render, resize } from "../packages/ui/scripts/app-icons/raster.mjs";
import { APP_ICON_IDS, SCENES, tiled } from "../packages/ui/scripts/app-icons/scenes.mjs";

const repo = fileURLToPath(new URL("../..", import.meta.url));
const tauri = join(repo, "frontend", "apps", "desktop-dev", "src-tauri");
const releaseDir = join(tauri, "target", "release");
const stableDir = join(releaseDir, "channel", "stable");
const testIdentity = {
  name: "VortoOne.StoreTest",
  publisher: "CN=VortoOne MSIX Test",
  publisherDisplayName: "VortoOne MSIX Test",
};
const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));
const xml = (value) => value.replaceAll("&", "&amp;").replaceAll('"', "&quot;")
  .replaceAll("<", "&lt;").replaceAll(">", "&gt;");

export function msixVersion(productVersion) {
  if (!/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(productVersion)) {
    throw new Error("MSIX requires an x.y.z product version");
  }
  const [major, minor, patch] = productVersion.split(".").map(Number);
  // The Store reserves the fourth part and requires a nonzero first part.
  const version = [major + 1, minor, patch, 0];
  if (version.some((part) => part > 65535)) throw new Error("MSIX version component exceeds 65535");
  return version.join(".");
}

export function storeIdentity(env, test) {
  if (test) return testIdentity;
  const identity = {
    name: env.VORTOONE_STORE_PACKAGE_NAME,
    publisher: env.VORTOONE_STORE_PUBLISHER,
    publisherDisplayName: env.VORTOONE_STORE_PUBLISHER_DISPLAY_NAME,
  };
  if (!/^[a-z0-9.-]{3,50}$/i.test(identity.name ?? "") ||
      identity.name.toLowerCase() === testIdentity.name.toLowerCase() ||
      !identity.publisher?.startsWith("CN=") || !identity.publisher.slice(3).trim() ||
      !identity.publisherDisplayName?.trim()) {
    throw new Error("Set the package name, publisher and publisher display name from Partner Center");
  }
  return identity;
}

export function appxManifest(identity, version, executable, displayName) {
  return `<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
    xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
    xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10"
    xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
    IgnorableNamespaces="uap10 rescap">
  <Identity Name="${xml(identity.name)}" Publisher="${xml(identity.publisher)}"
      Version="${xml(version)}" ProcessorArchitecture="x64" />
  <Properties>
    <DisplayName>${xml(displayName)}</DisplayName>
    <PublisherDisplayName>${xml(identity.publisherDisplayName)}</PublisherDisplayName>
    <Description>VortoOne desktop with a bundled local backend</Description>
    <Logo>Assets\\StoreLogo.png</Logo>
  </Properties>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0" />
  </Dependencies>
  <Resources>
    <Resource Language="en-US" />
    <Resource Language="zh-Hans" />
  </Resources>
  <Applications>
    <Application Id="VortoOne" Executable="${xml(executable)}"
        uap10:RuntimeBehavior="packagedClassicApp" uap10:TrustLevel="mediumIL">
      <uap:VisualElements DisplayName="${xml(displayName)}" Description="VortoOne desktop"
          Square44x44Logo="Assets\\Square44x44Logo.png" Square150x150Logo="Assets\\Square150x150Logo.png"
          BackgroundColor="transparent" />
    </Application>
  </Applications>
  <Capabilities>
    <rescap:Capability Name="runFullTrust" />
  </Capabilities>
</Package>
`;
}

function packTool() {
  const sdk = join(process.env["ProgramFiles(x86)"], "Windows Kits", "10", "bin");
  const tool = readdirSync(sdk)
    .filter((version) => /^10\.\d+\.\d+\.\d+$/.test(version))
    .sort((a, b) => b.localeCompare(a, "en", { numeric: true }))
    .map((version) => join(sdk, version, "x64", "makeappx.exe"))
    .find(existsSync);
  if (!tool) throw new Error("Install a Windows SDK with MakeAppx.exe");
  return tool;
}

function build(test) {
  if (process.platform !== "win32" || process.arch !== "x64") {
    throw new Error("Run the MSIX builder on native Windows x64 after building the stable Windows installer");
  }
  const identity = storeIdentity(process.env, test);
  const config = checkStableConfig(readJson(join(tauri, "tauri.stable.conf.json")));
  const receipt = readJson(join(stableDir, "windows-x64", "desktop-release.json"));
  const commit = execFileSync("git", ["rev-parse", "HEAD"], { cwd: repo, encoding: "utf8" }).trim();
  if (receipt.channel !== "stable" || receipt.platform !== "windows-x64" ||
      receipt.version !== config.version || receipt.commit !== commit ||
      receipt.runtime?.runtimeEnvironment !== "managed" ||
      receipt.runtime?.pythonProvenance?.verifiedArchive !== true) {
    throw new Error("Build the stable NSIS installer from this commit before packaging MSIX");
  }

  const output = join(stableDir, test ? "windows-store-test" : "windows-store-x64");
  const version = msixVersion(config.version);
  const executable = `${config.mainBinaryName}.exe`;
  const displayName = test ? "VortoOne MSIX Test" : config.productName;
  const filename = `${test ? "VortoOne_StoreTest" : "VortoOne_Store"}_${config.version}_x64.msix`;
  const scratch = mkdtempSync(join(stableDir, "msix-"));
  try {
    const payload = join(scratch, "package");
    const assets = join(payload, "Assets");
    mkdirSync(assets, { recursive: true });
    copyFileSync(join(releaseDir, executable), join(payload, executable));
    for (const [source, target] of Object.entries(portableResources(join(repo, "desktop", "target")))) {
      cpSync(resolve(tauri, source), join(payload, target), { recursive: true });
    }
    const icon = render(256, tiled(SCENES[APP_ICON_IDS[0]].light()), { k: 4 });
    for (const [name, size] of [["Square44x44Logo", 44], ["Square150x150Logo", 150], ["StoreLogo", 50]]) {
      writeFileSync(join(assets, `${name}.png`), png(resize(icon, size)));
    }
    const tool = packTool();
    function pack(name, packageVersion) {
      writeFileSync(join(payload, "AppxManifest.xml"), appxManifest(identity, packageVersion, executable, displayName));
      const path = join(scratch, name);
      execFileSync(tool, ["pack", "/d", payload, "/p", path], { stdio: "inherit" });
      return { package: name, packageVersion, sha256: digestFile(path) };
    }
    const original = pack(filename, version);
    const upgrade = test ? pack(filename.replace(".msix", "_upgrade.msix"), version.replace(/\.0$/, ".1")) : null;
    mkdirSync(output, { recursive: true });
    const packages = upgrade ? [original, upgrade] : [original];
    for (const entry of packages) {
      renameSync(join(scratch, entry.package), join(output, entry.package));
    }
    writeFileSync(join(output, "SHA256SUMS"), packages.map((entry) => `${entry.sha256}  ${entry.package}\n`).join(""));
    writeFileSync(join(output, "desktop-store.json"), JSON.stringify({
      channel: test ? "store-test" : "store",
      version: config.version,
      packageName: identity.name,
      publisher: identity.publisher,
      ...original,
      ...(upgrade ? { upgrade } : {}),
      commit,
    }, null, 2) + "\n");
    console.log(`Built ${join(output, filename)}`);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const args = process.argv.slice(2);
  if (args.length > 1 || (args.length === 1 && args[0] !== "--test")) {
    throw new Error("Usage: node frontend/scripts/bundle-desktop-store.mjs [--test]");
  }
  build(args[0] === "--test");
}
