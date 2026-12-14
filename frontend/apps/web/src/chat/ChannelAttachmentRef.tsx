import { fileIcon } from "@vortoone/client/lib/files";
import { Icon } from "@vortoone/ui";
import { createContext, useContext } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { fileSaver } from "@/components/artifacts/fileSaver";
import { useOrg } from "@/components/org-context";

/**
 * The conversation a message is shown in, for its files: a file sent in a team channel or a DM between people opens
 * only through that conversation (the server checks the file was sent there and the reader can read it).
 */
export const AttachmentConversationContext = createContext<string | null>(null);

/** A file sent in this conversation: its pill; a click downloads it. Outside a conversation it is its name only. */
export function ChannelAttachmentRef({ id, name }: { id: string; name: string }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const channelId = useContext(AttachmentConversationContext);
  const title = name.replace(/^📎\s*/u, "") || t("channel.attachmentFile");
  if (!channelId) {
    return (
      <span className="channel-ref file-ref">
        <Icon name={fileIcon(title)} />
        {title}
      </span>
    );
  }
  const label = t("share.fileRef", { title });
  return (
    <a
      href={api.chat.attachmentUrl(org.id, channelId, id)}
      className="channel-ref file-ref"
      aria-label={label}
      title={label}
      onClick={(event) => {
        event.preventDefault();
        fileSaver.save(api.chat.attachmentUrl(org.id, channelId, id), title);
      }}
    >
      <Icon name={fileIcon(title)} />
      {title}
    </a>
  );
}
