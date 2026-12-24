import { codeLabel } from "@vortoone/client/lib/code";
import { fileLanguage } from "./tool-meta";
import { Icon } from "@vortoone/ui";
import { type KeyboardEventHandler, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

interface Props {
  path: string;
  value: string;
  readOnly: boolean;
  branch: string | null;
  savedLines?: number;
  onEdit: (text: string) => void;
  onKeyDown: KeyboardEventHandler<HTMLTextAreaElement>;
}

/** Keep native text input and IME behavior. The gutter follows the textarea's own scroll position. */
export function WorktreeEditor({ path, value, readOnly, branch, savedLines, onEdit, onKeyDown }: Props) {
  const { t } = useTranslation();
  const language = fileLanguage(path);
  const code = !!language && !["md", "markdown"].includes(language);
  const [offset, setOffset] = useState(0);
  const gutter = useRef<HTMLPreElement>(null);
  const starts = useMemo(() => {
    const lines = [0];
    for (let i = value.indexOf("\n"); i !== -1; i = value.indexOf("\n", i + 1)) lines.push(i + 1);
    return lines;
  }, [value]);
  const count = starts.length;
  const numbers = useMemo(() => code && count <= 10000
    ? Array.from({ length: count }, (_, i) => i + 1).join("\n") : "", [code, count]);
  const cursor = Math.min(offset, value.length);
  let low = 0;
  let high = starts.length;
  while (low + 1 < high) {
    const mid = (low + high) >> 1;
    if (starts[mid]! <= cursor) low = mid;
    else high = mid;
  }
  return (
    <>
      <div className="wb-editor">
        {numbers && <pre className="wb-editor__numbers" ref={gutter} aria-hidden="true">{numbers}</pre>}
        <textarea
          className="wb-files__textarea"
          value={value}
          readOnly={readOnly}
          spellCheck={false}
          autoCorrect="off"
          autoCapitalize="off"
          wrap={code ? "off" : "soft"}
          onChange={(e) => onEdit(e.target.value)}
          onSelect={(e) => setOffset(e.currentTarget.selectionDirection === "backward"
            ? e.currentTarget.selectionStart : e.currentTarget.selectionEnd)}
          onScroll={(e) => { if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop; }}
          onKeyDown={onKeyDown}
          aria-label={path}
        />
      </div>
      <footer className="wb-editor__status">
        {branch && <span title={branch}><Icon name="gitPull" size={14} />{branch}</span>}
        {savedLines !== undefined && <span role="status">
          <Icon name="check" size={14} />{t("workbench.files.savedNotice", { lines: savedLines })}
        </span>}
        <span>{t("workbench.files.position", { line: low + 1, column: cursor - starts[low]! + 1 })}</span>
        {language && <span>{codeLabel(language)}</span>}
      </footer>
    </>
  );
}
