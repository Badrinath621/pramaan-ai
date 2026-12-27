import { useEffect, useRef, useState, type FormEvent } from "react";
import { BookOpen, ChevronRight, LogOut, Plus, Trash2, X } from "lucide-react";
import {
  ApiError,
  type Api,
  type Draft,
  type Mode,
  type PracticeTask,
  type Probe,
  type ProfileSummary,
  type Schema,
} from "./api/client";
import { Brand } from "./Landing";
import { Practice } from "./Practice";
import { ProfilePanel } from "./Profile";

const STEP_LABELS: Record<string, string> = {
  draft: "Draft",
  verified: "Passage verified",
  question_failed: "Question needs retry",
  answering: "In defense / interview",
  assessment_failed: "Assessment needs retry",
  review: "Provisional review",
  accepted: "Accepted",
  unresolved: "Unresolved · Unrated",
};

function initialLocationState(): { mode: Mode; sessionId: string | null } {
  const params = new URLSearchParams(location.search);
  const modeParam = params.get("mode");
  const mode: Mode = modeParam === "live" ? "live" : "simulated";
  const sessionParam = params.get("session");
  return { mode, sessionId: sessionParam || null };
}

function syncUrl(mode: Mode, sessionId?: string | null) {
  const params = new URLSearchParams();
  params.set("mode", mode);
  if (sessionId) params.set("session", sessionId);
  history.replaceState(null, "", "/?" + params.toString());
}

function Checks({
  api,
  wait,
  busy,
}: {
  api: Api;
  wait: (v: boolean) => void;
  busy: boolean;
}) {
  const [result, set] = useState<Probe>();
  const [message, report] = useState("");
  async function run(service: Probe["service"]) {
    wait(true);
    set(undefined);
    report("Running " + service + "…");
    try {
      set(await api.probe(service));
      report("");
    } catch (e) {
      report((e as Error).message + " Check the ledger before retrying.");
    } finally {
      wait(false);
    }
  }
  return (
    <details>
      <summary>Operator · Live service checks</summary>
      <p>
        Each click reserves credits for one synthetic sample. For speech, run
        Bulbul before Saaras.
      </p>
      <div className="controls">
        {(["105b", "bulbul", "saaras", "document", "prism"] as const).map(
          (name) => (
            <button
              className="outline"
              key={name}
              disabled={busy}
              onClick={() => run(name)}
            >
              {name}
            </button>
          ),
        )}
      </div>
      <div role="status">
        {message}
        {result && (
          <>
            <p>
              {result.service} · {result.status} · {result.elapsed_ms} ms
            </p>
            {result.service === "saaras" && result.status === "ok" ? (
              <textarea
                aria-label="Sample transcript"
                defaultValue={result.detail}
              />
            ) : (
              result.detail
            )}
            {result.audio && (
              <audio controls src={"data:audio/wav;base64," + result.audio} />
            )}
          </>
        )}
      </div>
    </details>
  );
}

export function History({
  api,
  email,
  exit,
}: {
  api: Api;
  email: string;
  exit: () => void;
}) {
  const initial = useRef(initialLocationState());
  const [mode, switchMode] = useState<Mode>(initial.current.mode);
  const [pendingSessionId, setPendingSessionId] = useState<string | null>(
    initial.current.sessionId,
  );
  const [pendingTask, setPendingTask] = useState<PracticeTask | null>(null);
  const [items, list] = useState<Draft[]>([]);
  const [active, open] = useState<Draft>();
  const [profile, setProfile] = useState<ProfileSummary>();
  const [access, allow] = useState<Schema["Access"]>();
  const [checking, setChecking] = useState(true);
  const [error, report] = useState("");
  const [busy, wait] = useState(false);
  const [version, reload] = useState(0);
  const [removing, remove] = useState<Draft>();
  const [title, edit] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const key = useRef(crypto.randomUUID());
  const refresh = () => reload((n) => n + 1);
  const generation = useRef(0);

  useEffect(() => {
    const onFocus = () => {
      if (!dialog.current?.open && !busy && !active) refresh();
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("online", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("online", onFocus);
    };
  }, [busy, active]);

  useEffect(() => {
    const id = ++generation.current;
    setChecking(true);
    Promise.all([api.list(mode), api.access(), api.profile(mode)])
      .then(([rows, permission, summary]) => {
        if (id !== generation.current) return;
        list(rows);
        setProfile(summary);
        allow(permission);
        if (pendingSessionId) {
          const found = rows.find((r) => r.id === pendingSessionId);
          if (found) {
            open(found);
            syncUrl(mode, found.id);
          } else {
            open(undefined);
            setPendingSessionId(null);
            syncUrl(mode, null);
            report("This session is no longer available.");
          }
        } else {
          open((old) => rows.find((r) => r.id === old?.id));
        }
        setChecking(false);
      })
      .catch((e) => {
        if (id === generation.current) {
          allow(undefined);
          setChecking(false);
          report(e.message);
        }
      });
    return () => {
      generation.current++;
    };
  }, [api, mode, version, pendingSessionId]);

  function openDraft(draft: Draft, task: PracticeTask | null = null) {
    setPendingTask(task);
    setPendingSessionId(draft.id);
    open(draft);
    syncUrl(draft.mode, draft.id);
  }

  function closeDraft() {
    setPendingTask(null);
    setPendingSessionId(null);
    open(undefined);
    syncUrl(mode, null);
    refresh();
  }

  async function act(task: () => Promise<void>) {
    if (busy) return;
    report("");
    wait(true);
    try {
      await task();
    } catch (e) {
      report((e as Error).message);
      if (e instanceof ApiError && [404, 409, 503].includes(e.status)) {
        dialog.current?.close();
        closeDraft();
      }
    } finally {
      wait(false);
    }
  }
  function show(draft?: Draft) {
    report("");
    remove(draft);
    if (!draft) {
      edit("");
      key.current = crypto.randomUUID();
    }
    dialog.current?.showModal();
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    void act(async () => {
      if (removing) {
        await api.remove(removing);
        closeDraft();
      } else {
        const created = await api.create(
          { title: title.trim(), mode },
          key.current,
        );
        openDraft(created);
      }
      dialog.current?.close();
    });
  }
  const time = (d: Draft) =>
    new Date(d.updated_at).toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  const warning = error && (
    <p role="alert">
      {error}{" "}
      <button
        className="link"
        onClick={() => {
          report("");
          refresh();
        }}
      >
        Refresh history
      </button>
    </p>
  );
  return (
    <main className="history">
      <header>
        <Brand />
        <button className="link" onClick={exit}>
          <LogOut size={17} /> Sign out
        </button>
      </header>
      <section>
        <div className="eyebrow">{email}</div>
        {!dialog.current?.open && warning}
        {!access || checking ? (
          !error && <p role="status">Checking your history…</p>
        ) : active ? (
          <Practice
            api={api}
            draft={active}
            launchTask={pendingTask}
            onTaskConsumed={() => setPendingTask(null)}
            livePractice={Boolean(access.live_practice)}
            prismReady={Boolean(access.prism_ready)}
            voiceTtsReady={Boolean(access.voice_tts_ready)}
            voiceSttReady={Boolean(access.voice_stt_ready)}
            documentReady={Boolean(access.document_ready)}
            onBack={closeDraft}
            onDelete={(latest) => show(latest)}
            onSessionGone={(msg) => {
              report(msg);
              closeDraft();
            }}
          />
        ) : (
          <>
            <div className="row">
              <h1>My History</h1>
              <button
                className="primary"
                disabled={busy}
                onClick={() => show()}
              >
                <Plus size={19} />
                New draft
              </button>
            </div>
            <div className="controls">
              {(["simulated", "live"] as const).map((m) => (
                <button
                  key={m}
                  className="tab"
                  disabled={busy}
                  aria-pressed={m === mode}
                  onClick={() => {
                    report("");
                    setPendingSessionId(null);
                    switchMode(m);
                    syncUrl(m, null);
                  }}
                >
                  {m === "live" ? "Live" : "Simulated"}
                </button>
              ))}
            </div>
            {mode === "live" && !access.live && (
              <p role="status">
                Sarvam access is missing. You can save live drafts, but AI calls
                are unavailable.
              </p>
            )}
            {!items.length && (
              <div className="empty">
                <BookOpen size={36} />
                <h2>No {mode} drafts yet</h2>
                <p>Create a draft to save your first practice topic.</p>
              </div>
            )}
            {items.map((d) => (
              <div className="row entry" key={d.id}>
                <button
                  className="item"
                  disabled={busy}
                  onClick={() => act(async () => openDraft(await api.open(d)))}
                >
                  <span>
                    {d.title}
                    <small>
                      {STEP_LABELS[d.step || "draft"] || "Draft"} · {time(d)}
                    </small>
                  </span>
                  <ChevronRight size={18} />
                </button>
                <button
                  className="link danger"
                  disabled={busy}
                  aria-label={"Delete " + d.title}
                  onClick={() => show(d)}
                >
                  <Trash2 size={18} />
                </button>
              </div>
            ))}

            {profile && (
              <ProfilePanel
                mode={mode}
                profile={profile}
                busy={busy}
                onStartTask={(task) => {
                  const found = items.find((i) => i.id === task.session_id);
                  if (found) openDraft(found, task);
                  else report("Session for this exercise was removed.");
                }}
              />
            )}
          </>
        )}
        {access?.operator && mode === "live" && !active && (
          <Checks api={api} busy={busy || checking} wait={wait} />
        )}
      </section>
      <dialog
        ref={dialog}
        aria-labelledby="title"
        onCancel={(e) => {
          if (busy) e.preventDefault();
        }}
        onClose={() => refresh()}
      >
        <form onSubmit={submit}>
          <button
            className="close"
            type="button"
            disabled={busy}
            aria-label="Close"
            onClick={() => dialog.current?.close()}
          >
            <X />
          </button>
          <h2 id="title">
            {removing ? "Delete session?" : "New " + mode + " draft"}
          </h2>
          {removing ? (
            <div className="delete-scope">
              <p>
                “{removing.title}” will be permanently deleted from Pramaan AI
                on all devices.
              </p>
              <ul className="plain-list">
                <li>
                  Removes stored notes, extracted page blocks, passages,
                  attempts, verdicts, and derived practice tasks.
                </li>
                <li>
                  Invalidates pending uploads and cached browser views; late
                  provider responses cannot restore deleted content.
                </li>
                <li>
                  Your Google account and the shared Sarvam credit ledger stay
                  intact. Note: Sarvam Document AI separately reports retaining
                  parsed provider jobs for 8 days.
                </li>
              </ul>
            </div>
          ) : (
            <label>
              Topic title
              <input
                required
                maxLength={120}
                value={title}
                placeholder="e.g. Model evaluation"
                onChange={(e) => {
                  edit(e.target.value);
                  key.current = crypto.randomUUID();
                }}
              />
            </label>
          )}
          {error && <p role="alert">{error}</p>}
          <button
            className={removing ? "primary red" : "primary"}
            disabled={busy || (!removing && !title.trim())}
          >
            {busy ? "Saving…" : removing ? "Delete permanently" : "Save draft"}
          </button>
        </form>
      </dialog>
    </main>
  );
}
