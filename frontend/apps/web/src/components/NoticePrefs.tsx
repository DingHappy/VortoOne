import {
  type NoticeCategory,
  type QuietHours,
  useNoticePrefs,
  useSetNoticePref,
  useSetQuietHours,
} from "@vortoone/client";
import { Button, Card, CardHeader, Chip, Icon, type IconName, InfoHint, Select, Switch } from "@vortoone/ui";
import { cloneElement, isValidElement, type ReactElement, type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { LoadingLine } from "@/components/Loading";
import { MyPhonesDialog } from "@/components/MemberPhones";
import { OpenOnPhoneDialog } from "@/components/OpenOnPhone";
import { PhoneKeysCard } from "@/components/PhoneKeys";
import { useOrg } from "@/components/org-context";
import { useBrowserNotices } from "@/components/WebPush";
import { inDesktopApp } from "@/lib/desktop";
import { useToast } from "@/lib/toast";

const ICONS: Record<NoticeCategory, IconName> = {
  waiting: "waiting",
  replies: "reply",
  mentions: "message",
  threads: "thread",
  tasks: "issues",
  routines: "routines",
  computers: "computer",
  reactions: "smile",
  briefs: "note",
};

/** Every half hour, for the quiet hours' two selects. */
const HALF_HOURS = Array.from({ length: 48 }, (_, n) => {
  const value = `${String(Math.floor(n / 2)).padStart(2, "0")}:${n % 2 ? "30" : "00"}`;
  return { value, label: value };
});
const QUIET_DEFAULT: QuietHours = { start: "22:00", end: "08:00" };

/**
 * Configurações › Notificações (ADR 0071 §8): where notifications reach me (this browser, my phone, the Mac app),
 * then one switch per kind for this workspace. The inbox keeps everything; these choose what becomes a push or a
 * banner.
 */
export function NoticePrefsSection() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const prefs = useNoticePrefs(org.id);
  const set = useSetNoticePref(org.id);
  const browser = useBrowserNotices();
  const phones = prefs.data?.phones ?? 0;
  const [phoneCode, setPhoneCode] = useState(false);
  const [myPhones, setMyPhones] = useState(false);
  // A member adds their own phones here (ADR-033); the owner's phone signs in with their account.
  const member = org.role !== "owner";

  return (
    <>
      <Card aria-labelledby="notice-where">
        <CardHeader id="notice-where" icon="bell" title={t("noticePrefs.whereTitle")} />
        <div className="settings-rows">
          {browser.shown && !inDesktopApp() && (
            <PrefRow
              id="notice-browser"
              icon="globe"
              label={t("noticePrefs.browser")}
              hint={browser.blocked ? undefined : t("shell.browserNoticesHint")}
              status={browser.blocked && t("shell.browserNoticesBlocked")}
              control={
                <Switch
                  checked={browser.on}
                  onCheckedChange={browser.change}
                  disabled={browser.blocked || browser.busy}
                  aria-label={t("noticePrefs.browser")}
                />
              }
            />
          )}
          {member ? (
            <PrefRow
              id="notice-phone"
              icon="phone"
              label={t("noticePrefs.phone")}
              hint={t("memberPhones.hint")}
              control={
                <Button size="sm" icon="phone" onClick={() => setMyPhones(true)}>
                  {t("memberPhones.manage")}
                </Button>
              }
            />
          ) : (
            <PrefRow
              id="notice-phone"
              icon="phone"
              label={t("noticePrefs.phone")}
              hint={phones > 0 ? t("noticePrefs.phoneOn") : undefined}
              status={phones > 0 ? undefined : t("noticePrefs.phoneOff")}
              control={
                prefs.data &&
                (phones > 0 ? (
                  <Chip icon="check" tone="done">
                    {t("noticePrefs.on")}
                  </Chip>
                ) : (
                  <Button size="sm" icon="phone" onClick={() => setPhoneCode(true)}>
                    {t("shell.openOnPhone")}
                  </Button>
                ))
              }
            />
          )}
          <PrefRow id="notice-mac" icon="computerMac" label={t("noticePrefs.mac")} hint={t("noticePrefs.macHelp")} />
        </div>
        <OpenOnPhoneDialog open={phoneCode} onClose={() => setPhoneCode(false)} />
        <MyPhonesDialog open={myPhones} onClose={() => setMyPhones(false)} />
      </Card>

      {!member && <PhoneKeysCard />}

      <Card aria-labelledby="notice-what">
        <CardHeader id="notice-what" icon="preference" title={t("noticePrefs.whatTitle")} />
        {prefs.data ? (
          <div className="settings-rows">
            {prefs.data.categories.map((c) => (
              <PrefRow
                key={c.id}
                id={`notice-${c.id}`}
                icon={ICONS[c.id]}
                label={t(`noticePrefs.category.${c.id}.title`)}
                hint={t(`noticePrefs.category.${c.id}.help`)}
                control={
                  <Switch
                    checked={c.on}
                    onCheckedChange={(on) =>
                      set.mutate(
                        { category: c.id, on },
                        { onError: () => toast.show(t("noticePrefs.failed"), "error") },
                      )
                    }
                    aria-label={t(`noticePrefs.category.${c.id}.title`)}
                  />
                }
              />
            ))}
            {member && prefs.data.quiet !== undefined && <QuietRow quiet={prefs.data.quiet} />}
          </div>
        ) : prefs.isError ? (
          <p className="muted">{t("noticePrefs.loadFailed")}</p>
        ) : (
          <LoadingLine width={320} />
        )}
      </Card>
    </>
  );
}

/** ADR-033: a member's own quiet hours — off, or from one half hour to another (may cross midnight). */
function QuietRow({ quiet }: { quiet: QuietHours | null }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const set = useSetQuietHours(org.id);
  const save = (next: QuietHours | null) =>
    set.mutate(next, { onError: () => toast.show(t("noticePrefs.failed"), "error") });
  const toggle = (
    <Switch
      checked={quiet !== null}
      disabled={set.isPending}
      onCheckedChange={(on) => save(on ? QUIET_DEFAULT : null)}
      aria-label={t("noticePrefs.quietTitle")}
    />
  );
  if (quiet === null)
    return (
      <PrefRow
        id="notice-quiet"
        icon="clock"
        label={t("noticePrefs.quietTitle")}
        hint={t("noticePrefs.quietHelp")}
        control={toggle}
      />
    );
  return (
    <PrefRow
      id="notice-quiet"
      icon="clock"
      label={t("noticePrefs.quietTitle")}
      hint={t("noticePrefs.quietHelp")}
      actions={
        <>
          <Select
            value={quiet.start}
            onValueChange={(start) => save({ ...quiet, start })}
            aria-label={t("noticePrefs.quietFrom")}
            options={HALF_HOURS}
          />
          <Select
            value={quiet.end}
            onValueChange={(end) => save({ ...quiet, end })}
            aria-label={t("noticePrefs.quietTo")}
            options={HALF_HOURS}
          />
          {toggle}
        </>
      }
    />
  );
}

/**
 * One line of the person's own settings: its icon (or their face), its name with an ⓘ for what it does (`hint`), then
 * its control, centred on each other. Under the name only what must stay in sight (`status`: why the control is off,
 * the value a line opens to); a value before the control (`value`: the plan it uses, a card's day and hour, on a phone
 * under the name of a line with a switch). With `onOpen` the whole line is a
 * button that opens something, a chevron at its end, and it takes no ⓘ (a button can't hold one). With a switch a press
 * anywhere on the line toggles it, its name the switch's label. Several controls (`actions`: a day, an hour and Parar de
 * receber) go under the words when they don't fit beside them, from the words' edge; one control keeps its place.
 */
export function PrefRow({
  id,
  icon,
  lead,
  label,
  hint,
  status,
  value,
  control,
  actions,
  onOpen,
}: {
  id: string;
  icon?: IconName;
  /** In place of the icon: the person's face. */
  lead?: ReactNode;
  label: string;
  /** What the setting does, behind an ⓘ beside the name: plain sentences only. */
  hint?: ReactNode;
  /** What must stay in sight under the name: why the control is off, what it waits on, what the line opens to. */
  status?: ReactNode;
  /** A value before the control (a plan's logo and name, a card's day and hour selects, who a switch is for). */
  value?: ReactNode;
  control?: ReactNode;
  /** In place of `control`: several controls or buttons, which wrap under the words rather than keep their place. */
  actions?: ReactNode;
  onOpen?: () => void;
}) {
  const { t } = useTranslation();
  const toggle = isValidElement(control) && control.type === Switch;
  const switchId = toggle ? ((control.props as { id?: string }).id ?? `${id}-switch`) : undefined;
  const described = [hint && !onOpen && `${id}-help`, status && `${id}-status`].filter(Boolean).join(" ");
  const end = toggle
    ? cloneElement(control as ReactElement<{ id?: string; "aria-describedby"?: string }>, {
        id: switchId,
        "aria-describedby": described || undefined,
      })
    : control;
  const name = toggle ? (
    // The switch's label, stretched over the line (`.settings-row__hit`), so a press on its words or its room toggles.
    <label htmlFor={switchId} className="settings-row__label settings-row__hit">
      {label}
    </label>
  ) : (
    <span className="settings-row__label">{label}</span>
  );
  const face = (
    <span className="settings-row__icon" aria-hidden="true">
      {lead ?? (icon && <Icon name={icon} size={16} />)}
    </span>
  );
  const words = (
    <span className={actions ? "settings-row__text" : "settings-row__text ac-actrow__text"}>
      {hint && !onOpen ? (
        <span className="ac-hintline">
          {name}
          <InfoHint id={`${id}-help`} name={t("common.about", { label })}>
            {hint}
          </InfoHint>
        </span>
      ) : (
        name
      )}
      {status && (
        <span className="settings-row__status" id={`${id}-status`}>
          {status}
        </span>
      )}
    </span>
  );
  // The icon and the words are the line's words: controls under them start from the row's edge, never leaving the
  // icon a column beside three lines.
  if (actions)
    return (
      <div className="settings-row settings-row--lead settings-row--acts ac-actline">
        <span className="settings-row__lead">
          {face}
          {words}
        </span>
        <span className="settings-row__end">{actions}</span>
      </div>
    );
  const body = (
    <>
      {face}
      {words}
      {value && <span className="settings-row__value">{value}</span>}
      {onOpen ? (
        <Icon name="chevronRight" size={16} className="settings-row__chevron" />
      ) : (
        end && <div className="settings-row__end">{end}</div>
      )}
    </>
  );
  if (onOpen)
    return (
      <button type="button" className="settings-row ac-actrow settings-row--lead settings-row--open" onClick={onOpen}>
        {body}
      </button>
    );
  return (
    <div
      className={
        toggle
          ? "settings-row ac-actrow settings-row--lead settings-row--toggle"
          : "settings-row ac-actrow settings-row--lead"
      }
    >
      {body}
    </div>
  );
}
