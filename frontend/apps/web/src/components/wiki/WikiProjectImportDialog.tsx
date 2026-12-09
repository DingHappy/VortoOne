import { useHarnesses, useImportProjectWiki } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Input, Select } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

export function WikiProjectImportDialog({ onClose }: { onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const toast = useToast();
  const harnesses = useHarnesses(org.id, true);
  const projects = harnesses.data?.projects ?? [];
  const [projectName, setProjectName] = useState("");
  const effectiveProject = projectName || projects[0]?.name || "";
  const [folder, setFolder] = useState("");
  const [onConflict, setOnConflict] = useState<"skip" | "keep_both">("skip");
  const importMutation = useImportProjectWiki(org.id);

  const submit = () => {
    if (!effectiveProject) return;
    importMutation.mutate(
      {
        projectName: effectiveProject,
        folder: folder.trim() || `Projects/${effectiveProject}`,
        onConflict,
      },
      {
        onSuccess: (res) => {
          toast.show(
            zh
              ? `已从 ${res.projectName} 导入 ${res.created.length} 篇文档（跳过 ${res.skipped.length} 篇）`
              : `Imported ${res.created.length} docs from ${res.projectName} (${res.skipped.length} skipped)`,
          );
          onClose();
        },
        onError: (err) => toast.show(errorText(t, err, i18n.language), "error"),
      },
    );
  };

  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={zh ? "从本地 Git 项目导入文档" : "Import docs from local Git project"}
      closeLabel={t("common.close")}
      width={460}
    >
      <DialogBody>
        {projects.length === 0 ? (
          <Alert tone="neutral">
            {zh
              ? "还没有已登记的本地 Git 项目。请先在「设置 › 外部 Harness」中登记本地仓库，再一键导入 README 与 docs/**/*.md。"
              : "No local Git projects registered yet. Register a repository in Settings first to import its README and docs/**/*.md."}
          </Alert>
        ) : (
          <div style={{ display: "grid", gap: 12 }}>
            <p className="small muted" style={{ margin: 0 }}>
              {zh
                ? "自动扫描所选项目的 README.md / ARCHITECTURE.md 与 docs/**/*.md（跳过软链接与构建产物），按目录结构沉淀到团队 Wiki。"
                : "Scans README.md, ARCHITECTURE.md, and docs/**/*.md from the selected repository into your team Wiki."}
            </p>
            <Field label={zh ? "本地 Git 项目" : "Local Git project"} id="wiki-import-project">
              <Select
                value={effectiveProject}
                onValueChange={setProjectName}
                options={projects.map((p) => ({ value: p.name, label: `${p.name} (${p.repoRoot})` }))}
              />
            </Field>
            <Field label={zh ? "目标 Wiki 文件夹" : "Target Wiki folder"} id="wiki-import-folder">
              <Input
                value={folder}
                placeholder={`Projects/${effectiveProject}`}
                onChange={(e) => setFolder(e.target.value)}
              />
            </Field>
            <Field label={zh ? "同名页面处理" : "On duplicate title"} id="wiki-import-conflict">
              <Select
                value={onConflict}
                onValueChange={(v) => setOnConflict(v === "keep_both" ? "keep_both" : "skip")}
                options={[
                  { value: "skip", label: zh ? "跳过已有页面（推荐，支持增量同步）" : "Skip existing pages (recommended)" },
                  { value: "keep_both", label: zh ? "保留两份（自动加编号）" : "Keep both" },
                ]}
              />
            </Field>
          </div>
        )}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button
          variant="primary"
          disabled={!effectiveProject || projects.length === 0}
          loading={importMutation.isPending}
          onClick={submit}
        >
          {zh ? "开始导入" : "Import docs"}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
