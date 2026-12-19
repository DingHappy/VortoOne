import { execFileSync } from "node:child_process";
import { dirname } from "node:path";

// Probe the frozen executable, not the build interpreter. The command creates
// a local data-channel offer without gathering candidates or contacting STUN.
export function verifyDirectCapabilities(executable, frozenRequirements, execute = execFileSync) {
  const expected = /^aiortc==(\S+)$/im.exec(frozenRequirements)?.[1];
  if (!expected) throw new Error("Missing aiortc in the verified Desktop runtime environment");
  const output = execute(executable, ["direct-capabilities"], {
    cwd: dirname(executable), encoding: "utf8", timeout: 30_000, windowsHide: true,
    stdio: ["ignore", "pipe", "inherit"],
  });
  let result;
  try {
    result = JSON.parse(output);
  } catch (error) {
    throw new Error("Invalid direct-capabilities JSON from the frozen Desktop runtime", { cause: error });
  }
  if (result?.version !== 1 || result.direct !== true || result.aiortc !== expected) {
    throw new Error(`Frozen Desktop runtime failed the WebRTC check (expected aiortc ${expected})`);
  }
  console.log(`Desktop runtime WebRTC data channel verified (aiortc ${expected})`);
}
