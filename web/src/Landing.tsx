import { useRef } from "react";
import { ArrowUpRight, LockKeyhole, X } from "lucide-react";

export function Brand() {
  return (
    <span className="brand">
      <svg width="38" height="38" viewBox="0 0 40 40" aria-hidden="true">
        <rect width="40" height="40" rx="12" fill="#244ad4" />
        <path
          d="M8 18v5m6-11v14m6-18v24m6-16v10m6-14v7"
          fill="none"
          stroke="white"
          strokeWidth="3.3"
          strokeLinecap="round"
        />
      </svg>
      Pramaan <span>AI</span>
    </span>
  );
}

function Google() {
  return (
    <svg width="21" height="21" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.76h3.57c2.09-1.92 3.27-4.75 3.27-8.09Z"
      />
      <path
        fill="#34A853"
        d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.76c-.99.66-2.25 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84A11 11 0 0 0 12 23Z"
      />
      <path
        fill="#FBBC05"
        d="M5.84 14.11a6.62 6.62 0 0 1 0-4.22V7.05H2.18a11 11 0 0 0 0 9.9Z"
      />
      <path
        fill="#EA4335"
        d="M12 5.36c1.62 0 3.06.56 4.2 1.64l3.15-3.15A10.54 10.54 0 0 0 12 1a11 11 0 0 0-9.82 6.05l3.66 2.84C6.71 7.29 9.14 5.36 12 5.36Z"
      />
    </svg>
  );
}

function VoicePrint() {
  const wave = [
    9, 19, 36, 23, 14, 32, 64, 91, 54, 32, 70, 126, 166, 115, 66, 39, 65, 104,
    84, 55, 34, 20, 38, 69, 53, 29, 14, 8,
  ];
  return (
    <aside className="print" aria-hidden="true">
      <svg viewBox="0 0 620 720" preserveAspectRatio="xMidYMid slice">
        <defs>
          <linearGradient id="ink" x2=".85" y2="1">
            <stop stopColor="#3461f0" />
            <stop offset="1" stopColor="#102eae" />
          </linearGradient>
          <pattern
            id="lines"
            width="4"
            height="4"
            patternUnits="userSpaceOnUse"
          >
            <path stroke="#fff" strokeOpacity=".24" d="M0 0V4" />
          </pattern>
          <pattern
            id="dots"
            width="19"
            height="19"
            patternUnits="userSpaceOnUse"
          >
            <circle cx="1" cy="1" r="1" fill="#7496e5" opacity=".36" />
          </pattern>
          <path
            id="face"
            d="M-5 740V229C26 157 89 126 162 133C255 142 287 206 288 266C288 284 283 300 298 319L327 355Q339 373 314 378L298 381Q293 387 303 400Q310 411 287 419Q306 424 301 435L291 448Q288 453 292 470Q300 509 249 510L192 507C169 606 247 603 325 665L387 740Z"
          />
        </defs>
        <path fill="url(#dots)" d="M0 0h620v720H0z" />
        <g fill="none" stroke="#6285df" strokeWidth=".9" opacity=".68">
          {[173, 207, 241, 275, 309, 343].map((r) => (
            <circle key={r} cx="294" cy="419" r={r} />
          ))}
        </g>
        <circle cx="433" cy="232" r="99" fill="#ffbd40" />
        <use href="#face" fill="url(#ink)" />
        <use href="#face" fill="url(#lines)" />
        <g fill="none" stroke="#c5daff" strokeWidth="1.3" opacity=".7">
          {Array.from({ length: 22 }, (_, i) => (
            <path
              key={i}
              d={
                "M-5 " +
                (400 + i * 13) +
                " Q" +
                (108 - i * 2) +
                " " +
                (230 + i * 11) +
                " 285 419"
              }
            />
          ))}
        </g>
        <g stroke="#1436b4" strokeWidth="5" strokeLinecap="round">
          {wave.map((n, i) => (
            <path
              key={i}
              d={"M" + (316 + 10 * i) + " " + (419 - n / 2) + "v" + n}
            />
          ))}
        </g>
        <g fill="#16349a">
          <circle cx="559" cy="210" r="6" />
          <circle cx="368" cy="614" r="5" />
        </g>
        <path
          d="M312 562q24 0 24-28q0 28 24 28q-24 0-24 28q0-28-24-28"
          fill="white"
        />
      </svg>
    </aside>
  );
}

export function Landing({
  go,
  error,
  busy,
}: {
  go: () => void;
  error: string;
  busy: boolean;
}) {
  const help = useRef<HTMLDialogElement>(null);
  return (
    <main className="landing">
      <header>
        <Brand />
        <button className="link" onClick={() => help.current?.showModal()}>
          How it works <ArrowUpRight size={17} />
        </button>
      </header>
      <div className="intro">
        <div className="eyebrow">
          <i /> VIVA &amp; INTERVIEW PRACTICE
        </div>
        <h1>
          Prove what
          <br />
          you <em>know.</em>
        </h1>
        <p>
          Practice explaining your notes out loud. Get feedback on your
          reasoning, then try again in a mock interview.
        </p>
        <button className="google" onClick={go} disabled={busy}>
          <Google />
          {busy ? "Connecting…" : "Continue with Google"}
        </button>
        {error && <p role="alert">{error}</p>}
        <small>
          <LockKeyhole size={14} /> Your practice history stays private to your
          account.
        </small>
      </div>
      <VoicePrint />
      <dialog ref={help} aria-labelledby="help-title">
        <button
          className="close"
          aria-label="Close"
          onClick={() => help.current?.close()}
        >
          <X />
        </button>
        <h2 id="help-title">How it works</h2>
        <p>
          Sign in with Google to verify study notes (pasted text, PDF or image),
          defend a claim in MindCourt, review evidence-backed verdicts, and
          apply the same skill in InterviewMitra with optional Telugu–English
          voice practice.
        </p>
        <p>
          Only accepted, supported verdicts update your learning profile. You
          can switch between Simulated mode (scripted, no API credits) and Live
          mode (Sarvam AI) at any time.
        </p>
      </dialog>
    </main>
  );
}
