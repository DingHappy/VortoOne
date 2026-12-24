import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { dirname, extname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { RUNTIME_DIR_NAME, filesBelow, runtimeExecutableName, sha256Tree, treeSize } from "./runtime-tree.mjs";
import { verifyDirectCapabilities } from "./direct-capabilities.mjs";
import { ensureSidecarEnvironment } from "./sidecar-environment.mjs";
import { installSpeechFfmpeg } from "./speech-ffmpeg.mjs";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(desktopRoot, "..");
const targetRoot = join(desktopRoot, "target");

function output(command, args) {
  const result = spawnSync(command, args, {
    cwd: repoRoot,
    encoding: "utf8",
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`${command} ${args.join(" ")} failed\n${result.stderr || result.stdout}`);
  }
  return (result.stdout || result.stderr || "").trim();
}

function sha256File(path) {
  return createHash("sha256").update(readFileSync(path)).digest("hex");
}

function sourceFiles(path) {
  if (!statSync(path).isDirectory()) return [path];
  return readdirSync(path, { withFileTypes: true })
    .filter((entry) => entry.name !== "__pycache__" && entry.name !== ".DS_Store")
    .flatMap((entry) => sourceFiles(join(path, entry.name)))
    .filter((entry) => extname(entry) !== ".pyc");
}

const targetTriple = output("rustc", ["--print", "host-tuple"]);
const extension = process.platform === "win32" ? ".exe" : "";
// onedir：可执行文件 + _internal/ 放在固定目录，作为 Tauri resources 打进 App。
// 不用 one-file——它每次启动都要把整个 Python 环境解压到临时目录，实测多花 3–4 秒（首次近 10 秒）。
const binaryDir = join(targetRoot, "binaries");
const runtimeDir = join(binaryDir, RUNTIME_DIR_NAME);
const executableName = runtimeExecutableName();
const binaryName = `${RUNTIME_DIR_NAME}/${executableName}`;
const executablePath = join(runtimeDir, executableName);
// 旧版 one-file 产物；换成 onedir 后清掉，免得被误当成当前 runtime。
const legacyBinaryPath = join(binaryDir, `vortocode-runtime-${targetTriple}${extension}`);
const buildRoot = join(targetRoot, "sidecar", targetTriple);
const manifestPath = join(buildRoot, "manifest.json");
const inventoryPath = join(buildRoot, "third-party-inventory.json");
const noticesPath = join(targetRoot, "resources", "THIRD_PARTY_NOTICES.txt");
const sidecarEnvironment = ensureSidecarEnvironment(targetTriple);
const { pyinstallerVersion, python } = sidecarEnvironment;
const pythonVersion = `${sidecarEnvironment.pythonDetails.implementation} ${sidecarEnvironment.pythonDetails.version}`;
const environmentFingerprint = output(python, ["-m", "pip", "freeze"]);

const fingerprint = createHash("sha256");
fingerprint.update(targetTriple);
fingerprint.update(pythonVersion);
fingerprint.update(JSON.stringify(sidecarEnvironment.pythonProvenance));
fingerprint.update(pyinstallerVersion);
fingerprint.update(createHash("sha256").update(environmentFingerprint).digest("hex"));

const inputs = [
  join(repoRoot, "src"),
  join(repoRoot, "config"),
  join(repoRoot, "skills"),
  join(repoRoot, "pyproject.toml"),
  join(desktopRoot, "managed-python-sources.json"),
  join(desktopRoot, "requirements-runtime.in"),
  join(desktopRoot, "requirements-runtime.lock"),
  join(desktopRoot, "runtime_entry.py"),
  join(desktopRoot, "local_resident_config.py"),
  join(desktopRoot, "scripts", "generate_third_party_notices.py"),
  join(desktopRoot, "scripts", "direct-capabilities.mjs"),
  join(desktopRoot, "scripts", "managed-python.mjs"),
  join(desktopRoot, "scripts", "sidecar-environment.mjs"),
  join(desktopRoot, "scripts", "runtime-tree.mjs"),
  join(desktopRoot, "scripts", "build-speech-ffmpeg.sh"),
  join(desktopRoot, "scripts", "speech-ffmpeg.mjs"),
  join(desktopRoot, "scripts", "speech-ffmpeg-sources.json"),
  fileURLToPath(import.meta.url),
];
for (const file of inputs.flatMap(sourceFiles).sort()) {
  fingerprint.update(relative(repoRoot, file));
  fingerprint.update(readFileSync(file));
}
const digest = fingerprint.digest("hex");

if (existsSync(executablePath) && existsSync(manifestPath) && existsSync(inventoryPath) && existsSync(noticesPath)) {
  let cached;
  try {
    cached = JSON.parse(readFileSync(manifestPath, "utf8"));
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
  }
  // The runtime directory and notices are shared by builds for different targets.
  if (cached?.fingerprint === digest && cached.binary === binaryName && cached.layout === "onedir"
    && cached.noticesSha256 === sha256File(noticesPath)
    && cached.thirdPartyInventorySha256 === sha256File(inventoryPath)
    && cached.runtimeSha256Tree === sha256Tree(runtimeDir)) {
    verifyDirectCapabilities(executablePath, environmentFingerprint);
    console.log(`Desktop runtime sidecar is current (${binaryName}, ${cached.size} bytes)`);
    process.exit(0);
  }
}

mkdirSync(binaryDir, { recursive: true });
mkdirSync(buildRoot, { recursive: true });
const distPath = join(buildRoot, "dist");
const workPath = join(buildRoot, "work");
const specPath = join(buildRoot, "spec");
rmSync(distPath, { recursive: true, force: true });
rmSync(workPath, { recursive: true, force: true });
rmSync(specPath, { recursive: true, force: true });
mkdirSync(distPath, { recursive: true });
mkdirSync(workPath, { recursive: true });
mkdirSync(specPath, { recursive: true });

const excludedModules = [
  "IPython",
  "PIL",
  "anthropic",
  "docutils",
  "imageio_ffmpeg",
  "matplotlib",
  "mcp",
  "numpy",
  "playwright",
  "qdrant_client",
  "rich",
  "sentence_transformers",
  "sphinx",
  "textual",
  "torch",
  "transformers",
  "tree_sitter",
];
const args = [
  "-m",
  "PyInstaller",
  "--noconfirm",
  "--clean",
  "--onedir",
  "--noupx",
  "--log-level",
  "WARN",
  "--name",
  "vortocode-runtime",
  "--distpath",
  distPath,
  "--workpath",
  workPath,
  "--specpath",
  specPath,
  "--paths",
  repoRoot,
];
for (const [source, destination] of [
  [join(repoRoot, "src", "web", "speech_sample.mp3"), "src/web"],
  [join(repoRoot, "src", "web", "speech_sample.webm"), "src/web"],
  [join(repoRoot, "src", "workflow", "workbench_space", "layout_plugins.json"), "src/workflow/workbench_space"],
  [join(repoRoot, "config"), "config"],
  [join(repoRoot, "skills"), "skills"],
]) {
  args.push("--add-data", `${source}:${destination}`);
}
for (const module of excludedModules) args.push("--exclude-module", module);
args.push("--collect-all", "openai", "--copy-metadata", "httpx");
args.push(join(desktopRoot, "runtime_entry.py"));

console.log(`Building Desktop runtime sidecar for ${targetTriple} with ${pythonVersion}...`);
const built = spawnSync(python, args, {
  cwd: repoRoot,
  env: {
    ...process.env,
    PYINSTALLER_CONFIG_DIR: join(buildRoot, "pyinstaller-cache"),
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONHASHSEED: "0",
  },
  stdio: "inherit",
});
if (built.error) throw built.error;
if (built.status !== 0) throw new Error(`PyInstaller failed with exit code ${built.status}`);

const builtDir = join(distPath, "vortocode-runtime");
const builtExecutable = join(builtDir, executableName);
if (!existsSync(builtExecutable) || treeSize(builtDir) < 1024 * 1024) {
  throw new Error(`PyInstaller did not produce a valid sidecar at ${builtDir}`);
}
verifyDirectCapabilities(builtExecutable, environmentFingerprint);
installSpeechFfmpeg({
  targetTriple,
  runtimeDir: builtDir,
  sourceCache: join(targetRoot, "speech-ffmpeg-sources"),
  sample: join(repoRoot, "src", "web", "speech_sample.webm"),
});
// dist 与 binaries 同在 desktop/target 下：整目录 rename，不逐个复制。
rmSync(runtimeDir, { recursive: true, force: true });
renameSync(builtDir, runtimeDir);
rmSync(legacyBinaryPath, { force: true });

const size = treeSize(runtimeDir);
const analysisPath = join(workPath, "vortocode-runtime", "Analysis-00.toc");
const notices = spawnSync(python, [
  join(desktopRoot, "scripts", "generate_third_party_notices.py"),
  "--analysis",
  analysisPath,
  "--inventory",
  inventoryPath,
  "--notices",
  noticesPath,
  "--speech-ffmpeg",
  join(runtimeDir, "speech-ffmpeg"),
], {
  cwd: repoRoot,
  env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  stdio: "inherit",
});
if (notices.error) throw notices.error;
if (notices.status !== 0) throw new Error(`Third-party notice generation failed with exit code ${notices.status}`);
const inventory = JSON.parse(readFileSync(inventoryPath, "utf8"));
const provenance = sidecarEnvironment.pythonProvenance;
if (provenance.verifiedArchive && (inventory.pythonRuntime.provider !== provenance.provider
    || inventory.pythonRuntime.targetTriple !== provenance.targetTriple
    || inventory.pythonRuntime.version !== provenance.pythonVersion
    || inventory.pythonRuntime.buildOptions !== provenance.buildOptions)) {
  throw new Error("Packaged CPython licensing inventory does not match the verified archive");
}
const manifest = {
  binary: binaryName,
  fileCount: filesBelow(runtimeDir).length,
  fingerprint: digest,
  layout: "onedir",
  noticesSha256: sha256File(noticesPath),
  pyinstaller: pyinstallerVersion,
  python: pythonVersion,
  pythonDistribution: inventory.pythonRuntime.distribution,
  pythonMachine: sidecarEnvironment.pythonDetails.machine,
  pythonPlatform: sidecarEnvironment.pythonDetails.platform,
  pythonProvenance: provenance,
  pythonProvider: inventory.pythonRuntime.provider,
  runtimeLockSha256: sidecarEnvironment.lockSha256,
  runtimeSha256Tree: sha256Tree(runtimeDir),
  runtimeEnvironment: sidecarEnvironment.managed ? "managed" : "external",
  size,
  targetTriple,
  thirdPartyComponentCount: inventory.componentCount + inventory.nativeComponents.length,
  thirdPartyInventorySha256: sha256File(inventoryPath),
};
const manifestTemporary = `${manifestPath}.${process.pid}.tmp`;
writeFileSync(manifestTemporary, `${JSON.stringify(manifest, null, 2)}\n`);
renameSync(manifestTemporary, manifestPath);
console.log(`Built Desktop runtime sidecar: ${runtimeDir} (${size} bytes)`);
