import type { AccessScope, AccessState, AccessTool, AgentAccess } from "../api/types";

/**
 * One access model for everything an agent can use: per connector (and per
 * built-in area such as Drive or Issues), a level — "Sem acesso", "Ler" or
 * "Ler e escrever". Levels are read from and written to the existing grants
 * of `GET/PUT …/agents/{id}/access` (no level is stored on its own):
 * - connector `read`: its read scopes (a catalog connector's `*.read` scopes,
 *   a custom server's `custom:{id}:read`), so read tools added later come too;
 * - connector `write`: the whole connection (`connector:*`), now and later;
 * - built-in area `read`: its `:read` scopes; `write`: every scope of the area.
 * Sensitive tools (merge, deploy, "Pede aprovação sempre") keep asking a
 * person at any level: approvals don't depend on grants.
 * Grants that don't match a level (one tool here, a denial there, from older
 * editors) show as `custom` until someone picks a level.
 */
export type Level = "none" | "read" | "write";
export type LevelState = Level | "custom";

export const LEVELS: Level[] = ["none", "read", "write"];

export interface AccessResource {
  /** `connector:{connectionId}` or `area:{area}`. */
  id: string;
  kind: "connector" | "builtin";
  connectionId: string | null;
  /** Catalog id of a connection ("github"), `custom:{id}` for a server by address; null for built-ins. */
  connector: string | null;
  /** Built-in area ("drive", "issues"…); null for connectors. */
  area: string | null;
  /** The server's label (a connection's name; a built-in area's first scope label as fallback). */
  label: string;
  custom: boolean;
  /** The levels this resource offers, in order (skills only read; running code only write). */
  levels: Level[];
  /** Scopes granted by "Ler". */
  readScopes: string[];
  /** Built-ins: scopes granted by "Ler e escrever" (connectors use `connector:*`). */
  writeScopes: string[];
  /** Every scope the tree shows for it (cleared when a level is set). */
  scopes: string[];
  tools: AccessTool[];
  /** The connection itself is granted (`connector:*`) or inherited ("all tools"). */
  whole: boolean;
  /** Not covered by "all tools" (running code). */
  notInAll: boolean;
}

const on = (s: AccessState) => s === "granted" || s === "inherited";

/** Built-in areas, in the order the UI shows them. `memory:*` joins the context area. */
export const AREA_ORDER = [
  "context",
  "drive",
  "issues",
  "calendar",
  "wiki",
  "skills",
  "schedule",
  "sandbox",
  "browser",
  "desktop",
];

/** Areas "all tools" doesn't cover: running code, and the agent's browser and desktop (ADR 0040, ADR 0058). */
export const NOT_IN_ALL_AREAS = ["sandbox", "browser", "desktop"];

/** "drive:read" → "drive"; "memory:write" → "context"; "" (always-on "ask the person") → null. */
export function builtinArea(scope: string): string | null {
  if (scope === "") return null;
  const prefix = scope.split(":")[0] ?? "";
  if (prefix === "memory") return "context";
  if (prefix === "artifacts") return "drive";
  return prefix || null;
}

const isReadScope = (scope: string) => /[.:]read$/.test(scope);

function connectorResource(c: AgentAccess["connectors"][number]): AccessResource {
  const tools = c.scopes.flatMap((s) => s.tools);
  const readScopes = c.custom
    ? [`custom:${c.connectionId}:read`]
    : c.scopes.filter((s) => isReadScope(s.scope) && !s.tools.some((t) => t.sensitive)).map((s) => s.scope);
  // "Ler" on a connector with no read tool (PostHog's one `exec`) would save nothing and read back as "Sem acesso":
  // it isn't offered. A server not reviewed yet (no tools) keeps every level.
  const readable = tools.length === 0 || tools.some((t) => readScopes.includes(t.scope));
  return {
    id: `connector:${c.connectionId}`,
    kind: "connector",
    connectionId: c.connectionId,
    connector: c.connector,
    area: null,
    label: c.label,
    custom: c.custom,
    levels: readable ? LEVELS : ["none", "write"],
    readScopes,
    writeScopes: [],
    scopes: c.scopes.map((s) => s.scope),
    tools,
    whole: on(c.state),
    notInAll: false,
  };
}

function builtinResources(builtins: AccessScope[], all: boolean): AccessResource[] {
  const by = new Map<string, AccessScope[]>();
  for (const s of builtins) {
    const area = builtinArea(s.scope);
    // A scope with no tools has no level to show; its grant is still saved back (`inputFromAccess` reads the tree).
    if (area && s.tools.length > 0) by.set(area, [...(by.get(area) ?? []), s]);
  }
  const order = (a: string) => (AREA_ORDER.includes(a) ? AREA_ORDER.indexOf(a) : AREA_ORDER.length);
  return [...by.entries()]
    .sort(([a], [b]) => order(a) - order(b))
    .map(([area, scopes]) => {
      const names = scopes.map((s) => s.scope);
      const readScopes = names.filter(isReadScope);
      const levels: Level[] = ["none"];
      if (readScopes.length > 0) levels.push("read");
      if (readScopes.length < names.length) levels.push("write");
      const notInAll = NOT_IN_ALL_AREAS.includes(area);
      return {
        id: `area:${area}`,
        kind: "builtin",
        connectionId: null,
        connector: null,
        area,
        label: scopes[0]?.label ?? area,
        custom: false,
        levels,
        readScopes,
        writeScopes: names,
        scopes: names,
        tools: scopes.flatMap((s) => s.tools),
        whole: all && !notInAll,
        notInAll,
      };
    });
}

/** What can be given to an agent, from its tree: connectors first, then the built-in areas. */
export function resourcesOf(access: AgentAccess): AccessResource[] {
  return [...access.connectors.map(connectorResource), ...builtinResources(access.builtins, access.all)];
}

/** The tools a level gives (sensitive ones included: they still ask). */
export function toolsAt(r: Pick<AccessResource, "tools" | "readScopes">, level: LevelState): AccessTool[] {
  if (level === "write") return r.tools;
  if (level === "read") return r.tools.filter((t) => r.readScopes.includes(t.scope));
  if (level === "custom") return r.tools.filter((t) => on(t.state));
  return [];
}

/** The sensitive tools a level gives: they always ask a person. */
export const asksAt = (r: Pick<AccessResource, "tools" | "readScopes">, level: LevelState) =>
  level === "none" ? [] : toolsAt(r, level).filter((t) => t.sensitive);

/** The resource's level, from the effective state of its tools. */
export function levelOf(r: AccessResource): LevelState {
  const tools = r.tools;
  const top: Level = r.levels.includes("write") ? "write" : "read";
  // Nothing to compare (a server not reviewed yet): only the whole connection says something.
  if (tools.length === 0) return r.whole ? top : "none";
  const granted = tools.filter((t) => on(t.state));
  if (granted.length === 0) return "none";
  const reads = toolsAt(r, "read");
  const onlyReads = reads.length === tools.length;
  if (granted.length === tools.length) {
    // Every tool is a read tool: "Ler" unless the whole connection is granted.
    if (onlyReads && r.levels.includes("read") && !r.whole) return "read";
    return top;
  }
  if (r.levels.includes("read") && granted.length === reads.length && granted.every((t) => reads.includes(t))) {
    return "read";
  }
  return "custom";
}

/** Every resource's level, by id. */
export function levelsOf(access: AgentAccess | undefined): Record<string, LevelState> {
  if (!access) return {};
  return Object.fromEntries(resourcesOf(access).map((r) => [r.id, levelOf(r)]));
}

/** One resource's level (`connector:{connectionId}` or `area:{area}`); none when unknown. */
export function levelIn(access: AgentAccess | undefined, resourceId: string): LevelState {
  return levelsOf(access)[resourceId] ?? "none";
}

/** The level everyone has ("Todos os agentes"), or null when they differ (or there is nobody). */
export function sharedLevel(levels: LevelState[]): LevelState | null {
  const [first] = levels;
  return first !== undefined && levels.every((l) => l === first) ? first : null;
}

/** How a catalog connector's tool is used: sensitive ones always ask; `*.read` scopes only read. */
export function catalogToolClass(tool: { scope: string; sensitive: boolean }): "read" | "write" | "approval" {
  if (tool.sensitive) return "approval";
  return tool.scope.endsWith(".read") ? "read" : "write";
}
