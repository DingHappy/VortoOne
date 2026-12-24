interface Draft {
  prompt: string;
  includeAnnotations: boolean;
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

  edit(id: string, changes: Partial<Pick<Draft, "prompt" | "includeAnnotations">>) {
    this.set(id, { ...this.get(id), ...changes, error: undefined });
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
      this.set(id, { ...current, pending: undefined, prompt: current === sent ? "" : current.prompt });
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
