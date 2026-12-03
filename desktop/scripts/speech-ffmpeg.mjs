import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const buildScript = fileURLToPath(new URL("./build-speech-ffmpeg.sh", import.meta.url));
const sourceManifest = fileURLToPath(new URL("./speech-ffmpeg-sources.json", import.meta.url));
const sources = JSON.parse(readFileSync(sourceManifest, "utf8"));
const windows = process.platform === "win32";

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: "utf8", ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} failed (${result.status})\n${result.stderr || ""}`);
  return result.stdout;
}

function matches(path, source) {
  return existsSync(path) && statSync(path).size === source.bytes
    && createHash("sha256").update(readFileSync(path)).digest("hex") === source.sha256;
}

function getArchive(cache, source) {
  const path = join(cache, source.archive);
  if (matches(path, source)) return path;
  const staging = mkdtempSync(join(cache, "download-"));
  const downloaded = join(staging, source.archive);
  try {
    run(windows ? "curl.exe" : "curl", [
      "--fail", "--silent", "--show-error", "--location", "--proto", "=https", "--proto-redir", "=https",
      "--retry", "2", "--max-time", "120", "--max-filesize", String(source.bytes),
      "--output", downloaded, source.url,
    ]);
    if (!matches(downloaded, source)) throw new Error(`Invalid source archive: ${source.archive}`);
    renameSync(downloaded, path);
    return path;
  } finally {
    rmSync(staging, { recursive: true, force: true });
  }
}

/** Place the converter and its complete build inputs in the sidecar distributed by every installer. */
export function installSpeechFfmpeg({ targetTriple, runtimeDir, sourceCache, sample }) {
  const component = join(runtimeDir, "speech-ffmpeg");
  const archiveDir = join(component, "source");
  mkdirSync(sourceCache, { recursive: true });
  mkdirSync(archiveDir, { recursive: true });
  for (const source of sources) {
    copyFileSync(getArchive(sourceCache, source), join(archiveDir, source.archive));
  }
  const packagedScript = join(archiveDir, "build-speech-ffmpeg.sh");
  writeFileSync(packagedScript, readFileSync(buildScript, "utf8").replace(/\r\n/g, "\n"));
  copyFileSync(sourceManifest, join(archiveDir, "speech-ffmpeg-sources.json"));

  const work = mkdtempSync(join(tmpdir(), "vorto-ffmpeg-"));
  const bash = windows
    ? join(process.env.VORTOONE_FFMPEG_MSYS2 || "C:\\msys64", "usr", "bin", "bash.exe")
    : "bash";
  const posixPath = (path) => windows ? path.replaceAll("\\", "/") : path;
  const binary = join(component, windows ? "ffmpeg.exe" : "ffmpeg");
  try {
    run(bash, [posixPath(packagedScript), targetTriple, posixPath(archiveDir), posixPath(component), posixPath(work)],
      { stdio: ["ignore", "inherit", "inherit"] });
    const license = run(binary, ["-hide_banner", "-L"]);
    if (!/GNU Lesser General Public\s+License/.test(license)) throw new Error("Unexpected speech converter license");
    const build = run(binary, ["-hide_banner", "-buildconf"]);
    writeFileSync(join(component, "build-configuration.txt"), build);
    const converted = join(work, "sample.mp3");
    run(binary, ["-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
      "-f", "webm", "-i", sample, "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame",
      "-b:a", "48k", "-f", "mp3", converted]);
    if (statSync(converted).size < 1024) throw new Error("Speech converter did not produce a valid sample");
  } finally {
    rmSync(work, { recursive: true, force: true });
  }

  writeFileSync(join(archiveDir, "README.txt"), [
    "Corresponding source for the FFmpeg executable distributed alongside this folder",
    "",
    `Build target: ${targetTriple}`,
    "The two unmodified source archives, their SHA-256 values, and the build script are included here.",
    "License texts and the binary's configuration are one directory up.",
    "Rebuild with a C toolchain, GNU make, Bash and tar. On Windows use an MSYS2 UCRT64 shell with GCC.",
    "",
    `bash ./build-speech-ffmpeg.sh ${targetTriple} "$PWD" "$PWD/rebuilt" "$(mktemp -d)"`,
    "",
  ].join("\n"));
}
