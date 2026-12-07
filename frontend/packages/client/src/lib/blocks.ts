import type { Poll } from "../api/types";

/** Polls in a conversation: who marked what, and the viewer's marks after a tap. Pure, shared by the apps. */

export interface PollOptionTally {
  option: number;
  label: string;
  voters: string[];
  /** Of everyone who can answer, 0 to 1. */
  share: number;
}

/** A poll's options with who marked each. */
export function pollTally(options: string[], poll: Poll): PollOptionTally[] {
  return options.map((label, option) => {
    const voters = poll.votes.filter((v) => v.option === option).map((v) => v.userId);
    return { option, label, voters, share: poll.people > 0 ? voters.length / poll.people : 0 };
  });
}

export const pollAnswered = (poll: Poll) => new Set(poll.votes.map((v) => v.userId)).size;
export const pollIsOpen = (poll: Poll, now = Date.now()) => !poll.closedAt && Date.parse(poll.closesAt) > now;

/** The viewer's marks after tapping an option. */
export function pollToggle(poll: Poll, userId: string, option: number, multiple: boolean): number[] {
  const mine = poll.votes.filter((v) => v.userId === userId).map((v) => v.option);
  if (mine.includes(option)) return mine.filter((o) => o !== option);
  return multiple ? [...mine, option] : [option];
}
