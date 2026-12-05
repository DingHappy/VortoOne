export const COPY_TEXT_FAILED = "vortoone:copy-text-failed";

/** Confirms a clipboard write, or lets the shell report a failure. */
export async function copyText(text: string, done: () => void) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    window.dispatchEvent(new Event(COPY_TEXT_FAILED));
    return;
  }
  done();
}
