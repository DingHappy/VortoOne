import {
  useCredentials,
  useRebuildWikiIndex,
  useSaveWikiEmbeddingSettings,
  useWikiEmbeddingSettings,
  type WikiEmbeddingSettings,
  type WikiOllamaProbe,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Chip, Dialog, DialogBody, DialogFooter, Field, Input, Select, Switch } from "@vortoone/ui";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

export function WikiEmbeddingSettingsDialog({ onClose }: { onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const api = useApi();
  const toast = useToast();
  const settingsQuery = useWikiEmbeddingSettings(org.id, true);
  const credsQuery = useCredentials(org.id);
  const saveMutation = useSaveWikiEmbeddingSettings(org.id);
  const rebuildMutation = useRebuildWikiIndex(org.id);

  const [enabled, setEnabled] = useState(false);
  const [provider, setProvider] = useState<WikiEmbeddingSettings["provider"]>("ollama");
  const [baseUrl, setBaseUrl] = useState("http://127.0.0.1:11434/v1");
  const [model, setModel] = useState("bge-m3");
  const [credentialId, setCredentialId] = useState("");
  const [probing, setProbing] = useState(false);
  const [ollamaProbe, setOllamaProbe] = useState<WikiOllamaProbe | null>(null);

  useEffect(() => {
    const data = settingsQuery.data;
    if (!data) return;
    setEnabled(data.enabled);
    setProvider(data.provider);
    setBaseUrl(data.baseUrl);
    setModel(data.model);
    setCredentialId(data.credentialId ?? "");
  }, [settingsQuery.data]);

  const credentials = credsQuery.data ?? [];

  const probeOllama = async () => {
    setProbing(true);
    try {
      const res = await api.wiki.ollamaModels(org.id, baseUrl);
      setOllamaProbe(res);
      const firstRec = res.models.find((m) => m.recommended) ?? res.models[0];
      if (res.reachable && firstRec) {
        setModel(firstRec.name);
      }
    } catch (err) {
      toast.show(errorText(t, err, i18n.language), "error");
    } finally {
      setProbing(false);
    }
  };

  const save = () => {
    saveMutation.mutate(
      {
        enabled,
        provider,
        baseUrl: baseUrl.trim(),
        model: model.trim(),
        credentialId: provider === "credential" ? credentialId || null : null,
      },
      {
        onSuccess: () => {
          toast.show(zh ? "Wiki 语义检索配置已保存" : "Wiki embedding settings saved");
        },
        onError: (err) => toast.show(errorText(t, err, i18n.language), "error"),
      },
    );
  };

  const rebuild = () => {
    rebuildMutation.mutate(undefined, {
      onSuccess: (res) => {
        toast.show(
          zh
            ? `索引重建完成：已向量化 ${res.indexed} 块，跳过 ${res.skipped} 块（共 ${res.totalChunks} 块）`
            : `Index rebuilt: ${res.indexed} embedded, ${res.skipped} skipped (${res.totalChunks} chunks total)`,
        );
      },
      onError: (err) => toast.show(errorText(t, err, i18n.language), "error"),
    });
  };

  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={zh ? "Wiki 混合检索与 Embedding 设置" : "Wiki Hybrid Search & Embeddings"}
      closeLabel={t("common.close")}
      width={500}
    >
      <DialogBody>
        <div style={{ display: "grid", gap: 12 }}>
          <Alert tone="neutral">
            {zh
              ? "SQLite FTS5 章节全文检索默认始终开启。启用可选 Embedding 后，将自动与 FTS5 做 RRF 混合召回；离线或未配置时无缝降级纯 FTS5。"
              : "SQLite FTS5 section search is always active. Enabling optional embeddings adds RRF hybrid semantic recall with automatic fallback to FTS5."}
          </Alert>

          <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
            <span className="small">
              <strong>{zh ? "启用 Embedding 语义向量召回" : "Enable semantic embeddings"}</strong>
            </span>
            <Switch checked={enabled} onCheckedChange={setEnabled} />
          </div>

          <Field label={zh ? "向量模型来源" : "Embedding provider"} id="wiki-emb-provider">
            <Select
              value={provider}
              onValueChange={(v) => {
                if (v === "ollama" || v === "openai_compatible" || v === "credential") {
                  setProvider(v);
                }
              }}
              options={[
                { value: "ollama", label: zh ? "本机 Ollama（离线免费，推荐）" : "Local Ollama (offline, free)" },
                { value: "credential", label: zh ? "复用已配置的 AI 密钥端点" : "Reuse saved AI credential" },
                { value: "openai_compatible", label: zh ? "自定义 OpenAI 兼容 /v1 端点" : "Custom OpenAI-compatible /v1" },
              ]}
            />
          </Field>

          {provider === "credential" ? (
            <Field label={zh ? "选择 AI 密钥" : "AI credential"} id="wiki-emb-cred">
              <Select
                value={credentialId}
                onValueChange={setCredentialId}
                options={
                  credentials.length > 0
                    ? credentials.map((c) => ({ value: c.id, label: c.label }))
                    : [{ value: "", label: zh ? "暂无已配置 AI 密钥" : "No saved credentials" }]
                }
              />
            </Field>
          ) : (
            <Field label={zh ? "API 地址（/v1）" : "Base URL (/v1)"} id="wiki-emb-url">
              <Input
                value={baseUrl}
                placeholder="http://127.0.0.1:11434/v1"
                onChange={(e) => setBaseUrl(e.target.value)}
              />
            </Field>
          )}

          {provider === "ollama" && (
            <div style={{ display: "grid", gap: 6 }}>
              <div className="row" style={{ gap: 8, alignItems: "center" }}>
                <Button size="sm" loading={probing} onClick={() => void probeOllama()}>
                  {zh ? "探测本机 Ollama 模型" : "Probe local Ollama"}
                </Button>
                {ollamaProbe && (
                  <Chip tone={ollamaProbe.reachable ? "done" : "waiting"}>
                    {ollamaProbe.reachable
                      ? zh
                        ? `已连上（${ollamaProbe.models.length} 个模型）`
                        : `Connected (${ollamaProbe.models.length} models)`
                      : zh
                        ? "未检测到本机 Ollama"
                        : "Ollama unreachable"}
                  </Chip>
                )}
              </div>
              {ollamaProbe?.reachable && ollamaProbe.models.length > 0 && (
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                  {ollamaProbe.models.slice(0, 8).map((m) => (
                    <Button key={m.name} size="sm" variant={model === m.name ? "primary" : "ghost"} onClick={() => setModel(m.name)}>
                      {m.name}
                    </Button>
                  ))}
                </div>
              )}
            </div>
          )}

          <Field label={zh ? "Embedding 模型名称" : "Embedding model"} id="wiki-emb-model">
            <Input value={model} placeholder="bge-m3 / text-embedding-3-small" onChange={(e) => setModel(e.target.value)} />
          </Field>
        </div>
      </DialogBody>
      <DialogFooter>
        <Button loading={rebuildMutation.isPending} onClick={rebuild}>
          {zh ? "重建向量索引" : "Rebuild index"}
        </Button>
        <Button onClick={onClose}>{t("common.close")}</Button>
        <Button variant="primary" loading={saveMutation.isPending} onClick={save}>
          {t("common.save")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
