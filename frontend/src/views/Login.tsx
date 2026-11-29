import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { errorMessage, isAuthenticationError } from "../errors";

// Login view (spec §3.2.1, §7.2.1). Trainees enter a callsign (no password);
// the instructor chooses "Log in as instructor" and enters the password.
const NAME_RE = /^[A-Za-z0-9 -]{1,32}$/;

interface TraineeLoginFormProps {
  name: string;
  setName: (name: string) => void;
  valid: boolean;
  busy: boolean;
  error: string;
  onSubmit: () => void;
  onSwitchToInstructor: () => void;
}

function TraineeLoginForm({
  name,
  setName,
  valid,
  busy,
  error,
  onSubmit,
  onSwitchToInstructor,
}: TraineeLoginFormProps) {
  return (
    <>
      <label className="field">
        <span>Name / Callsign</span>
        <input
          className="input mono"
          value={name}
          maxLength={32}
          placeholder="e.g. ALPHA-1"
          autoFocus
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && valid && onSubmit()}
          aria-invalid={name.trim().length > 0 && !valid}
          aria-describedby={name.trim().length > 0 && !valid ? "callsign-error" : undefined}
        />
      </label>
      {name.trim().length > 0 && !valid && (
        <p id="callsign-error" className="login__hint">
          Only letters, numbers, spaces, and hyphens allowed.
        </p>
      )}
      {error && <p role="alert" className="login__hint">{error}</p>}
      <button
        className="btn btn--primary"
        disabled={!valid || busy}
        onClick={onSubmit}
      >
        {busy ? "Joining…" : "Join Net"}
      </button>
      <button
        className="btn btn--ghost login__switch"
        disabled={busy}
        onClick={onSwitchToInstructor}
      >
        Log in as instructor →
      </button>
    </>
  );
}

interface InstructorLoginFormProps {
  password: string;
  setPassword: (password: string) => void;
  error: string;
  busy: boolean;
  onSubmit: () => void;
  onSwitchToTrainee: () => void;
}

function InstructorLoginForm({
  password,
  setPassword,
  error,
  busy,
  onSubmit,
  onSwitchToTrainee,
}: InstructorLoginFormProps) {
  return (
    <>
      <label className="field">
        <span>Instructor Password</span>
        <input
          className="input mono"
          type="password"
          value={password}
          autoFocus
          placeholder="default: instructor"
          onChange={(e) => setPassword(e.target.value)}
          onKeyDown={(e) =>
            e.key === "Enter" && password && onSubmit()
          }
        />
      </label>
      {error && <p role="alert" className="login__hint">{error}</p>}
      <button
        className="btn btn--primary"
        disabled={busy || !password}
        onClick={onSubmit}
      >
        {busy ? "Signing in…" : "Sign In"}
      </button>
      <button
        className="btn btn--ghost login__switch"
        disabled={busy}
        onClick={onSwitchToTrainee}
      >
        ← Back to trainee login
      </button>
    </>
  );
}

interface MicStatusNoticeProps {
  micInsecure: boolean;
  micMissing: boolean;
}

/**
 * Renders status notices for microphone permissions, missing hardware, or
 * insecure origins where `navigator.mediaDevices` is undefined.
 */
function MicStatusNotice({ micInsecure, micMissing }: MicStatusNoticeProps) {
  return (
    <p className="login__hint">
      {micInsecure ? (
        <>
          This connection isn't secure, so the browser won't allow
          microphone access at all (no permission prompt will appear). If
          the address bar shows <code>http://</code>, ask the instructor
          for the <code>https://</code> address instead — the browser will
          warn that it isn't verified (PIVOT uses a private, self-signed
          certificate); choose <strong>Advanced → Proceed</strong> once,
          then reload this page.
        </>
      ) : micMissing ? (
        "No microphone found. Please connect a microphone and try again."
      ) : (
        "Allow microphone access in your browser to transmit."
      )}
    </p>
  );
}

export function Login({
  onTrainee,
  onInstructor,
  notice,
}: {
  onTrainee: (name: string) => Promise<void> | void;
  onInstructor: (password: string) => Promise<void>;
  notice?: string;
}) {
  const [mode, setMode] = useState<"trainee" | "instructor">("trainee");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [online, setOnline] = useState<boolean | null>(null);
  const [micOk, setMicOk] = useState<boolean | null>(null);
  const [micInsecure, setMicInsecure] = useState(false);
  const [micMissing, setMicMissing] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);

  async function checkServer() {
    setOnline(null);
    try {
      await api.status();
      setOnline(true);
    } catch {
      setOnline(false);
    }
  }

  useEffect(() => {
    checkServer();

    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setMicInsecure(true);
      setMicOk(false);
    }
  }, []);

  const valid = NAME_RE.test(name.trim());

  async function checkMic() {
    // The microphone API only exists in a *secure context* (https or
    // localhost) — over plain http:// at a LAN address, `navigator.mediaDevices`
    // is simply undefined and the browser never shows a permission prompt.
    // Detect that case up front so we can point at the real fix instead of
    // letting it fall into the same bucket as "permission denied".
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setMicInsecure(true);
      setMicOk(false);
      return;
    }
    setMicInsecure(false);
    setMicMissing(false);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach((t) => t.stop());
      setMicOk(true);
    } catch (err: any) {
      if (err.name === "NotFoundError") {
        setMicMissing(true);
      }
      setMicOk(false);
    }
  }

  async function submitInstructor() {
    if (!password || submitting.current) return;
    submitting.current = true;
    setError("");
    setBusy(true);
    try {
      await onInstructor(password);
    } catch (err) {
      setError(isAuthenticationError(err) ? "Incorrect password." : errorMessage(err, "Sign in failed. Please try again."));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  async function submitTrainee() {
    if (!valid || submitting.current) return;
    submitting.current = true;
    setError("");
    setBusy(true);
    try {
      await onTrainee(name.trim());
    } catch (err) {
      setError(errorMessage(err, "Could not join the net. Please try again."));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <div className="card login__card">
        <h1 className="login__title">PIVOT</h1>
        <p className="login__subtitle">
          Procedural Interactive Voice Operations Trainer
        </p>
        {notice && <p role="status" className="login__hint">{notice}</p>}

        {mode === "trainee" ? (
          <TraineeLoginForm
            name={name}
            setName={setName}
            valid={valid}
            busy={busy}
            error={error}
            onSubmit={submitTrainee}
            onSwitchToInstructor={() => {
              setMode("instructor");
              setError("");
            }}
          />
        ) : (
          <InstructorLoginForm
            password={password}
            setPassword={setPassword}
            error={error}
            busy={busy}
            onSubmit={submitInstructor}
            onSwitchToTrainee={() => {
              setMode("trainee");
              setError("");
            }}
          />
        )}

        <div className="login__status">
          <StatusDot
            ok={online}
            label={
              online == null
                ? "Connecting…"
                : online
                  ? "Server online"
                  : "Server unreachable"
            }
          />
          {online === false && (
            <button className="btn btn--ghost" onClick={checkServer}>Retry connection</button>
          )}
          {mode === "trainee" && (
            <button className="btn btn--ghost" onClick={checkMic}>
              {micOk == null
                ? "Check microphone"
                : micOk
                  ? "Microphone OK"
                  : "Microphone blocked"}
            </button>
          )}
        </div>
        {mode === "trainee" && micOk === false && (
          <MicStatusNotice micInsecure={micInsecure} micMissing={micMissing} />
        )}
      </div>
    </div>
  );
}

function StatusDot({ ok, label }: { ok: boolean | null; label: string }) {
  const cls = ok == null ? "dot--idle" : ok ? "dot--ok" : "dot--err";
  return (
    <span className="status-dot">
      <span className={`dot ${cls}`} /> {label}
    </span>
  );
}
