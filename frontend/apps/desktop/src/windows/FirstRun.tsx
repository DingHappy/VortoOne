import { helpDocument } from "@vortoone/i18n/help";
/**
 * The welcome window: choose to run VortoOne here or connect to an existing server.
 * Connect can discover servers on the Tailscale network and open installation instructions. A connect link (`vortoone://connect`) opens here
 * too: the server in large type, nothing changes before Connect. Choosing a server opens the main window there
 * and closes this one. A pair link (`vortoone://pair`) asks to connect this computer instead (`PairLinkSheet`).
 */
import {
  type ConnectLink,
  connectLink,
  isLoopback,
  parseConnectLink,
  type ServerCheck,
} from "@vortoone/client/lib/server";
import { isEmail } from "@vortoone/client/lib/text";
import {
  Avatar,
  Button,
  Chip,
  ComputerPortrait,
  Field,
  Icon,
  type IconName,
  Input,
  PixelSpinner,
  PlaceScene,
  Select,
  Switch,
  useNow,
} from "@vortoone/ui";
import { type FormEvent, type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useHost } from "../app";
import {
  type Candidate,
  CHECK_MS,
  type ConnectProblem,
  connectionInput,
  connectOutcome,
  escapeAction,
  type FirstScreen,
  foundServers,
  isWorkspaceInvitation,
  type LinkView,
  LOOK_MS,
  linkView,
  ownAddresses,
  PROBLEM_TEXT,
  terminalStartCommand,
} from "../control/first-run";
import {
  FAIL_TEXT,
  failedStep,
  hereView,
  type LocalServerStatus,
  ownerless,
  pause,
  type ReachStage,
  SETUP_DONE_MS,
  type SetupStep,
  type StepChange,
  setupSteps,
  stepClock,
  stepPacer,
  stepStates,
  tailscaleFrom,
} from "../control/local-server";
import { parsePairLink } from "../control/pair";
import { serverKind, serverName } from "../control/server";
import { useAppInfo, useOnShown, usePref, useTailnet, writePref } from "../hooks";
import { hostSupports } from "../host/types";
import { type AppLocale, detectedLocale, LOCALE_PREF, locales, switchDesktopLocale } from "../i18n";
import { BrandFace, CommandCopy } from "../ui/bits";
import { CopyDetails, ReachProblem, ReachProgress, ReachRow, ServerTile } from "../ui/here";
import { hintFor, PrefRow } from "../ui/settings";
import { elapsedClock, shortPath } from "../ui/time";
import { useToast } from "../ui/Toast";
import { PairLinkSheet } from "./Pair";

const PROBLEM_HOSTLESS: ReadonlySet<ConnectProblem> = new Set(["invalid", "invalid-invite"]);

export function FirstRun() {
  const { t } = useTranslation();
  const host = useHost();
  const toast = useToast();
  const [screen, setScreen] = useState<FirstScreen>("choose");
  // Opened by the site's "Add a workspace" (ADR 0154): its first screen says so.
  const [adding, setAdding] = useState(false);
  const [trail, setTrail] = useState<FirstScreen[]>([]);
  // `typed`: the sheet confirms an address typed or picked in Connect, so Cancel goes back there with it.
  const [link, setLink] = useState<{ raw: string; parsed: ConnectLink | null; view: LinkView; typed?: boolean } | null>(
    null,
  );
  // The VortoOne this computer runs (the app's, or one from the terminal): named as such, never by its address,
  // and its owner page opened directly while it waits for one.
  const [local, setLocal] = useState<LocalServerStatus | null>(null);
  const [localReadFailed, setLocalReadFailed] = useState(false);
  const [localReadAttempt, setLocalReadAttempt] = useState(0);
  // Connect's address: it stays when a sheet about it is cancelled (the screen comes back new).
  const [address, setAddress] = useState("");
  const [invitation, setInvitation] = useState("");
  const [joining, setJoining] = useState(false);
  const [joinFailed, setJoinFailed] = useState(false);
  // The setup's screen is up (running, failed or done): Esc and the window shown again leave it on screen.
  const settingUp = useRef(false);
  const setSettingUp = useCallback((busy: boolean) => {
    settingUp.current = busy;
  }, []);
  // A pair link on screen; `seq` makes a newer one start over.
  const [pair, setPair] = useState<{ server: string; code: string; seq: number } | null>(null);
  const linkSeq = useRef(0);
  const screenRef = useRef(screen);
  screenRef.current = screen;

  const go = useCallback(
    (next: FirstScreen) => {
      setTrail((t) => [...t, screen]);
      setScreen(next);
    },
    [screen],
  );
  const back = useCallback(() => {
    linkSeq.current += 1;
    if (screenRef.current === "join") setInvitation("");
    setTrail((t) => {
      const prev = t[t.length - 1];
      if (prev) setScreen(prev);
      return t.slice(0, -1);
    });
  }, []);

  const finish = useCallback(
    async (server: string, page?: string) => {
      await host.chooseServer(server, page);
      await host.hideWindow("welcome").catch(() => {});
    },
    [host],
  );

  /** A server confirmed in large type (a link, or a typed address whose own address is another host). */
  const confirm = useCallback(
    async (server: string) => {
      const seq = linkSeq.current;
      const from = screenRef.current;
      const { current } = await host.servers();
      if (seq !== linkSeq.current || from !== screenRef.current) return;
      const view: LinkView = {
        kind: "ask",
        server,
        question: "question",
        button: "connect",
        leave: current && current !== server ? serverName(current) : null,
      };
      setLink({ raw: "", parsed: { server }, view, typed: true });
      go("link");
    },
    [host, go],
  );

  /** A connect link: checked before it shows; the newest one replaces any still on screen. */
  const openLink = useCallback(
    async (raw: string, typed = false) => {
      const seq = ++linkSeq.current;
      if (isWorkspaceInvitation(raw)) {
        setAddress("");
        setJoinFailed(false);
        setInvitation(raw);
        setTrail(typed ? ["choose", screenRef.current] : ["choose"]);
        setScreen("join");
        return;
      }
      const asked = parsePairLink(raw);
      if (asked) {
        setPair({ ...asked, seq });
        const from = screenRef.current;
        if (from !== "pair") setTrail((t) => [...t, from]);
        setScreen("pair");
        return;
      }
      const parsed = parseConnectLink(raw, { allowHttp: "loopback" });
      const current = await host.servers().then((list) => list.current, () => null);
      if (seq !== linkSeq.current) return;
      setLink({ raw, parsed, view: linkView(parsed, "checking", current), typed });
      // Cancel comes back to where the person was.
      const from = screenRef.current;
      if (from !== "link") setTrail((t) => [...t, from]);
      setScreen("link");
      if (!parsed) return;
      const check = await host.checkServer(parsed.server).catch(() => ({
        ok: false, server: parsed.server, problem: "unreachable",
      }) as const);
      if (seq !== linkSeq.current) return;
      const view = linkView(parsed, check, current);
      if (view.kind === "front") {
        await finish(view.server).catch(() => {
          if (seq !== linkSeq.current) return;
          toast(t("desktop.common.error"), "alert");
          setLink({ raw, parsed, typed, view: {
            kind: "ask", server: view.server, question: "question", button: "connect", leave: null,
          } });
        });
        return;
      }
      setLink({ raw, parsed, view, typed });
    },
    [host, finish, t, toast],
  );

  // How it opened: taken when it's made, and each time it shows again.
  const takeMode = useCallback(() => {
    void host
      .welcomeMode()
      .then((mode) => {
        setAdding(mode === "add");
        // No account left on the server the app runs, or it was just erased: straight to Run here's form, which
        // makes the new owner.
        const at = screenRef.current;
        if (mode !== "owner" || at === "link" || at === "pair" || at === "join" || settingUp.current) return;
        setTrail(["choose"]);
        setScreen("here");
      })
      .catch(() => setAdding(false));
  }, [host]);
  useEffect(takeMode, [takeMode]);

  useEffect(() => {
    let live = true;
    setLocalReadFailed(false);
    const accept = (status: LocalServerStatus) => {
      if (typeof status.bundled !== "boolean") return setLocalReadFailed(true);
      setLocal(status);
      setLocalReadFailed(false);
    };
    void host
      .localServer()
      .then((s) => { if (live) accept(s); })
      .catch(() => { if (live) setLocalReadFailed(true); });
    const off = host.onLocalServer(accept);
    return () => {
      live = false;
      off();
    };
  }, [host, localReadAttempt]);
  const own = ownAddresses(local?.run || local?.installed === "terminal" ? local : null);

  // A link waiting when the window opens, and any that arrives while it's open.
  useEffect(() => {
    const take = () =>
      void host
        .takeLink()
        .then((raw) => {
          if (raw) void openLink(raw);
        })
        .catch(() => {});
    take();
    return host.onLink(take);
  }, [host, openLink]);

  // Opened again ("Add a server…"): from the start, unless a link or the setup is on screen.
  useOnShown("welcome", () => {
    takeMode();
    // A link or pair screen whose sheet is gone has nothing to draw: it starts over too.
    if ((screen === "link" && link) || (screen === "pair" && pair) || (screen === "join" && invitation) || settingUp.current) return;
    setTrail([]);
    setScreen("choose");
    setAddress("");
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const action = escapeAction(trail.length, settingUp.current);
      if (action === "back") back();
      else if (action === "close")
        void host.servers().then(({ current }) => {
          if (current) void host.hideWindow("welcome").catch(() => {});
        });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [host, trail, back]);

  const join = async () => {
    if (!invitation || settingUp.current) return;
    const seq = linkSeq.current;
    settingUp.current = true;
    setJoining(true);
    setJoinFailed(false);
    try {
      await host.joinWorkspace(invitation);
      if (seq !== linkSeq.current) return;
      setInvitation("");
      setTrail([]);
      setScreen("choose");
      await host.hideWindow("welcome").catch(() => {});
    } catch {
      if (seq === linkSeq.current) setJoinFailed(true);
    } finally {
      settingUp.current = false;
      setJoining(false);
    }
  };

  return (
    <div className="dk-fr" data-screen={screen}>
      <div className="dk-fr__body" key={screen}>
        {screen === "choose" && (
          <WelcomeActions
            adding={adding}
            bundled={local?.bundled}
            onContinue={go}
            retryLocalStatus={localReadFailed ? () => setLocalReadAttempt((n) => n + 1) : undefined}
          />
        )}
        {screen === "install" && <Install onBack={back} />}
        {screen === "join" && (
          <>
            <h1>{t("desktop.connect.joinWorkspace")}</h1>
            <p className="dk-lead">{t("desktop.connect.joinHere")}</p>
            <div className="dk-fr__acts">
              <Button variant="primary" disabled={joining} onClick={() => void join()}>
                {joining ? <><PixelSpinner size={14} color="sky" />{t("desktop.status.starting")}</> : t("desktop.common.continue")}
              </Button>
              <Button disabled={joining} onClick={back}>{t("desktop.common.cancel")}</Button>
            </div>
            {joinFailed && <p className="dk-help" role="alert">{t("desktop.connect.joinFailed")}</p>}
          </>
        )}
        {(screen === "invite" || screen === "connect") && (
          <Connect
            inviteOnly={screen === "invite"}
            onBack={back}
            onManualAddress={() => go("connect")}
            onInstall={() => go("install")}
            local={local}
            own={own}
            address={address}
            onAddress={setAddress}
            onUse={finish}
            onConfirm={confirm}
            onLink={openLink}
          />
        )}
        {screen === "here" && (
          <RunHere onBack={back} onUse={finish} onConfirm={confirm} onLink={openLink} onBusy={setSettingUp} />
        )}
        {screen === "link" && link && (
          <LinkSheet
            view={link.view}
            own={own}
            onRetry={() => void (link.raw ? openLink(link.raw, link.typed) : link.parsed && confirm(link.parsed.server))}
            onAccept={(server, page) => void finish(server, page).catch(() => toast(t("desktop.common.error"), "alert"))}
            onCancel={() => {
              linkSeq.current += 1;
              setLink(null);
              // An address typed in Connect: back there with it, as Esc does.
              if (link.typed && trail.length > 0) return back();
              void host.servers().then(({ current }) => {
                if (current) void host.hideWindow("welcome").catch(() => {});
                else if (trail.length > 0) back();
                else setScreen("choose");
              });
            }}
          />
        )}
        {screen === "pair" && pair && (
          <PairLinkSheet
            key={pair.seq}
            server={pair.server}
            code={pair.code}
            onClose={() => {
              setPair(null);
              void host.servers().then(({ current }) => {
                if (current) void host.hideWindow("welcome").catch(() => {});
                else if (trail.length > 0) back();
                else setScreen("choose");
              });
            }}
          />
        )}
      </div>
    </div>
  );
}

function WelcomeActions({
  adding,
  bundled,
  onContinue,
  retryLocalStatus,
}: {
  adding: boolean;
  bundled?: boolean;
  onContinue: (next: "here" | "invite" | "connect") => void;
  retryLocalStatus?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { platform } = useHost();
  const [, setLanguage] = usePref<AppLocale>(LOCALE_PREF, detectedLocale());
  const language = locales.find(({ code }) => code === i18n.resolvedLanguage)?.code ?? detectedLocale();
  return (
    <div className="dk-choose">
      <div className="dk-choose__sky">
        <PlaceScene place={bundled === false ? "box" : "here"} computer={platform} shape="tall" />
        <span className="dk-choose__brand" aria-hidden="true">
          <BrandFace size="sm" />
          VortoOne
        </span>
      </div>
      <div className="dk-choose__main">
        <div className="dk-choose__language">
          <Select
            aria-label={t("shell.language")}
            value={language}
            size="sm"
            align="end"
            options={locales.map(({ code, label }) => ({ value: code, label }))}
            onValueChange={(code) => {
              setLanguage(code);
              switchDesktopLocale(i18n, code, platform);
            }}
          />
        </div>
        <h1 id="choose-server-location">
          {t(adding ? "desktop.first.addTitle" : "desktop.place.welcome")}
        </h1>
        <div className="dk-choose__destinations" role="group" aria-labelledby="choose-server-location">
          {bundled !== false && (
            <button
              type="button"
              className="dk-choose__destination dk-choose__destination--primary"
              disabled={!bundled}
              onClick={() => onContinue("here")}
            >
              <Icon name="computer" size={20} />
              <span>
                <strong>{t(platform === "mac" ? "desktop.place.startHereMac" : "desktop.place.startHereComputer")}</strong>
                <small>{t("desktop.place.startHereText")}</small>
              </span>
              <Icon name="arrowRight" size={16} />
            </button>
          )}
          {retryLocalStatus && (
            <p className="dk-help" role="alert">
              {t("desktop.common.error")}{" "}
              <Button variant="link" onClick={retryLocalStatus}>{t("desktop.common.retry")}</Button>
            </p>
          )}
          <button type="button" className="dk-choose__destination" onClick={() => onContinue("invite")}>
            <Icon name="globe" size={20} />
            <strong>{t("desktop.connect.inviteAction")}</strong>
            <Icon name="arrowRight" size={16} />
          </button>
          <div className="dk-choose__destination dk-choose__destination--cloud">
            <Icon name="cloud" size={20} />
            <strong>{t("desktop.place.cloudService")}</strong>
            <span className="dk-choose__status">{t("desktop.place.cloudAccountPending")}</span>
          </div>
        </div>
        <button type="button" className="ac-link dk-link dk-choose__manual" onClick={() => onContinue("connect")}>
          {t("desktop.connect.manualAddress")}
        </button>
      </div>
    </div>
  );
}

function BackLink({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" className="dk-fr__back" onClick={onClick}>
      <Icon name="chevronLeft" size={14} />
      {label}
    </button>
  );
}

/**
 * "Num computador sempre ligado": the one-command install (ADR 0060 §1) in two steps, run on the computer that stays
 * on, whose last line is the link that opens it here; and the same as words to send to whoever installs it.
 */
function Install({ onBack }: { onBack: () => void }) {
  const { t, i18n } = useTranslation();
  const host = useHost();
  const guide = helpDocument("install-on-a-server", i18n.language);
  const [failed, setFailed] = useState(false);
  const openGuide = async () => {
    setFailed(false);
    try {
      await host.openExternal(
        "https://github.com/DingHappy/VortoOne/blob/main/docs/INSTALL_SERVER.md",
      );
    } catch {
      setFailed(true);
    }
  };
  return (
    <>
      <BackLink label={t("desktop.common.back")} onClick={onBack} />
      <h1 className="dk-fr__h1sm">{guide.title}</h1>
      <p className="dk-lead">{guide.summary}</p>
      <div className="dk-fr__acts">
        <Button icon="external" onClick={() => void openGuide()}>
          {t("desktop.connect.installGuide")}
        </Button>
        <Button onClick={onBack}>{t("desktop.place.haveOneLink")}</Button>
      </div>
      {failed && (
        <p className="dk-help" role="alert">
          {t("desktop.common.error")}
        </p>
      )}
    </>
  );
}
/**
 * What's wrong with an address, with the one thing that fixes it where the app can do it: its updates for a server
 * newer than this app, Tailscale's app for a server on a Tailscale network it can't reach.
 */
function ProblemLine({ problem, host: where }: { problem: ConnectProblem; host: string }) {
  const { t } = useTranslation();
  const host = useHost();
  const tailnet = useTailnet(problem === "unreachable-tailnet");
  const action =
    problem === "app-too-old"
      ? {
          label: t("desktop.connect.checkUpdates"),
          run: () => {
            writePref("prefsTab", "updates");
            void host.showWindow("prefs").catch(() => {});
          },
        }
      : problem === "unreachable-tailnet" && tailscaleFrom(host.platform, tailnet) === "app"
        ? { label: t("desktop.here.openTailscale"), run: () => void host.openTailscale("app").catch(() => {}) }
        : null;
  return (
    <span className="dk-honest dk-fr__problem ac-iconline" role="alert">
      <Icon name="alert" size={16} />
      <span>
        {t(PROBLEM_TEXT[problem], PROBLEM_HOSTLESS.has(problem) ? {} : { host: where })}
        {action && (
          <>
            {" "}
            <button type="button" className="ac-link dk-link" onClick={action.run}>
              {action.label}
            </button>
          </>
        )}
      </span>
    </span>
  );
}

const wait = (ms: number) => new Promise<"late">((r) => setTimeout(() => r("late"), ms));

/**
 * The address, what was found, and the one-command setup for a server that has none yet. Discovery lists each server
 * as soon as its check answers, one that answered with a problem with that problem, and can look again. While this
 * computer's Tailscale is off it says the servers there can't show up. The address typed stays when a sheet about it
 * is cancelled (`address` lives in the window).
 */
function Connect({
  inviteOnly,
  onBack,
  onManualAddress,
  onInstall,
  local,
  own,
  address,
  onAddress,
  onUse,
  onConfirm,
  onLink,
}: {
  inviteOnly: boolean;
  onBack: () => void;
  onManualAddress: () => void;
  /** "Don't have one yet?": the always-on install. */
  onInstall: () => void;
  /** The VortoOne this computer runs or has from the terminal (its owner claim, while it waits for one). */
  local: LocalServerStatus | null;
  /** Its addresses (`ownAddresses`). */
  own: readonly string[];
  address: string;
  onAddress: (address: string) => void;
  onUse: (server: string, page?: string) => Promise<void>;
  onConfirm: (server: string) => Promise<void>;
  onLink: (raw: string, typed?: boolean) => Promise<void>;
}) {
  const { t } = useTranslation();
  const host = useHost();
  const toast = useToast();
  const tailnet = useTailnet(!inviteOnly);
  const [checking, setChecking] = useState(false);
  const submitting = useRef(false);
  const [problem, setProblem] = useState<{ problem: ConnectProblem; host: string } | null>(null);
  const [looking, setLooking] = useState(!inviteOnly);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [checks, setChecks] = useState<(ServerCheck | null)[]>([]);
  // "Look again" bumps it: discovery runs once more from the start.
  const [scan, setScan] = useState(0);
  useEffect(() => () => { submitting.current = false; }, []);

  // Discovery: this computer and the Tailscale network. The list comes within LOOK_MS, then each candidate's check
  // within CHECK_MS of its own; only servers that answered show, each as soon as it did.
  // biome-ignore lint/correctness/useExhaustiveDependencies: `scan` asks for the search again
  useEffect(() => {
    if (inviteOnly) return;
    let live = true;
    setLooking(true);
    setCandidates([]);
    setChecks([]);
    void (async () => {
      const listed = await Promise.race([host.discover().catch(() => [] as Candidate[]), wait(LOOK_MS)]);
      if (!live) return;
      if (listed === "late" || listed.length === 0) return setLooking(false);
      setCandidates(listed);
      setChecks(listed.map(() => null));
      await Promise.race([
        Promise.all(
          listed.map(async (c, i) => {
            const check = await host.checkServer(c.server).catch(() => null);
            if (live) setChecks((now) => now.map((x, j) => (j === i ? check : x)));
          }),
        ),
        wait(CHECK_MS),
      ]);
      if (live) setLooking(false);
    })();
    return () => {
      live = false;
    };
  }, [host, inviteOnly, scan]);
  const found = foundServers(candidates, checks);

  // A server on this computer still waiting for its owner: the app knows its owner link, so its page opens.
  const claimHere = (server: string) =>
    local?.claim && (isLoopback(server) || own.includes(server))
      ? connectLink(local.url ?? server, { claim: local.claim })
      : null;

  const submit = async (input: string) => {
    if (submitting.current) return;
    const connection = connectionInput(input, inviteOnly);
    const typed = connection.kind === "server" ? connection.target : null;
    if (typed && !typed.ok) return setProblem({ problem: typed.problem, host: typed.host });
    submitting.current = true;
    setProblem(null);
    setChecking(true);
    try {
      if (connection.kind === "link") {
        await onLink(connection.raw, true);
        return;
      }
      if (!typed) return;
      const check = await host.checkServer(typed.server).catch(() => ({
        ok: false, server: typed.server, problem: "unreachable",
      }) as const);
      if (!submitting.current) return;
      const outcome = connectOutcome(typed.server, check, own, typed.page);
      const claim = outcome.kind === "problem" && outcome.problem === "no-owner" ? claimHere(typed.server) : null;
      if (claim) await onLink(claim);
      else if (outcome.kind === "problem") setProblem(outcome);
      else if (outcome.kind === "use") await onUse(outcome.server, outcome.page);
      else await onConfirm(outcome.server);
    } catch {
      if (submitting.current) toast(t("desktop.common.error"), "alert");
    } finally {
      if (submitting.current) {
        submitting.current = false;
        setChecking(false);
      }
    }
  };
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (address.trim()) void submit(address);
  };
  const hereCount = found.filter((o) => o.where === "here").length;

  return (
    <>
      <BackLink label={t("desktop.common.back")} onClick={onBack} />
      <h1>{t(inviteOnly ? "desktop.connect.joinWorkspace" : "desktop.connect.title")}</h1>
      <form className="dk-fr__form" onSubmit={onSubmit} autoComplete="off">
        <Input
          autoFocus
          value={address}
          autoComplete="off"
          readOnly={checking}
          placeholder={t(inviteOnly ? "desktop.connect.invitePlaceholder" : "desktop.connect.placeholder")}
          aria-label={t(inviteOnly ? "desktop.connect.invitePlaceholder" : "desktop.connect.label")}
          aria-describedby={problem ? undefined : "connect-address-hint"}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          invalid={problem !== null}
          onChange={(e) => {
            onAddress(e.target.value);
            setProblem(null);
          }}
        />
        <Button type="submit" variant="primary" disabled={!address.trim() || checking}>
          {checking ? (
            <>
              <PixelSpinner size={14} color="sky" />
              {t("desktop.connect.checking")}
            </>
          ) : (
            t("desktop.connect.go")
          )}
        </Button>
      </form>
      {problem ? (
        <ProblemLine problem={problem.problem} host={problem.host} />
      ) : (
        <span className="dk-help" id="connect-address-hint">
          {t(inviteOnly ? "desktop.connect.inviteHint" : "desktop.connect.addressOrInvite")}
        </span>
      )}
      {found.length > 0 && (
        <section className="dk-fr__found" aria-label={t("desktop.connect.found")}>
          <h2 className="dk-ctitle">{t("desktop.connect.found")}</h2>
          {found.map((f) => {
            const mine = f.where === "here" || own.includes(f.server);
            const claim = f.problem === "no-owner" ? claimHere(f.server) : null;
            // Used as is; one with a problem only when the app can take it from there (its owner page here).
            const usable = !f.problem || claim !== null;
            return (
              <div key={f.server} className="dk-fr__foundrow">
                <ServerTile kind={f.where} />
                <span className="dk-fr__foundtext">
                  {/* This computer by its name; its address only when more than one answers here. */}
                  <b>{mine ? t("desktop.link.chipHere") : serverName(f.server)}</b>
                  <small>
                    {f.problem && !claim
                      ? t(PROBLEM_TEXT[f.problem], { host: mine ? t("desktop.link.thisServer") : serverName(f.server) })
                      : f.where === "tailnet"
                        ? t("desktop.connect.foundTailnet")
                        : hereCount > 1
                          ? `${t("desktop.connect.foundHere")} · ${serverName(f.server)}`
                          : claim
                            ? t("desktop.connect.foundNoOwner")
                            : t("desktop.connect.foundHere")}
                  </small>
                </span>
                {usable && (
                  <Button
                    size="sm"
                    disabled={checking}
                    onClick={() => void (claim ? onLink(claim) : submit(f.server))}
                  >
                    {claim ? t("desktop.connect.setUp") : t("desktop.connect.use")}
                  </Button>
                )}
              </div>
            );
          })}
        </section>
      )}
      {!inviteOnly && (looking ? (
        <p className="dk-fr__looking" aria-live="polite">
          <PixelSpinner size={14} color="sky" />
          <span className="dk-shimmer">{t("desktop.connect.looking")}</span>
        </p>
      ) : (
        <p className="dk-help dk-fr__lookagain">
          {found.length === 0 && <>{t("desktop.connect.noneFound")} </>}
          <button type="button" className="ac-link dk-link" onClick={() => setScan((n) => n + 1)}>
            {t("desktop.connect.lookAgain")}
          </button>
        </p>
      ))}
      {tailnet?.state === "off" && (
        <p className="dk-help dk-fr__tailnet ac-iconline">
          <Icon name="globe" size={14} />
          <span>
            {t("desktop.connect.tailnetOff")}
            {tailscaleFrom(host.platform, tailnet) === "app" && (
              <>
                {" "}
                <button
                  type="button"
                  className="ac-link dk-link"
                  onClick={() => void host.openTailscale("app").catch(() => {})}
                >
                  {t("desktop.here.openTailscale")}
                </button>
              </>
            )}
          </span>
        </p>
      )}
      <p className="dk-help dk-fr__noneyet">
        {!inviteOnly && <>{t("desktop.connect.noneYet")} </>}
        <button type="button" className="ac-link dk-link" onClick={inviteOnly ? onManualAddress : onInstall}>
          {t(inviteOnly ? "desktop.connect.manualAddress" : "desktop.place.goBox")}
        </button>
      </p>
    </>
  );
}

/**
 * VortoOne on this computer, inside the app: the owner's name and email (until the owner exists), reach
 * through Tailscale (off), usage statistics (off; as they were, for one that ran here before), then Start, and the
 * steps as the app runs them, each problem on its own step. One installed from the terminal already runs here:
 * Use it (its owner page while it waits for one); installed but not running: it starts there. The app runs it
 * already: open it.
 */
function RunHere({
  onBack,
  onUse,
  onConfirm,
  onLink,
  onBusy,
}: {
  onBack: () => void;
  onUse: (server: string) => Promise<void>;
  onConfirm: (server: string) => Promise<void>;
  onLink: (raw: string) => Promise<void>;
  /** The setup's screen is up (Esc and the window shown again leave it on screen). */
  onBusy: (busy: boolean) => void;
}) {
  const { t } = useTranslation();
  const host = useHost();
  const toast = useToast();
  const info = useAppInfo();
  const emailRequired = hostSupports(info, "localEmailRequired");
  const canUsage = hostSupports(info, "localUsage");
  const [status, setStatus] = useState<LocalServerStatus | null>(null);
  const [statusFailed, setStatusFailed] = useState(false);
  // A server (a Docker install) answering on this computer when the app doesn't run one: checked once.
  const [answering, setAnswering] = useState<string | null | undefined>(undefined);
  const [optionalOpen, setOptionalOpen] = useState(false);
  const tailnet = useTailnet(optionalOpen);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [reach, setReach] = useState(false);
  const [usage, setUsage] = useState(false);
  // Start was pressed with a field missing: each one says what it needs.
  const [tried, setTried] = useState(false);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [problem, setProblem] = useState<{ problem: ConnectProblem; host: string } | null>(null);
  const [checking, setChecking] = useState(false);
  // Reach ended with a warning: the window stays until the person read it (the main window is already open).
  const warned = useRef(false);
  const mounted = useRef(false);
  // This run's steps go on screen one by one (the setup itself is over in a blink).
  const pacer = useRef<ReturnType<typeof stepPacer> | null>(null);

  const read = useCallback(() => {
    setStatusFailed(false);
    void host
      .localServer()
      .then((s) => {
        if (typeof s.bundled !== "boolean") {
          setStatusFailed(true);
          return;
        }
        setStatus(s);
        if (s.systemName) setName((n) => n || (s.systemName ?? ""));
        // One that ran here before starts again as it was.
        setReach(s.reach);
        setUsage(s.usage);
      })
      .catch(() => setStatusFailed(true));
    void host
      .checkServer("http://127.0.0.1:3000")
      .then((c) => setAnswering(c.ok ? c.server : null))
      .catch(() => setAnswering(null));
  }, [host]);
  useEffect(read, [read]);
  // Left mid-setup (a link arrived): the setup goes on in the app, and Esc works again on what shows.
  const busy = setup !== null;
  useEffect(() => {
    onBusy(busy);
    return () => onBusy(false);
  }, [busy, onBusy]);
  useEffect(() => {
    mounted.current = true;
    const off = host.onLocalServer((s) => {
      if (pacer.current || typeof s.bundled !== "boolean") return;
      setStatus(s);
      setStatusFailed(false);
    });
    return () => {
      mounted.current = false;
      off();
    };
  }, [host]);

  useEffect(
    () =>
      host.onSetupStep((c) => {
        if (c.state === "warn") warned.current = true;
        pacer.current?.push(c);
      }),
    [host],
  );
  useEffect(() => () => pacer.current?.stop(), []);

  if (statusFailed || !status || (answering === undefined && !status.run && status.installed === "none")) {
    return (
      <>
        <BackLink label={t("desktop.common.back")} onClick={onBack} />
        <h1>{t("desktop.here.title")}</h1>
        {statusFailed ? (
          <>
            <p className="dk-help" role="alert">{t("desktop.common.error")}</p>
            <Button variant="primary" icon="refresh" onClick={read}>{t("desktop.common.retry")}</Button>
          </>
        ) : (
          <p className="dk-fr__looking" aria-live="polite">
            <PixelSpinner size={14} color="sky" />
          </p>
        )}
      </>
    );
  }
  const view = hereView(status, answering ?? null);
  const act = async (action: () => Promise<void>) => {
    setChecking(true);
    setProblem(null);
    try {
      await action();
    } catch {
      if (mounted.current) toast(t("desktop.common.error"), "alert");
    } finally {
      if (mounted.current) setChecking(false);
    }
  };

  if (view.kind === "running") {
    return (
      <>
        <BackLink label={t("desktop.common.back")} onClick={onBack} />
        <h1>{t("desktop.here.running")}</h1>
        <p className="dk-lead">{t("desktop.here.runningText")}</p>
        <div className="dk-fr__end" data-near>
          <Button variant="primary" autoFocus loading={checking} onClick={() => void act(() => onUse(view.server))}>
            {t("desktop.here.openIt")}
          </Button>
        </div>
      </>
    );
  }

  if (view.kind === "waiting") {
    const waiting = view.reason === "starting" || view.reason === "migrating";
    return (
      <>
        <BackLink label={t("desktop.common.back")} onClick={onBack} />
        <h1>{t("desktop.here.title")}</h1>
        <p className="dk-lead ac-iconline" role="status">
          {waiting && <PixelSpinner size={14} color="sky" />}
          {t(`desktop.cover.${view.reason}`)}
        </p>
        {!waiting && (
          <Button variant="primary" loading={checking} onClick={() => void act(() => host.startLocalServer())}>
            {t("desktop.cover.start")}
          </Button>
        )}
      </>
    );
  }

  if (view.kind === "stopped") {
    return (
      <>
        <BackLink label={t("desktop.common.back")} onClick={onBack} />
        <h1>{t("desktop.here.notRunning")}</h1>
        <p className="dk-lead">{t("desktop.here.notRunningText", { path: shortPath(status.dir) })}</p>
        <CommandCopy command={terminalStartCommand(status.dir)} />
        <div className="dk-fr__end" data-near>
          <Button variant="primary" icon="refresh" autoFocus onClick={read}>
            {t("desktop.common.retry")}
          </Button>
        </div>
      </>
    );
  }

  if (view.kind === "already") {
    const use = async () => {
      if (view.claim) return onLink(connectLink(view.server, { claim: view.claim }));
      const outcome = connectOutcome(view.server, await host.checkServer(view.server), ownAddresses(status));
      if (!mounted.current) return;
      if (outcome.kind === "problem") setProblem(outcome);
      else if (outcome.kind === "use") await onUse(outcome.server);
      else await onConfirm(outcome.server);
    };
    return (
      <>
        <BackLink label={t("desktop.common.back")} onClick={onBack} />
        <h1>{t("desktop.here.already")}</h1>
        {/* From the terminal, or the Docker install answering on this computer: how it runs, never its address. */}
        <p className="dk-lead">
          {t(status.installed === "terminal" ? "desktop.here.alreadyText" : "desktop.here.alreadyDocker")}
        </p>
        {problem && <ProblemLine problem={problem.problem} host={problem.host} />}
        <div className="dk-fr__end" data-near>
          <Button variant="primary" autoFocus loading={checking} onClick={() => void act(use)}>
            {t("desktop.here.useIt")}
          </Button>
        </div>
      </>
    );
  }

  // The computer is as it was before Start: the form comes back, with what was typed and chosen (the undone setup
  // reads as reach off, and usage on when it stopped before writing it).
  const backToForm = () => {
    pacer.current?.stop();
    pacer.current = null;
    setSetup(null);
    void host
      .localServer()
      .then(setStatus)
      .catch(() => {});
  };
  const start = async () => {
    const choice = view.ask ? { name: name.trim(), email: email.trim(), reach, usage } : { reach, usage };
    setSetup({ steps: setupSteps(reach), changes: [], activeAt: Date.now(), end: "running" });
    warned.current = false;
    pacer.current?.stop();
    const run = stepPacer((c) =>
      setSetup((s) =>
        s ? { ...s, changes: [...s.changes, c], activeAt: c.state === "active" ? Date.now() : s.activeAt } : s,
      ),
    );
    pacer.current = run;
    try {
      await host.installLocalServer(choice);
      await run.settled();
      if (pacer.current !== run) return;
      setSetup((s) => s && { ...s, end: "done" });
      if (warned.current) return;
      // The finished list stays a moment, so the last steps are seen done.
      await pause(SETUP_DONE_MS);
      if (pacer.current === run) await host.hideWindow("welcome").catch(() => {});
    } catch (e) {
      if (e === "cancelled") return backToForm();
      await run.settled();
      if (pacer.current === run) setSetup((s) => s && { ...s, end: "failed" });
    }
  };
  const cancel = () => {
    // After a failure the app has put everything back already.
    if (setup?.end === "failed") return backToForm();
    setSetup((s) => s && { ...s, end: "stopping" });
    void host.cancelLocalSetup().catch(() => {
      setSetup((s) => s?.end === "stopping" ? { ...s, end: "running" } : s);
      toast(t("desktop.common.error"), "alert");
    });
  };

  if (setup) {
    return (
      <HereSetup
        {...setup}
        onCancel={cancel}
        onRetry={() => void start()}
        onContinue={() => void host.hideWindow("welcome").catch(() => {})}
      />
    );
  }

  const nameOk = name.trim().length > 0;
  const emailOk = emailRequired ? isEmail(email) : !email.trim() || isEmail(email);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!view.ask || (nameOk && emailOk)) void start();
    else {
      if (!emailRequired && !emailOk) setOptionalOpen(true);
      setTried(true);
    }
  };
  const emailField = (
    <Field
      label={t(emailRequired ? "desktop.here.email" : "desktop.here.optionalEmail")}
      error={tried && !emailOk ? t("desktop.here.emailNeeded") : undefined}
    >
      <Input
        type="email"
        inputMode="email"
        value={email}
        maxLength={254}
        autoComplete="email"
        spellCheck={false}
        required={emailRequired}
        onChange={(e) => setEmail(e.target.value)}
      />
    </Field>
  );
  return (
    <>
      <BackLink label={t("desktop.common.back")} onClick={onBack} />
      <h1 className="dk-fr__h1sm">{t("desktop.here.title")}</h1>
      <p className="dk-lead dk-fr__wide">
        {!view.ask
          ? t("desktop.here.again", { path: shortPath(status.dir) })
          : ownerless(status)
            ? t("desktop.here.ownerNone")
            : status.erased
              ? t("desktop.server.erased", { path: shortPath(status.erased) })
              : t("desktop.here.how")}
      </p>
      <form className="dk-fr__here" onSubmit={submit} noValidate>
        {view.ask && (
          <div className="dk-fr__who">
            <Field label={t("desktop.here.name")} error={tried && !nameOk ? t("desktop.here.nameNeeded") : undefined}>
              <Input
                autoFocus
                value={name}
                maxLength={80}
                autoComplete="name"
                required
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            {emailRequired && emailField}
          </div>
        )}
        <details className="dk-fr__options" open={optionalOpen} onToggle={(e) => setOptionalOpen(e.currentTarget.open)}>
          <summary>{t("desktop.here.optionalSettings")}</summary>
          <div className="dk-fr__option-fields">
            {view.ask && !emailRequired && emailField}
            <div className="dk-card">
              <ReachRow tailnet={tailnet} on={reach} onChange={setReach} />
              {canUsage && (
                <PrefRow
                  title={t("desktop.here.usage")}
                  hint={hintFor(t, t("desktop.here.usage"), t("desktop.here.usageText"))}
                  htmlFor="here-usage"
                  end={
                    <Switch id="here-usage" aria-describedby="here-usage-hint" checked={usage} onCheckedChange={setUsage} />
                  }
                />
              )}
            </div>
          </div>
        </details>
        <p className="dk-fr__rest">
          <Avatar
            kind="agent"
            name="VortoOne"
            appearance={{ color: "sky" }}
            size="md"
            framed={false}
            state="sleeping"
          />
          <span>{t(host.platform === "mac" ? "desktop.here.restMac" : "desktop.here.rest")}</span>
        </p>
        <div className="dk-fr__end">
          <Button type="submit" variant="primary" autoFocus={!view.ask}>
            {t("desktop.here.start")}
          </Button>
        </div>
      </form>
    </>
  );
}

/** How a setup on screen stands: under way, stopping after Cancel, failed, or done (with reach's warning). */
type SetupEnd = "running" | "stopping" | "failed" | "done";

interface Setup {
  steps: SetupStep[];
  changes: StepChange[];
  /** When the step under way began. */
  activeAt: number;
  end: SetupEnd;
}

const SETUP_ICONS: Record<SetupStep, IconName> = {
  database: "database",
  start: "power",
  account: "person",
  computer: "agent",
  reach: "phone",
};

/**
 * Setting it up, in the window's middle: this computer, the title, then the steps, the bar and the buttons in one
 * column. The step under way shows its time from 10 s and, from 30 s, that it takes longer than expected. A failed
 * step says what happened, with Copy details. Cancel works at every step, and Esc presses it.
 */
function HereSetup({
  steps,
  changes,
  activeAt,
  end,
  onCancel,
  onRetry,
  onContinue,
}: Setup & { onCancel: () => void; onRetry: () => void; onContinue: () => void }) {
  const { t } = useTranslation();
  const host = useHost();
  const title = useRef<HTMLHeadingElement>(null);
  const column = useRef<HTMLDivElement>(null);
  const now = useNow(end === "running" ? 1000 : false);
  const states = stepStates(steps, changes);
  // Never every step done and no button: an error with no failed step ends on the step under way.
  const failed = end === "failed" ? failedStep(steps, states) : null;
  if (failed) states[failed] = "failed";
  const done = steps.filter((s) => states[s] === "done" || states[s] === "warn").length;
  const progress = t("desktop.here.progress", { done, total: steps.length });
  // Reach's own progress while its step runs: Tailscale's page for HTTPS shows as soon as Tailscale names it.
  const [stage, setStage] = useState<ReachStage | null>(null);
  useEffect(() => host.onLocalReach(setStage), [host]);
  const reachProblem = changes.find((c) => c.step === "reach" && c.state === "warn")?.reason;
  const clock = stepClock(now - activeAt);
  // Opens in the window's middle, then stays where it opened: a slow step's line or a failure's words grow the
  // column downward instead of moving the title and Cancel. The room above is pinned once (the window keeps its size)
  // and gives way only by what the column would run past the window, so its last button stays in view.
  useLayoutEffect(() => {
    const el = column.current;
    const first = el?.firstElementChild;
    const run = el?.lastElementChild;
    const scroller = el?.parentElement;
    if (!el || !first || !run || !scroller) return;
    const pinned = Number.parseFloat(getComputedStyle(first).marginTop);
    const fit = () => {
      el.style.setProperty("--dk-setup-lead", `${pinned}px`);
      const over = scroller.scrollHeight - scroller.clientHeight;
      if (over > 0) el.style.setProperty("--dk-setup-lead", `${Math.max(0, pinned - over)}px`);
    };
    fit();
    if (typeof ResizeObserver === "undefined") return;
    const resized = new ResizeObserver(fit);
    resized.observe(run);
    return () => resized.disconnect();
  }, []);
  // Screen readers start where they are, at every run.
  useEffect(() => {
    if (end === "running") title.current?.focus();
  }, [end]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (end === "done") onContinue();
      else if (end !== "stopping") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [end, onCancel, onContinue]);
  return (
    <div className="dk-fr__setup" ref={column}>
      <div className="dk-fr__setupart">
        {failed ? (
          <ComputerPortrait kind={host.platform} state="paused" size={96} />
        ) : (
          <PlaceScene place="here" computer={host.platform} shape="band" />
        )}
      </div>
      <h1 ref={title} className="dk-fr__h1sm" tabIndex={-1}>
        {t(end === "done" ? "desktop.here.ready" : "desktop.here.setting")}
      </h1>
      <div className="dk-fr__run">
        <ol className="dk-fr__steps" aria-live="polite">
          {steps.map((step) => {
            const state = states[step];
            return (
              <li key={step} className="ac-iconline" data-state={state} aria-current={state === "active" ? "step" : undefined}>
                <span className="dk-fr__stepmark" aria-hidden="true">
                  {state === "done" ? (
                    <Icon name="check" size={16} />
                  ) : state === "failed" ? (
                    <Icon name="close" size={16} />
                  ) : state === "warn" ? (
                    <Icon name="alert" size={16} />
                  ) : (
                    <Icon name={SETUP_ICONS[step]} size={16} />
                  )}
                </span>
                <span className="dk-fr__steptext">
                  <span className="dk-fr__stepname">
                    <b>{t(`desktop.here.step.${step}`)}</b>
                    {step === "database" && <small>{t("desktop.here.step.databaseNote")}</small>}
                    {/* The marks are drawn: screen readers hear the state as words. The time is silent. */}
                    {state !== "todo" && (
                      <span className="ac-visually-hidden">{t(`desktop.here.stepState.${state}`)}</span>
                    )}
                    {state === "active" && clock.time && (
                      <span className="dk-fr__steptime" aria-hidden="true">
                        {elapsedClock(now - activeAt)}
                      </span>
                    )}
                  </span>
                  {/* Waiting on the person to allow HTTPS isn't slow. */}
                  {state === "active" && clock.slow && !(step === "reach" && stage?.stage === "approve") && (
                    <span className="dk-fr__stepline">
                      {t("desktop.here.slow")} · <CopyDetails as="link" />
                    </span>
                  )}
                  {state === "failed" && (
                    <span className="dk-honest">
                      {t(FAIL_TEXT[step])} <CopyDetails as="link" />
                    </span>
                  )}
                  {step === "reach" && state === "active" && stage && stage.stage !== "signingIn" && (
                    <ReachProgress stage={stage} />
                  )}
                  {step === "reach" && reachProblem && <ReachProblem problem={reachProblem} text="fail" />}
                </span>
              </li>
            );
          })}
        </ol>
        <div className="dk-fr__progress">
          <div
            className="dk-fr__segments"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={steps.length}
            aria-valuenow={done}
            aria-valuetext={progress}
            aria-label={t("desktop.here.setting")}
          >
            {steps.map((step) => <span key={step} data-state={states[step]} />)}
          </div>
          <span className="dk-fr__progresscount" aria-hidden="true">{progress}</span>
        </div>
        <div className="dk-fr__runacts">
          {end === "done" ? (
            <Button variant="primary" autoFocus onClick={onContinue}>
              {t("desktop.common.continue")}
            </Button>
          ) : (
            <>
              <Button loading={end === "stopping"} onClick={onCancel}>
                {t("desktop.common.cancel")}
              </Button>
              {end === "failed" && (
                <Button variant="primary" icon="refresh" autoFocus onClick={onRetry}>
                  {t("desktop.common.retry")}
                </Button>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/**
 * L: a server in large type, asked about before anything changes. The VortoOne this computer runs reads as such
 * (at its local or its Tailscale address alike), never as an address; one on a Tailscale network says what that means.
 */
function LinkSheet({
  view,
  own,
  onRetry,
  onAccept,
  onCancel,
}: {
  view: LinkView;
  own: readonly string[];
  onRetry: () => void;
  onAccept: (server: string, page?: string) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const server = view.kind === "notALink" ? null : view.server;
  const mine = server !== null && (own.includes(server) || serverKind(server) === "here");
  const kind = server ? serverKind(server) : null;
  const name = server ? (mine ? t("desktop.link.thisServer") : serverName(server)) : "";
  let body: ReactNode;
  let acts: ReactNode;
  if (view.kind === "notALink") {
    body = <p className="dk-fr__question">{t("desktop.link.notALink")}</p>;
    acts = (
      <Button variant="primary" autoFocus onClick={onCancel}>
        {t("desktop.common.close")}
      </Button>
    );
  } else if (view.kind === "checking" || view.kind === "front") {
    body = (
      <p className="dk-fr__question dk-fr__checking" aria-live="polite">
        <PixelSpinner size={14} color="sky" />
        <span className="dk-shimmer">{t("desktop.link.checking")}</span>
      </p>
    );
    acts = (
      <>
        <Button variant="ghost" onClick={onCancel}>
          {t("desktop.common.cancel")}
        </Button>
        <Button variant="primary" disabled>
          {t("desktop.link.connect")}
        </Button>
      </>
    );
  } else if (view.kind === "problem") {
    body = <ProblemLine problem={view.problem} host={name} />;
    acts = (
      <>
        <Button variant="ghost" onClick={onCancel}>
          {t("desktop.common.cancel")}
        </Button>
        <Button variant="primary" icon="refresh" autoFocus onClick={onRetry}>
          {t("desktop.common.retry")}
        </Button>
      </>
    );
  } else {
    body = (
      <>
        <p className="dk-fr__question">{t(`desktop.link.${view.question}`)}</p>
        {view.question === "questionClaim" && <p className="dk-help">{t("desktop.link.claimLead")}</p>}
        {view.leave && (
          <p className="dk-help">
            {t("desktop.link.leave", {
              current: own.some((o) => serverName(o) === view.leave) ? t("desktop.link.thisServer") : view.leave,
            })}
          </p>
        )}
      </>
    );
    acts = (
      <>
        <Button variant="ghost" onClick={onCancel}>
          {t("desktop.common.cancel")}
        </Button>
        <Button variant="primary" autoFocus onClick={() => onAccept(view.server, view.page)}>
          {view.button === "connect" ? t("desktop.link.open") : t(`desktop.link.${view.button}`)}
        </Button>
      </>
    );
  }
  return (
    <div className="dk-fr__sheet">
      {view.kind === "ask" && view.question === "questionClaim" && (
        <ComputerPortrait kind="linux" state="online" size={96} className="dk-fr__sheetart" />
      )}
      {server && (
        <div className="dk-fr__server">
          <span className="dk-fr__host">{name}</span>
          {kind === "tailnet" && !mine && <Chip icon="globe">{t("desktop.link.chipTailnet")}</Chip>}
        </div>
      )}
      {kind === "tailnet" && !mine && <p className="dk-help">{t("desktop.link.tailnetHelp")}</p>}
      {body}
      <div className="dk-fr__acts">{acts}</div>
    </div>
  );
}
