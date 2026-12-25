interface Draft {
  prompt: string;
  includeAnnotations: boolean;
  source?: "task" | "reply";
  pending?: symbol;
  error?: string;
}

const empty: Draft = { prompt: "", includeAnnotations: true };

/** One store per mounted workbench. Only open composers subscribe to keystrokes. */
export class SessionDrafts {
  private drafts = new Map<string, Draft>();
  private listeners = new Set<() => void>();

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  get(id: string) {
    return this.drafts.get(id) ?? empty;
  }

  private set(id: string, draft: Draft) {
    this.drafts.set(id, draft);
    this.listeners.forEach((notify) => notify());
  }

  // A generated draft is always opt-in. Carry its provenance through edits and
  // retries, including replies received live before their taint metadata arrives.
  fill(id: string, prompt: string, source: "task" | "reply"): boolean {
    const current = this.get(id);
    if (!prompt.trim() || current.prompt || current.pending) return false;
    this.set(id, { prompt, source, includeAnnotations: false });
    return true;
  }

  edit(id: string, changes: Partial<Pick<Draft, "prompt" | "includeAnnotations">>) {
    const next = { ...this.get(id), ...changes, error: undefined };
    if (!next.prompt) delete next.source;
    this.set(id, next);
  }

  async send(id: string, launch: () => Promise<void>) {
    const draft = this.get(id);
    if (draft.pending) return;
    const sent = { ...draft, pending: Symbol(), error: undefined };
    this.set(id, sent);
    try {
      await launch();
      const current = this.get(id);
      if (current.pending !== sent.pending) return;
      // An edit followed by undo is still a new draft, even if the text matches.
      this.set(id, current === sent
        ? { prompt: "", includeAnnotations: current.includeAnnotations }
        : { ...current, pending: undefined });
    } catch (err) {
      const current = this.get(id);
      if (current.pending !== sent.pending) return;
      this.set(id, { ...current, pending: undefined, error: err instanceof Error ? err.message : String(err) });
    }
  }

  retain(sessionIds: Set<string>) {
    let changed = false;
    for (const id of this.drafts.keys()) {
      if (!sessionIds.has(id)) {
        this.drafts.delete(id);
        changed = true;
      }
    }
    if (changed) this.listeners.forEach((notify) => notify());
  }
}
