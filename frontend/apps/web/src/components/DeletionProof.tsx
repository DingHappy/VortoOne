import { ApiError, useApi, useAuthConfig, useMe } from "@vortoone/client";
import { formatTimeLeft } from "@vortoone/client/lib/actions";
import { deletionProof, proofToSend } from "@vortoone/client/lib/deletion";
import { errorCode, errorText } from "@vortoone/client/lib/errors";
import { typedCode } from "@vortoone/client/lib/join-requests";
import { Alert, Button, Field, Icon, type IconName, Input } from "@vortoone/ui";
import { useMutation } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { AddPasswordDialog } from "@/components/AddPassword";
import { useLocalServerHere } from "@/components/ThisMac";
import { useNow } from "@/hooks/useNow";
import { thisMac } from "@/lib/desktop";
import {
  forgetSignInOnThisMac,
  saveReturnOnThisMac,
  signedInOnThisMacLately,
  takeReturnOnThisMac,
} from "@/lib/this-mac-proof";
import "./deletion.css";

/** A line of what deleting does, its icon on the text's first line. */
export function DeletionLine({ icon, children }: { icon: IconName; children: ReactNode }) {
  return (
    <li className="ac-iconline">
      <Icon name={icon} size={16} />
      <span>{children}</span>
    </li>
  );
}

/** Codes of a refusal the proof's own field says (the rest show as an alert). */
const PROOF_REFUSALS = new Set([
  "reauth.code",
  "reauth.code_wrong",
  "reauth.code_expired",
  "reauth.code_tries",
  "reauth.password",
  "reauth.sign_in",
]);

/**
 * The proof deleting the account takes, while its dialog is `open` (ADR 0088 §2): the code emailed to the person, or
 * where the server sends no email their password, which an
 * account without one adds first. The desktop app's owner on its own server, in the app: a sign-in in the last 10
 * minutes through it, or `signIn` for another, which comes back to this page. `refused`: the deletion's error. `input`
 * is what the deletion sends, once `ready`.
 */
export function useDeletionProof(open: boolean, refused: unknown) {
  const api = useApi();
  const config = useAuthConfig().data;
  const me = useMe().data;
  const router = useRouter();
  // Only the app that runs this server signs its owner in (`not_here` elsewhere): anywhere else, today's proof.
  const localHere = useLocalServerHere();
  const kind = deletionProof(config, me?.user.hasPassword, me?.user.confirmsOnThisMac === true && localHere);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState<{ email: string; resendAt: number } | null>(null);
  const [adding, setAdding] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [signInFailed, setSignInFailed] = useState(false);
  const codeOut = (email: string, resendIn: number) => setSent({ email, resendAt: Date.now() + resendIn * 1000 });
  const send = useMutation({
    mutationFn: () => api.account.deletionCode(),
    meta: { silent: true },
    onSuccess: (r) => {
      codeOut(r.email, r.resendIn);
      setCode("");
    },
    // A code went out a moment ago (a reload, another tab): that one is still good.
    onError: (e) => {
      const retryIn = e instanceof ApiError && e.code === "reauth.code_wait" ? Number(e.params?.retryIn) : 0;
      if (retryIn > 0) codeOut(me?.user.email ?? "", retryIn);
    },
  });
  const { reset } = send;
  useEffect(() => {
    // A dialog closed never comes back by itself after a sign-in it had asked for.
    if (!open) return void takeReturnOnThisMac();
    setPassword("");
    setCode("");
    setSent(null);
    setSignInFailed(false);
    reset();
  }, [open, reset]);
  const why = errorCode(refused);
  const tooOld = why === "reauth.sign_in";
  // The sign-in turns old while the dialog stays open: the line and the button follow it.
  useNow(open && kind === "thisMac" ? 30_000 : false);
  useEffect(() => {
    if (tooOld) forgetSignInOnThisMac();
  }, [tooOld]);
  const signIn = async () => {
    setSigningIn(true);
    setSignInFailed(false);
    const { pathname, searchStr } = router.state.location;
    saveReturnOnThisMac(`${pathname}${searchStr}`);
    try {
      // The app moves this window to the sign-in it made, which comes back here: it stays pressed until then.
      await thisMac.signIn();
    } catch {
      takeReturnOnThisMac();
      setSignInFailed(true);
      setSigningIn(false);
    }
  };
  // Each refusal of a code empties the field for the next try.
  useEffect(() => {
    if (errorCode(refused)?.startsWith("reauth.code")) setCode("");
  }, [refused]);
  return {
    kind,
    email: me?.user.email ?? "",
    ...proofToSend(kind, { sent: sent !== null, code, password, fresh: !tooOld && signedInOnThisMacLately() }),
    sent,
    send,
    code: { value: code, onChange: (value: string) => setCode(typedCode(value)) },
    password: { value: password, onChange: setPassword },
    adding: { open: adding, set: setAdding },
    thisMac: { signIn, pending: signingIn, failed: signInFailed },
    // A code still good from a moment ago only waits: the countdown says it.
    refused:
      why && PROOF_REFUSALS.has(why) ? refused : errorCode(send.error) === "reauth.code_wait" ? null : send.error,
    alert: why !== undefined && !PROOF_REFUSALS.has(why),
  };
}

type DeletionProofState = ReturnType<typeof useDeletionProof>;

/**
 * The proof's field: before a code goes out, where it will go; then the code, with another to ask for after its wait;
 * the password; or why a password is needed first, with its dialog; on this Mac, nothing while its sign-in is fresh,
 * else why it signs in again.
 */
export function DeletionProofField({ proof }: { proof: DeletionProofState }) {
  const { t } = useTranslation();
  const left = proof.sent ? Math.max(0, proof.sent.resendAt - Date.now()) : 0;
  // A repaint every second while the countdown runs; the time itself is read just above.
  useNow(left > 0 ? 1000 : false);
  const said = proof.refused ? errorText(t, proof.refused) : undefined;
  if (proof.kind === "addPassword")
    return (
      <>
        <p className="ac-iconline deletion-note">
          <Icon name="lock" size={16} />
          <span>{t("proof.addPassword")}</span>
        </p>
        <AddPasswordDialog open={proof.adding.open} onClose={() => proof.adding.set(false)} />
      </>
    );
  if (proof.kind === "thisMac")
    return proof.ready ? null : (
      <>
        <p className="ac-iconline deletion-note">
          <Icon name="lock" size={16} />
          <span>{t("errors.reauth.signIn")}</span>
        </p>
        {proof.thisMac.failed && <Alert>{t("common.unknownError")}</Alert>}
      </>
    );
  if (proof.kind === "password")
    return (
      <Field label={t("proof.password")} error={said}>
        <Input
          type="password"
          autoComplete="current-password"
          value={proof.password.value}
          onChange={(e) => proof.password.onChange(e.target.value)}
        />
      </Field>
    );
  if (!proof.sent)
    return (
      <>
        <p className="ac-iconline deletion-note">
          <Icon name="mail" size={16} />
          <span>{t("proof.willSend", { email: proof.email })}</span>
        </p>
        {said && <Alert>{said}</Alert>}
      </>
    );
  return (
    <Field
      label={t("proof.code")}
      example={t("proof.sent", { email: proof.sent.email })}
      error={said}
      labelAside={
        <button
          type="button"
          className="ac-link ac-link--muted small"
          disabled={left > 0 || proof.send.isPending}
          onClick={() => proof.send.mutate()}
        >
          {left > 0 ? t("proof.resendIn", { time: formatTimeLeft(left) }) : t("proof.resend")}
        </button>
      }
    >
      <Input
        className="ac-input--code"
        inputMode="numeric"
        autoComplete="one-time-code"
        value={proof.code.value}
        onChange={(e) => proof.code.onChange(e.target.value)}
      />
    </Field>
  );
}

/**
 * The dialog's button: "Send code" until one went out, "Add a password" where one is needed first, "Sign in again" on
 * this Mac once its sign-in is old, then the deletion itself (`children`), once `enabled` (the dialog's own check) and
 * the proof is ready.
 */
export function ProofButton({
  proof,
  enabled,
  busy,
  children,
}: {
  proof: DeletionProofState;
  enabled: boolean;
  busy: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  if (proof.kind === "addPassword")
    return (
      <Button type="button" variant="primary" onClick={() => proof.adding.set(true)}>
        {t("shell.addPassword")}
      </Button>
    );
  if (proof.kind === "thisMac" && !proof.ready)
    return (
      <Button
        type="button"
        variant="primary"
        disabled={proof.thisMac.pending}
        loading={proof.thisMac.pending}
        onClick={() => void proof.thisMac.signIn()}
      >
        {t("proof.signInButton")}
      </Button>
    );
  if (proof.kind === "code" && !proof.sent)
    return (
      <Button
        type="button"
        variant="primary"
        disabled={!enabled}
        loading={proof.send.isPending}
        onClick={() => proof.send.mutate()}
      >
        {t("proof.send")}
      </Button>
    );
  return (
    <Button type="submit" variant="danger" disabled={!enabled || !proof.ready || busy} loading={busy}>
      {children}
    </Button>
  );
}
