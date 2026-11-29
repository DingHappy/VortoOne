const LEGACY_CHANNEL_NAME = /^[a-z0-9][a-z0-9_-]{0,79}$/;
const CHANNEL_NAME_LIMIT = 80;

/** Match the team channel API's title cleanup. Old servers expect a short name. */
export function channelTitle(value: string, teamChannels: boolean): string {
  if (teamChannels) return value.trim().replace(/^#+/, "").trim();
  return value
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/\s+/g, "-")
    .replace(/[^a-z0-9_-]/g, "")
    .slice(0, CHANNEL_NAME_LIMIT);
}

export function validChannelTitle(title: string, teamChannels: boolean): boolean {
  if (!teamChannels) return LEGACY_CHANNEL_NAME.test(title);
  const characters = Array.from(title);
  return characters.length > 0 && characters.length <= CHANNEL_NAME_LIMIT &&
    characters.every((character) => character.charCodeAt(0) >= 32 && character.charCodeAt(0) !== 127);
}
