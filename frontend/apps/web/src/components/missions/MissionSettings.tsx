import type { Mission } from "@vortoone/client";
import { useMissionBrain, useSetResumeTasks } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { isAuto } from "@vortoone/client/lib/providers";
import { Button, DetailsDialog, Field, Icon, SettingRow, SettingsSection, Switch } from "@vortoone/ui";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentAvatar } from "@/components/AgentAvatar";
import { brainModelLabel } from "@/components/AgentBrain";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";

/**
 * 话题目标的设置（话题头「⋯」里，所有者和设目标的人）：负责的 agent 用哪个模型（只读，改在 agent 的设置里，
 * 只有所有者看得到），以及服务重启时打断的那一步要不要接着做。改了立刻保存。
 * 话题目标里的确认每次都问、不跑命令、不用电脑（ADR-038 第 7 步），所以没有自主程度、放行规则和执行方式。
 */
export function MissionSettingsDialog({
  mission: m,
  open,
  onOpenChange,
}: {
  mission: Mission;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const agent = dir.agentById.get(m.agentId);
  const agentName = agent?.name ?? "";
  const [savedNow, setSavedNow] = useState(false);
  return (
    <DetailsDialog
      open={open}
      onOpenChange={(o) => {
        if (!o) setSavedNow(false);
        onOpenChange(o);
      }}
      className="mi-cfg"
      eyebrow={t("missions.settings.eyebrow")}
      title={t("missions.settings.title")}
      subtitle={
        <span className="mi-cfg__sub">
          <AgentAvatar agentId={m.agentId} name={agentName} size="xs" />
          <span>{m.title}</span>
        </span>
      }
      closeLabel={t("common.close")}
      footer={
        <div className="mi-cfg__foot">
          <span
            className="mi-cfg__saved ac-iconline"
            key={savedNow ? "saved" : "idle"}
            data-saved={savedNow || undefined}
          >
            <Icon name="check" size={14} />
            <span>{savedNow ? t("missions.settings.savedNow") : t("missions.settings.footer")}</span>
          </span>
          <Button variant="primary" size="sm" onClick={() => onOpenChange(false)}>
            {t("missions.settings.done")}
          </Button>
        </div>
      }
    >
      {open && <SettingsBody mission={m} agentName={agentName} onSaved={() => setSavedNow(true)} />}
    </DetailsDialog>
  );
}

function SettingsBody({ mission: m, agentName, onSaved }: { mission: Mission; agentName: string; onSaved: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const setResume = useSetResumeTasks(org.id, m.id);
  // 模型只有所有者读得到（服务端 /brain 只给所有者）
  const brain = useMissionBrain(org.id, m.id, m.role === "owner");
  const resumeId = useId();
  const fail = (error: unknown) => toast.show(errorText(t, error), "error");
  const saved = (detail: string) => {
    onSaved();
    toast.show(t("missions.settings.saved"), "info", undefined, detail);
  };
  const brainView = brain.data;
  const brainOption = brainView?.options.find((o) => o.kind === brainView.effectiveBrain);
  return (
    <div className="mi-cfg__body">
      {brainView?.effectiveModel && brainOption && (
        <SettingsSection title={agentName}>
          <Field
            group
            label={t("brain.mission.modelLabel")}
            hint={{
              name: t("common.about", { label: t("brain.mission.modelLabel") }),
              text: t("brain.mission.modelHint"),
            }}
          >
            {/* The agent's own model: it changes in the agent's settings, not per goal. */}
            <p className="mi-hint">
              {isAuto(brainView.effectiveModel)
                ? t("brain.auto.label")
                : brainModelLabel(brainOption, brainView.effectiveModel)}
            </p>
          </Field>
        </SettingsSection>
      )}
      <SettingsSection title={t("missions.settings.recovery.title")}>
        <SettingRow
          title={t("missions.settings.recovery.label")}
          hint={{
            name: t("common.about", { label: t("missions.settings.recovery.label") }),
            text: t("missions.settings.recovery.hint"),
          }}
          htmlFor={resumeId}
        >
          <Switch
            id={resumeId}
            checked={m.resumeTasks}
            disabled={!m.canAct || setResume.isPending}
            onCheckedChange={(on) =>
              setResume.mutate(on, {
                onSuccess: () => saved(on ? t("missions.settings.recovery.on") : t("missions.settings.recovery.off")),
                onError: fail,
              })
            }
          />
        </SettingRow>
      </SettingsSection>
    </div>
  );
}
