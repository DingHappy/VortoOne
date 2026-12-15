/**
 * Test fake — file storage ("Configurações → Armazenamento").
 * Mirrors `GET /api/app/organizations/{orgId}/storage` → StorageConfig. Where the server keeps files itself is
 * `platform` (its disk, no folder, unless a test says otherwise), and what the workspace's files take is `usage`
 * (none yet, no disk told, unless a test says otherwise).
 */
import type {
  ApiClient,
  CredentialEncryption,
  OffsiteBackup,
  StorageConfig,
  StoragePlatform,
  StorageUsage,
} from "@vortoone/client";
import { clone } from "./context";

export function createMockStorage(
  platform: () => StoragePlatform | undefined = () => undefined,
  usage: () => StorageUsage | undefined = () => undefined,
  offsite: () => OffsiteBackup | undefined = () => undefined,
  secrets: { current?: CredentialEncryption } = {},
): ApiClient["storage"] {
  // Credential encryption: on, with the key in the system keychain, unless a test says otherwise.
  const encryption = (): CredentialEncryption =>
    secrets.current ?? {
      state: "on",
      problem: "",
      keyFile: null,
      files: { "model_credentials.json": "sealed", "provider_keys.json": "sealed", "mailboxes.json": "absent" },
      unreadable: [],
    };
  const configs = new Map<string, StorageConfig>();
  const get = (orgId: string) => {
    let c = configs.get(orgId);
    if (!c) {
      c = {
        kind: "agentes",
        s3: null,
        migration: null,
        platform: platform() ?? { kind: "disk", folder: null },
        usage: usage() ?? { platformBytes: 0, ownBucketBytes: 0, disk: null },
      };
      configs.set(orgId, c);
    }
    return c;
  };
  return {
    get: async (orgId) => clone(get(orgId)),
    // The server's off-site backup: off, as on a server nobody set it up on, unless a test says otherwise.
    offsite: async () =>
      clone(
        offsite() ?? {
          state: "off",
          paused: false,
          problem: "",
          keep: 30,
          hour: 3,
          store: { endpoint: "", bucket: "", prefix: "vortoone-backups/" },
          backup: null,
          drill: null,
          running: false,
          fullDrillRemindedAt: null,
        },
      ),
    secrets: async () => clone(encryption()),
    setAsideSecrets: async () => {
      const moved = encryption().unreadable;
      secrets.current = { ...encryption(), state: "on", problem: "", unreadable: [] };
      return clone({ ...encryption(), setAside: moved });
    },
  };
}
