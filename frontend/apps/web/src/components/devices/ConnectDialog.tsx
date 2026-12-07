import { useMe } from "@vortoone/client";
import { joinFacts, LINK_POLL_MS, linkPhase, newComputerOf } from "@vortoone/client/lib/devices";
import { computerKind, isHandheld, platformOf } from "@vortoone/client/lib/machines";
import { can } from "@vortoone/client/lib/permissions";
import { appPairsWith } from "@vortoone/client/lib/server";
import { formatDate } from "@vortoone/i18n/format";
import {
  Button,
  ComputerPortrait,
  Dialog,
  DialogBody,
  DialogFooter,
  GroupHeading,
  Icon,
  PixelSpinner,
  ProviderLogo,
  useNow,
} from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { HelpLink } from "@/components/HelpLink";
import { DownloadWithGuide } from "@/components/install/guide";
import { CommandBlock } from "@/components/machine-bits";
import { useOrg } from "@/components/org-context";
import { ThisMacButton, useAgentsHere } from "@/components/ThisMac";
import { inDesktopApp } from "@/lib/desktop";
import { AndroidFlow, IphoneFlow } from "./ConnectPhone";
import { JoinRequestForm } from "./dialogs";
import { FlowFooter, type FlowProps } from "./flow";
import { installedAppPairLink, pairedComputer, type JoinedComputer } from "./pairing";
import { StatusPill } from "./parts";
import { DEVICE_STATUS_POLL_MS, useConnectLink, useDevices, useLinkState } from "./queries";

export type ConnectStep = "choose" | "this" | "server" | "computer" | "link" | "android" | "iphone";
/** Which flow the dialog opens on, and the computer a phone flow starts with. */
export interface ConnectStart {
  step: ConnectStep;
  hostId?: string | null;
}

const WIDTH: Record<ConnectStep, number> = {
  choose: 560,
  this: 560,
  server: 560,
  computer: 560,
  link: 560,
  android: 720,
  iphone: 720,
};

/**
 * "Connect a device": a chooser (this computer, another computer, a server, an Android phone, an iPhone), then each
 * flow in place. Back goes to the chooser when the dialog started there; the × and Cancel always close it.
 */
export function ConnectDialog({ start, onClose }: { start: ConnectStart | null; onClose: () => void }) {
  const { t } = useTranslation();
  const [step, setStep] = useState<ConnectStep>(start?.step ?? "choose");
  const [title, setTitle] = useState<ReactNode>(null);
  useEffect(() => {
    if (start) setStep(start.step);
  }, [start]);
  const fromChooser = start?.step === "choose";
  const back = fromChooser ? () => setStep("choose") : undefined;
  const flowProps = { onClose, onBack: back, setTitle };
  const usePairingCode = () => setStep("link");
  return (
    <Dialog
      open={start !== null}
      onOpenChange={(o) => !o && onClose()}
      title={step === "choose" ? t("devices.connect") : (title ?? t("devices.connect"))}
      leading={step === "choose" ? undefined : <FlowMark step={step} />}
      closeLabel={t("common.close")}
      width={WIDTH[step]}
    >
      {start !== null &&
        (step === "choose" ? (
          <Chooser onPick={setStep} onClose={onClose} />
        ) : step === "this" || step === "link" ? (
          <LinkFlow key={step} viaApp={step === "this"} {...flowProps} />
        ) : step === "server" ? (
          <ServerFlow {...flowProps} onPair={usePairingCode} />
        ) : step === "computer" ? (
          <ComputerFlow {...flowProps} onPair={usePairingCode} />
        ) : step === "android" ? (
          <AndroidFlow {...flowProps} hostId={start.hostId ?? null} onConnectComputer={() => setStep("choose")} />
        ) : (
          <IphoneFlow {...flowProps} hostId={start.hostId ?? null} onConnectComputer={() => setStep("choose")} />
        ))}
    </Dialog>
  );
}

const systemMark = (platform: ReturnType<typeof platformOf>) => (platform === "mac" ? "apple" : platform);

function FlowMark({ step }: { step: ConnectStep }) {
  if (step === "this")
    return <ProviderLogo id={systemMark(platformOf(navigator.userAgent))} size="sm" className="dv-tile" />;
  if (step === "computer" || step === "link")
    return (
      <span className="ac-brand ac-brand--sm ac-brand--mono" aria-hidden="true">
        <Icon name="computer" size={16} />
      </span>
    );
  const id = step === "android" ? "android" : step === "iphone" ? "apple" : "linux";
  // A server's flow shows Tux; another computer's, our own computer icon.
  return <ProviderLogo id={id} size="sm" className="dv-tile" />;
}

const thisLabel = (platform: ReturnType<typeof platformOf>) =>
  platform === "mac"
    ? "devices.choose.thisMac"
    : platform === "windows"
      ? "devices.choose.thisPc"
      : "devices.choose.thisComputer";

function Chooser({ onPick, onClose }: { onPick: (step: ConnectStep) => void; onClose: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const platform = platformOf(navigator.userAgent);
  const agentsHere = useAgentsHere();
  const option = (step: ConnectStep, mark: ReactNode, title: string, line: ReactNode, how?: ReactNode) =>
    how ? (
      // A link can't sit inside a button: the title is the button, stretched over the row, and the link sits above it.
      <div className="dv-option dv-option--stretch">
        {mark}
        <span className="dv-option__text">
          <button
            type="button"
            className="dv-option__title dv-option__hit ac-captop"
            aria-describedby={`dv-line-${step}`}
            onClick={() => onPick(step)}
          >
            {title}
          </button>
          <span className="dv-option__line" id={`dv-line-${step}`}>
            <span>
              {line} {how}
            </span>
          </span>
        </span>
        <Icon name="chevronRight" size={16} className="dv-option__arrow" />
      </div>
    ) : (
      <button type="button" className="dv-option" onClick={() => onPick(step)}>
        {mark}
        <span className="dv-option__text">
          <span className="dv-option__title ac-captop">{title}</span>
          <span className="dv-option__line">{line}</span>
        </span>
        <Icon name="chevronRight" size={16} className="dv-option__arrow" />
      </button>
    );
  const thisMark = <ProviderLogo id={systemMark(platform)} size="sm" className="dv-tile" />;
  const canPair = appPairsWith(window.location.origin);
  // The Desktop app can also register itself through ThisMacButton below.
  const thisStep: ConnectStep | null = inDesktopApp()
    ? "link"
    : isHandheld(navigator.userAgent)
      ? null
      : canPair
        ? "this"
        : "link";
  return (
    <>
      <DialogBody>
        <section aria-labelledby="dv-ch-computers">
          <GroupHeading level={3} id="dv-ch-computers" title={t("devices.choose.computers")} />
          <div className="dv-options">
            {inDesktopApp() && agentsHere ? (
              <div className="dv-option dv-wide">
                {thisMark}
                <span className="dv-option__text">
                  <span className="dv-option__title ac-captop">{t(thisLabel(platform))}</span>
                  <span className="dv-option__line">{t("devices.choose.thisLine")}</span>
                </span>
                <span className="dv-option__acts">
                  <ThisMacButton orgId={org.id} canPair={can(org, "pair_computers")} />
                </span>
              </div>
            ) : thisStep === "link" && !canPair ? (
              option(
                thisStep,
                thisMark,
                t(thisLabel(platform)),
                t("devices.pairing.requiresHttps"),
                <HelpLink slug="install-on-a-server" section="reach">
                  {t("devices.choose.httpHow")}
                </HelpLink>,
              )
            ) : (
              thisStep &&
              option(thisStep, thisMark, t(thisLabel(platform)), t("devices.choose.thisLine"))
            )}
            {option(
              "computer",
              <span className="ac-brand ac-brand--sm ac-brand--mono" aria-hidden="true">
                <Icon name="computer" size={16} />
              </span>,
              t("devices.choose.other"),
              <>
                <span className="dv-option__logos" aria-hidden="true">
                  <ProviderLogo id="apple" size="xs" />
                  <ProviderLogo id="windows" size="xs" />
                  <ProviderLogo id="linux" size="xs" />
                </span>
                {t("devices.choose.otherLine")}
              </>,
            )}
            {option(
              "server",
              <ProviderLogo id="linux" size="sm" className="dv-tile" />,
              t("devices.choose.server"),
              t("devices.pairing.serverGuide"),
            )}
          </div>
        </section>
        <section aria-labelledby="dv-ch-phones">
          <GroupHeading level={3} id="dv-ch-phones" title={t("devices.choose.phones")} />
          <div className="dv-options">
            {option(
              "android",
              <ProviderLogo id="android" size="sm" className="dv-tile" />,
              t("devices.choose.android"),
              t("devices.choose.androidLine"),
            )}
            {option(
              "iphone",
              <ProviderLogo id="apple" size="sm" className="dv-tile" />,
              t("devices.choose.iphone"),
              t("devices.choose.iphoneLine"),
            )}
          </div>
        </section>
      </DialogBody>
      <DialogFooter note={<HelpLink slug="computers">{t("devices.how")}</HelpLink>}>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
      </DialogFooter>
    </>
  );
}

/**
 * Another computer: the desktop app on it, signed in as the person, asks before it connects, and the computer shows
 * up here as theirs by itself (the devices list, refreshed by the computer events).
 */
function ComputerFlow({
  onClose,
  onBack,
  setTitle,
  onPair,
}: FlowProps & { onPair: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const myId = useMe().data?.user.id;
  const devices = useDevices(org.id, LINK_POLL_MS);
  const known = useRef<Set<string> | null>(null);
  // From a list read now, not the cache: a computer that joined while nothing watched isn't the new one.
  if (!known.current && devices.data && !devices.isFetching)
    known.current = new Set(devices.data.devices.map((d) => d.id));
  const found = known.current ? newComputerOf(devices.data?.devices, known.current, myId) : undefined;
  useEffect(() => setTitle(t("devices.computer.title")), [setTitle, t]);
  return (
    <>
      <DialogBody>
        <ol className="machine-pair__steps apps-steps small">
          <li>
            <span className="apps-step">
              <span>{t("devices.computer.step1")}</span>
              <DownloadWithGuide primary />
            </span>
          </li>
          <li>
            <span className="apps-step">
              <span>{t("devices.computer.step2")}</span>
            </span>
          </li>
          <li>
            <span className="apps-step">
              <span>{t("devices.computer.step3", { org: org.name })}</span>
            </span>
          </li>
        </ol>
        <p className="small muted">{t("devices.computer.shows")}</p>
        {found ? (
          <p className="setup-progress setup-progress--line ac-iconline" role="status">
            <Icon name="check" size={14} />
            <span>
              {t("devices.computer.connected", { name: found.name })}{" "}
              <Link
                to="/org/$orgId/settings/devices/$deviceId"
                params={{ orgId: org.id, deviceId: found.id }}
                className="ac-link"
                onClick={onClose}
              >
                {t("devices.link.openPage")}
              </Link>
            </span>
          </p>
        ) : (
          <p className="setup-progress setup-progress--line ac-iconline" role="status">
            <PixelSpinner size={14} />
            <span>{t("devices.computer.waiting")}</span>
          </p>
        )}
      </DialogBody>
      <FlowFooter
        onClose={onClose}
        onBack={onBack}
        note={
          <button type="button" className="ac-link ac-link--muted" onClick={onPair}>
            {t("devices.pairing.useCode")}
          </button>
        }
      >
        {found ? (
          <Button variant="primary" onClick={onClose}>
            {t("devices.done")}
          </Button>
        ) : undefined}
      </FlowFooter>
    </>
  );
}

function ServerFlow({ onClose, onBack, setTitle, onPair }: FlowProps & { onPair: () => void }) {
  const { t } = useTranslation();
  useEffect(() => setTitle(t("devices.link.serverTitle")), [setTitle, t]);
  return (
    <>
      <DialogBody>
        <p>{t("devices.pairing.serverNote")}</p>
        <HelpLink slug="install-on-a-server">{t("devices.pairing.serverGuide")}</HelpLink>
      </DialogBody>
      <FlowFooter
        onClose={onClose}
        onBack={onBack}
        note={
          <button type="button" className="ac-link ac-link--muted" onClick={onPair}>
            {t("devices.pairing.useCode")}
          </button>
        }
      />
    </>
  );
}

/** A one-time Desktop pairing code, with direct app launch where the system supports it. */
function LinkFlow({ viaApp, onClose, onBack, setTitle }: FlowProps & { viaApp: boolean }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const platform = platformOf(typeof navigator === "undefined" ? "" : navigator.userAgent);
  const canPair = appPairsWith(origin);
  const link = useConnectLink(org.id, "computer", canPair);
  const state = useLinkState(org.id, link.data);
  const now = useNow(link.data ? 1000 : false);
  const [joined, setJoined] = useState<JoinedComputer | null>(null);
  const completed = pairedComputer(state.data, joined);
  const joinedName = completed?.name;
  const phase = completed ? "joined" : link.data ? linkPhase(state.data, link.data.expiresAt, now) : "waiting";
  const request = state.data?.request;
  const appLink = viaApp && link.data && installedAppPairLink(platform, origin, link.data.code);
  useEffect(() => {
    if (phase === "joined") {
      setTitle(joinedName ? t("devices.link.joinedTitle", { name: joinedName }) : t("devices.pairing.joined"));
    } else if (phase === "asking" && request) {
      setTitle(t("devices.request.title", { name: request.name, org: org.name }));
    } else {
      setTitle(t(viaApp ? thisLabel(platform) : "devices.link.computerTitle"));
    }
  }, [joinedName, phase, request, platform, viaApp, org.name, setTitle, t]);

  if (completed) return <Joined joined={completed} onClose={onClose} />;
  if (phase === "asking" && request)
    return (
      <JoinRequestForm
        request={request}
        kind="computer"
        onJoined={(machineId, name) => setJoined({ machineId, name, request })}
        onDenied={() => void link.refetch()}
      />
    );
  return (
    <>
      <DialogBody>
        {!canPair ? (
          <p>
            {t("devices.pairing.requiresHttps")}{" "}
            <HelpLink slug="install-on-a-server" section="reach">{t("devices.choose.httpHow")}</HelpLink>
          </p>
        ) : link.isError ? (
          <p className="setup-progress setup-progress--line ac-iconline" role="alert">
            <Icon name="alert" size={14} />
            <span>{t("devices.pairing.failed")}</span>
            <Button size="sm" disabled={link.isFetching} onClick={() => void link.refetch()}>
              {t("common.retry")}
            </Button>
          </p>
        ) : !link.data ? (
          <PixelSpinner size={14} label={t("common.loading")} />
        ) : phase === "waiting" ? (
          <>
            {appLink && (
              <div className="dv-app">
                <Button asChild variant="primary">
                  <a href={appLink}>{t("devices.thisApp.open")}</a>
                </Button>
              </div>
            )}
            <p className="small">{t("devices.pairing.instructions")}</p>
            <dl>
              <dt>{t("devices.pairing.address")}</dt>
              <dd>
                <CommandBlock labelled command={origin} copyLabel={t("devices.pairing.copyAddress")} />
              </dd>
              <dt>{t("devices.pairing.code")}</dt>
              <dd>
                <CommandBlock labelled command={link.data.code} copyLabel={t("devices.pairing.copyCode")} />
              </dd>
            </dl>
            <p className="small muted">
              {t("devices.pairing.validUntil", {
                time: formatDate(i18n.language, link.data.expiresAt, {
                  hour: "numeric",
                  minute: "2-digit",
                  second: "2-digit",
                }),
              })}
            </p>
            <p className="setup-progress setup-progress--line ac-iconline" role="status">
              <PixelSpinner size={14} />
              <span>{t("devices.link.waitingComputer")}</span>
            </p>
          </>
        ) : (phase === "expired" || phase === "denied") && (
          <p className="setup-progress setup-progress--line ac-iconline" role="status">
            <Icon name="clock" size={14} />
            <span>
              {t(phase === "denied" ? "devices.link.denied" : "devices.pairing.expired")}{" "}
              <button type="button" className="ac-link" disabled={link.isFetching} onClick={() => void link.refetch()}>
                {t("devices.pairing.again")}
              </button>
            </span>
          </p>
        )}
        {viaApp && (
          <section className="dv-app dv-app--get" aria-labelledby="dv-app-get">
            <GroupHeading level={3} id="dv-app-get" title={t("devices.thisApp.noApp")} />
            <DownloadWithGuide />
          </section>
        )}
      </DialogBody>
      <FlowFooter
        onClose={onClose}
        onBack={onBack}
        note={<HelpLink slug="computers">{t("devices.how")}</HelpLink>}
      />
    </>
  );
}

/** The computer joined: its portrait, name and state, what it is, and Done. */
function Joined({ joined, onClose }: { joined: JoinedComputer; onClose: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const devices = useDevices(org.id, DEVICE_STATUS_POLL_MS);
  const device = devices.data?.devices.find((d) => d.id === joined.machineId);
  return (
    <>
      <DialogBody>
        <div className="ac-faceline" role="status">
          {(device || joined.request) && (
            <span className="dv-pic">
              <ComputerPortrait
                kind={computerKind(device?.os ?? joined.request?.os)}
                state={device?.status.kind === "offline" ? "offline" : "online"}
              />
            </span>
          )}
          <span className="dv-connected__text">
            <span className="dv-connected__name ac-captop">
              {device?.name || joined.name || t("devices.pairing.joined")}
              {/* Just joined and not running yet: its service is starting, not a computer gone away. */}
              {device && (
                <StatusPill
                  status={
                    !device.connectorOnly && device.status.kind === "offline"
                      ? { kind: "preparing", reason: "starting" }
                      : device.status
                  }
                />
              )}
            </span>
            {joined.request && <span className="dv-connected__facts">{joinFacts(t, joined.request)}</span>}
          </span>
        </div>
        {joined.machineId && (
          <p className="small muted">
            <Link
              to="/org/$orgId/settings/devices/$deviceId"
              params={{ orgId: org.id, deviceId: joined.machineId }}
              className="ac-link"
              onClick={onClose}
            >
              {t("devices.link.openPage")}
            </Link>
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <Button variant="primary" onClick={onClose}>
          {t("devices.done")}
        </Button>
      </DialogFooter>
    </>
  );
}
