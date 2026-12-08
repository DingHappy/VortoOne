import { useHarnesses, useRunHarness, type HarnessInfo, type HarnessRunResult } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Chip,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Segmented,
  Textarea,
} from "@vortoone/ui";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { CommandBlock } from "@/components/machine-bits";
import { useOrg } from "@/components/org-context";

type FilterKind = "all" | "ready" | "needs_setup" | "missing";

function statusTone(status: string): "done" | "waiting" | "neutral" {
  if (status === "ready") return "done";
  if (status === "cli_missing" || status === "unsupported" || status === "unavailable") return "neutral";
  return "waiting";
}

function statusLabel(status: string, zh: boolean): string {
  switch (status) {
    case "ready":
      return zh ? "已就绪" : "Ready";
    case "cli_missing":
      return zh ? "未安装" : "Not installed";
    case "login_required":
      return zh ? "待登录" : "Sign in required";
    case "setup_required":
      return zh ? "待配置" : "Setup required";
    case "key_missing":
      return zh ? "缺少密钥" : "Key missing";
    case "key_choice_required":
      return zh ? "待选密钥" : "Select key";
    case "check_required":
      return zh ? "待验证" : "Verify login";
    case "cli_untrusted":
      return zh ? "路径不受信任" : "Untrusted path";
    case "unsupported":
      return zh ? "当前平台不支持" : "Unsupported";
    default:
      return zh ? "暂不可用" : "Unavailable";
  }
}

function matchesFilter(harness: HarnessInfo, filter: FilterKind): boolean {
  if (filter === "all") return true;
  if (filter === "ready") return harness.ready;
  if (filter === "missing") return !harness.installed;
  return harness.installed && !harness.ready;
}

export function HarnessHubCard() {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const isOwner = !org.deletion && org.role === "owner";

  const query = useHarnesses(org.id, isOwner);
  const [filter, setFilter] = useState<FilterKind>("all");
  const [testing, setTesting] = useState<HarnessInfo | null>(null);

  if (!isOwner) return null;

  const harnesses = query.data?.harnesses ?? [];
  const summary = query.data?.summary ?? { total: 0, installed: 0, ready: 0 };
  const needsSetupCount = harnesses.filter((h) => h.installed && !h.ready).length;
  const missingCount = harnesses.filter((h) => !h.installed).length;
  const visible = harnesses.filter((h) => matchesFilter(h, filter));

  return (
    <>
      <Card aria-labelledby="harness-hub-title">
        <CardHeader
          id="harness-hub-title"
          icon="computer"
          title={zh ? "AI Harness 枢纽" : "AI Harness Hub"}
          subtitle={
            query.data
              ? zh
                ? `统一接入 ChatGPT (Codex)、Claude Code、Gemini CLI、Antigravity、OpenCode、DeepSeek、Pi、Qwen 等外部引擎 · 已就绪 ${summary.ready} / ${summary.total}`
                : `Unified hub for ChatGPT (Codex), Claude Code, Gemini CLI, Antigravity, OpenCode, DeepSeek, Pi & Qwen · ${summary.ready} / ${summary.total} ready`
              : zh
                ? "正在扫描本机已安装的外部 AI 引擎与登录状态…"
                : "Scanning locally installed external AI harnesses…"
          }
          action={
            <Button
              size="sm"
              icon="refresh"
              loading={query.isFetching}
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              {zh ? "重新扫描" : "Refresh"}
            </Button>
          }
        />

        {query.isError && (
          <Alert tone="danger">{errorText(t, query.error, i18n.language)}</Alert>
        )}

        {harnesses.length > 0 && (
          <div style={{ padding: "0 0 12px" }}>
            <Segmented<FilterKind>
              value={filter}
              onValueChange={setFilter}
              label={zh ? "筛选 Harness 状态" : "Filter harness status"}
              options={[
                { value: "all", label: zh ? `全部 (${summary.total})` : `All (${summary.total})` },
                { value: "ready", label: zh ? `已就绪 (${summary.ready})` : `Ready (${summary.ready})` },
                {
                  value: "needs_setup",
                  label: zh ? `待登录 (${needsSetupCount})` : `Needs setup (${needsSetupCount})`,
                },
                { value: "missing", label: zh ? `未安装 (${missingCount})` : `Missing (${missingCount})` },
              ]}
            />
          </div>
        )}

        {visible.map((harness) => (
          <div key={harness.id} className="settings-row ac-actrow">
            <div className="settings-row__text ac-actrow__text">
              <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <strong>{harness.name}</strong>
                <Chip tone={statusTone(harness.status)}>{statusLabel(harness.status, zh)}</Chip>
                <Chip tone="neutral">{harness.vendor}</Chip>
                <Chip tone="info">{harness.protocol.toUpperCase()}</Chip>
                {harness.model && <Chip tone="neutral">{harness.model}</Chip>}
              </div>
              <p className="small muted">{zh ? harness.summaryZh : harness.summaryEn}</p>
            </div>

            <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              {harness.ready && (
                <Button size="sm" variant="primary" onClick={() => setTesting(harness)}>
                  {zh ? "快速试跑" : "Quick test"}
                </Button>
              )}
              {!harness.ready && harness.installed && harness.authCommand && (
                <CommandBlock command={harness.authCommand} labelled />
              )}
              {!harness.ready && (
                <a
                  href={harness.installUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="ac-btn ac-btn--ghost ac-btn--sm"
                >
                  {zh ? "安装 / 文档" : "Docs"}
                </a>
              )}
            </div>
          </div>
        ))}

        {query.isSuccess && visible.length === 0 && (
          <p className="small muted" style={{ padding: "8px 0" }}>
            {zh ? "当前筛选条件下没有外部 Harness。" : "No harnesses match this filter."}
          </p>
        )}
      </Card>

      {testing && (
        <HarnessTestDialog
          orgId={org.id}
          harness={testing}
          zh={zh}
          onClose={() => setTesting(null)}
        />
      )}
    </>
  );
}

function HarnessTestDialog({
  orgId,
  harness,
  zh,
  onClose,
}: {
  orgId: string;
  harness: HarnessInfo;
  zh: boolean;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [prompt, setPrompt] = useState(
    zh ? "请用一句话确认你已就绪，并说明你当前使用的模型或引擎名称。" : "Reply in one short sentence confirming you are ready.",
  );
  const [result, setResult] = useState<HarnessRunResult | null>(null);
  const run = useRunHarness(orgId);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const clean = prompt.trim();
    if (!clean || run.isPending) return;
    setResult(null);
    run.mutate(
      { harnessId: harness.id, input: { prompt: clean, timeoutSeconds: 90 } },
      { onSuccess: (data) => setResult(data) },
    );
  };

  return (
    <Dialog
      open
      title={zh ? `试跑 ${harness.name}` : `Test ${harness.name}`}
      description={
        zh
          ? "在隔离只读临时目录中发送单轮测试提示词（不会修改你的工作区文件或执行高危命令）。"
          : "Runs a single read-only test prompt inside an isolated temporary directory without modifying workspace files."
      }
      onOpenChange={(open) => {
        if (!open && !run.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          <Field label={zh ? "测试提示词" : "Test prompt"} id="harness-test-prompt">
            <Textarea
              id="harness-test-prompt"
              rows={4}
              maxLength={4000}
              value={prompt}
              disabled={run.isPending}
              onChange={(event) => setPrompt(event.target.value)}
            />
          </Field>

          {run.isError && (
            <Alert tone="danger">{errorText(t, run.error, i18n.language)}</Alert>
          )}

          {result && !result.ok && (
            <Alert tone="danger">{result.error || (zh ? "运行失败" : "Run failed")}</Alert>
          )}

          {result && result.ok && (
            <Alert tone="neutral">
              <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
                {result.text || (zh ? "（返回内容为空）" : "(Empty response)")}
              </pre>
            </Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={run.isPending} onClick={onClose}>
            {t("common.close")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!prompt.trim() || run.isPending}
            loading={run.isPending}
          >
            {zh ? "发送试跑" : "Run test"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
