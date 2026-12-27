import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ArrowLeft,
  ArrowRight,
  BookOpenCheck,
  CheckCircle2,
  Languages,
  Pencil,
  RefreshCw,
  ShieldAlert,
  Trash2,
  X,
} from "lucide-react";
import {
  ApiError,
  type Api,
  type Attempt,
  type Draft,
  type Passage,
  type PracticeTask,
  type SourceBlock,
  type Turn,
  type Verdict,
  type Workspace,
} from "./api/client";
import { AnswerRecorder, QuestionPlayer } from "./VoiceControls";

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = reader.result;
      if (typeof result !== "string") {
        reject(new Error("Could not read file."));
        return;
      }
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error("Could not read selected file."));
    reader.readAsDataURL(file);
  });
}

function HighlightedText({ full, excerpt }: { full: string; excerpt: string }) {
  if (!excerpt) return <>{full}</>;
  const idx = full.indexOf(excerpt);
  if (idx === -1) return <>{full}</>;
  return (
    <>
      {full.slice(0, idx)}
      <mark>{excerpt}</mark>
      {full.slice(idx + excerpt.length)}
    </>
  );
}

function ratingLabel(
  rating: number | null | undefined,
  status: string,
): { text: string; tone: string } {
  if (status === "unresolved" || rating === null || rating === undefined) {
    return { text: "Unrated · Insufficient evidence", tone: "neutral" };
  }
  if (rating === 2) return { text: "2 / 2 · Supported", tone: "good" };
  if (rating === 1) return { text: "1 / 2 · Partial", tone: "mid" };
  return { text: "0 / 2 · Needs practice", tone: "low" };
}

function roleLabel(role: Turn["role"]): string {
  if (role === "expert_witness") return "EXPERT WITNESS";
  if (role === "judge") return "JUDGE";
  if (role === "interviewer") return "INTERVIEWER";
  return "PROSECUTOR";
}

function kindLabel(attempt: Attempt): string {
  if (attempt.attempt_kind === "english_retry") return "English retry";
  if (attempt.attempt_kind === "independent_check") return "Independent check";
  if (attempt.attempt_kind === "interview") return "InterviewMitra";
  return "MindCourt";
}

function stepIndex(ws: Workspace): number {
  const step = ws.session.step;
  if (step === "draft") return ws.source ? 2 : 1;
  if (step === "verified" || step === "question_failed") return 3;
  if (step === "answering" || step === "assessment_failed") return 3;
  return 4;
}

function prismLabel(status: Verdict["prism_status"]): {
  text: string;
  tone: string;
} | null {
  if (status === "disabled") return null;
  if (status === "ok") return { text: "Prism agreed", tone: "good" };
  if (status === "disagreed")
    return { text: "Prism disagreed · Review carefully", tone: "mid" };
  if (status === "uncertain")
    return { text: "Prism uncertain · Review carefully", tone: "mid" };
  return { text: "Prism unavailable · 105B only", tone: "neutral" };
}

export function Practice({
  api,
  draft,
  launchTask,
  onTaskConsumed,
  livePractice,
  prismReady,
  voiceTtsReady,
  voiceSttReady,
  documentReady,
  onBack,
  onDelete,
  onSessionGone,
}: {
  api: Api;
  draft: Draft;
  launchTask?: PracticeTask | null;
  onTaskConsumed?: () => void;
  livePractice: boolean;
  prismReady: boolean;
  voiceTtsReady: boolean;
  voiceSttReady: boolean;
  documentReady: boolean;
  onBack: () => void;
  onDelete: (latest: Draft) => void;
  onSessionGone: (message: string) => void;
}) {
  const [ws, setWs] = useState<Workspace>();
  const [selectedAttemptId, setSelectedAttemptId] = useState<string | null>(
    null,
  );
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);

  // Step 1: paste or upload source
  const [sourceMode, setSourceMode] = useState<"paste" | "pdf" | "image">(
    "paste",
  );
  const [showPasteRecovery, setShowPasteRecovery] = useState(false);
  const [sourceLabel, setSourceLabel] = useState("Pasted notes");
  const [rawText, setRawText] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [polling, setPolling] = useState(false);
  // Step 2: verify passage
  const [topic, setTopic] = useState(draft.title);
  const [location, setLocation] = useState("Paste · Block 1");
  const [selectedText, setSelectedText] = useState("");
  const [selectedBlockRef, setSelectedBlockRef] = useState<string | null>(null);
  const [selectedBlockText, setSelectedBlockText] = useState<string | null>(
    null,
  );
  // Step 3: active turn answer & M4 voice coordination
  const [answer, setAnswer] = useState("");
  const [voiceLang, setVoiceLang] = useState<"en-IN" | "te-IN">("en-IN");
  const [playbackActive, setPlaybackActive] = useState(false);
  const [recordingActive, setRecordingActive] = useState(false);
  const [stopAudioSignal, setStopAudioSignal] = useState(0);
  const answerInputRef = useRef<HTMLTextAreaElement>(null);

  // Transfer / InterviewMitra launch modal
  const transferDialog = useRef<HTMLDialogElement>(null);
  const [transferTask, setTransferTask] = useState<PracticeTask | null>(null);
  const [targetRole, setTargetRole] = useState("Machine learning engineer");

  // Evidence viewer
  const evidenceDialog = useRef<HTMLDialogElement>(null);
  const [evidencePassage, setEvidencePassage] = useState<Passage>();
  const [evidenceExcerpt, setEvidenceExcerpt] = useState("");

  // Correction modal
  const correctDialog = useRef<HTMLDialogElement>(null);
  const [editingTurn, setEditingTurn] = useState<Turn>();
  const [correctedText, setCorrectedText] = useState("");

  // Objection modal
  const objectDialog = useRef<HTMLDialogElement>(null);
  const [objectionReason, setObjectionReason] = useState("");
  const [altPassageId, setAltPassageId] = useState("");
  const [altLabel, setAltLabel] = useState("Alternate passage");
  const [altLocation, setAltLocation] = useState("Paste · Alternate");
  const [altText, setAltText] = useState("");

  const opKey = useRef(crypto.randomUUID());
  const generation = useRef(0);

  const refresh = () => setReloadKey((n) => n + 1);

  useEffect(() => {
    const id = ++generation.current;
    setLoading(true);
    api
      .workspace(draft)
      .then((next) => {
        if (id !== generation.current) return;
        setWs(next);
        setError("");
        if (next.session.target_role) setTargetRole(next.session.target_role);
        if (next.source && !next.passages.length) {
          if (next.source.blocks?.length) {
            const first = next.source.blocks[0];
            setSelectedText((prev) => prev || first.text);
            setSelectedBlockRef((prev) => prev ?? first.ref_code);
            setSelectedBlockText((prev) => prev ?? first.text);
            setLocation((prev) =>
              prev === "Paste · Block 1" ? first.location : prev,
            );
          } else if (next.source.raw_text) {
            setSelectedText((prev) => prev || next.source!.raw_text);
          }
          setTopic((prev) => prev || next.session.topic || next.session.title);
        }
        setSelectedAttemptId((prev) =>
          prev && next.attempts.some((a) => a.id === prev)
            ? prev
            : next.attempt?.id || null,
        );
        setLoading(false);
      })
      .catch((e) => {
        if (id !== generation.current) return;
        setLoading(false);
        if (e instanceof ApiError && e.status === 404) {
          onSessionGone("This session is no longer available.");
          return;
        }
        setError((e as Error).message);
      });
    return () => {
      generation.current++;
    };
  }, [api, draft.id, draft.mode, reloadKey]);

  useEffect(() => {
    if (launchTask && ws && !busy) {
      setTransferTask(launchTask);
      if (launchTask.destination_module === "interview") {
        transferDialog.current?.showModal();
      } else {
        void startFromTask(launchTask, targetRole);
      }
      onTaskConsumed?.();
    }
  }, [launchTask, ws]);

  useEffect(() => {
    const onFocus = () => {
      if (
        !busy &&
        !evidenceDialog.current?.open &&
        !correctDialog.current?.open &&
        !objectDialog.current?.open &&
        !transferDialog.current?.open
      ) {
        refresh();
      }
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("online", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("online", onFocus);
    };
  }, [busy]);

  async function runAction(task: () => Promise<Attempt | void>) {
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      const created = await task();
      if (created && "id" in created) setSelectedAttemptId(created.id);
      opKey.current = crypto.randomUUID();
      // Keep the selected attempt mounted. History reloads the profile on return.
      refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        onSessionGone("This session is no longer available.");
        return;
      }
      setError((e as Error).message);
      if (e instanceof ApiError && [409, 429, 503].includes(e.status)) {
        refresh();
      }
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    const src = ws?.source;
    if (!src || src.state !== "pending" || showPasteRecovery) return;
    let active = true;
    let timerId: number | undefined;
    const schedule = () => {
      timerId = window.setTimeout(async () => {
        if (!active) return;
        try {
          const updated = await api.pollSource(src.id, ws!.session.mode);
          if (!active) return;
          if (updated.state !== "pending") {
            setSelectedText("");
            setSelectedBlockRef(null);
            setSelectedBlockText(null);
            refresh();
            return;
          }
          schedule();
        } catch (e) {
          if (!active) return;
          if (e instanceof ApiError && e.status === 404) {
            onSessionGone("This session is no longer available.");
            return;
          }
          schedule();
        }
      }, 2500);
    };
    schedule();
    return () => {
      active = false;
      if (timerId !== undefined) window.clearTimeout(timerId);
    };
  }, [ws?.source?.id, ws?.source?.state, ws?.session.mode, showPasteRecovery]);

  function submitSource(e: FormEvent) {
    e.preventDefault();
    if (!ws) return;
    const trimmed = rawText.trim();
    if (!trimmed) {
      setError("Paste study text before continuing.");
      return;
    }
    void runAction(async () => {
      await api.createSource(
        ws.session.id,
        {
          mode: ws.session.mode,
          source_type: "paste",
          label: sourceLabel.trim() || "Pasted notes",
          text: trimmed,
          revision: ws.session.revision,
        },
        opKey.current,
      );
      setSelectedText(trimmed);
      setSelectedBlockRef(null);
      setSelectedBlockText(null);
      setLocation("Paste · Block 1");
      setShowPasteRecovery(false);
    });
  }

  function submitUpload(e: FormEvent) {
    e.preventDefault();
    if (!ws || !uploadFile || sourceMode === "paste") return;
    if (uploadFile.size > 8_000_000) {
      setError(
        "Files are limited to 8 MB. Choose a smaller file or paste your notes.",
      );
      return;
    }
    void runAction(async () => {
      const file_base64 = await fileToBase64(uploadFile);
      const label =
        sourceLabel.trim() && sourceLabel.trim() !== "Pasted notes"
          ? sourceLabel.trim()
          : uploadFile.name.slice(0, 120);
      await api.uploadSource(
        ws.session.id,
        {
          mode: ws.session.mode,
          source_type: sourceMode,
          label,
          filename: uploadFile.name.slice(0, 160),
          mime_type:
            uploadFile.type ||
            (sourceMode === "pdf" ? "application/pdf" : "image/png"),
          file_base64,
          revision: ws.session.revision,
        },
        opKey.current,
      );
      setShowPasteRecovery(false);
      setUploadFile(null);
      setSelectedText("");
      setSelectedBlockRef(null);
      setSelectedBlockText(null);
    });
  }

  async function pollOnce() {
    if (!ws?.source || polling) return;
    setPolling(true);
    setError("");
    try {
      const updated = await api.pollSource(ws.source.id, ws.session.mode);
      if (updated.state !== "pending") {
        setSelectedText("");
        setSelectedBlockRef(null);
        setSelectedBlockText(null);
        refresh();
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        onSessionGone("This session is no longer available.");
        return;
      }
      setError((e as Error).message);
    } finally {
      setPolling(false);
    }
  }

  function pickBlock(block: SourceBlock) {
    setSelectedText(block.text);
    setSelectedBlockRef(block.ref_code);
    setSelectedBlockText(block.text);
    setLocation(block.location);
    opKey.current = crypto.randomUUID();
  }

  function submitVerify(e: FormEvent) {
    e.preventDefault();
    if (!ws?.source) return;
    const trimmedTopic = topic.trim();
    const trimmedText = selectedText.trim();
    if (!trimmedTopic || !trimmedText) {
      setError("Enter both a topic and a passage to verify.");
      return;
    }
    const stillMatchesBlock =
      Boolean(selectedBlockRef) &&
      selectedBlockText !== null &&
      trimmedText === selectedBlockText.trim();
    void runAction(async () => {
      await api.verifySource(
        ws.source!.id,
        {
          mode: ws.session.mode,
          topic: trimmedTopic,
          selected_text: trimmedText,
          location: stillMatchesBlock
            ? location.trim()
            : ws.source!.source_type === "paste"
              ? location.trim() || "Paste · Block 1"
              : "Paste · Verified text",
          block_ref: stillMatchesBlock ? selectedBlockRef : null,
          revision: ws.session.revision,
        },
        opKey.current,
      );
    });
  }

  function startTurn() {
    if (!ws || !ws.passages.length) return;
    const passage = ws.passages[ws.passages.length - 1];
    void runAction(async () => {
      setAnswer("");
      return api.startAttempt(
        ws.session.id,
        {
          mode: ws.session.mode,
          passage_version_id: passage.id,
          revision: ws.session.revision,
          module: "mindcourt",
          attempt_kind: "defense",
          hints_used: false,
          prior_answer_shown: false,
        },
        opKey.current,
      );
    });
  }

  async function startFromTask(task: PracticeTask, role: string) {
    if (!ws) return;
    const passage = ws.passages.find(
      (p) => p.ref_code === task.origin_passage_ref,
    );
    if (!passage) {
      transferDialog.current?.close();
      setError(
        "The original passage is unavailable. Reopen this exercise from My History.",
      );
      return;
    }
    const kind =
      task.purpose === "independent_check"
        ? "independent_check"
        : task.destination_module === "interview"
          ? "interview"
          : "defense";
    await runAction(async () => {
      setAnswer("");
      const att = await api.startAttempt(
        ws.session.id,
        {
          mode: ws.session.mode,
          passage_version_id: passage.id,
          revision: ws.session.revision,
          module: task.destination_module,
          attempt_kind: kind,
          target_role:
            kind === "interview" || kind === "independent_check"
              ? role.trim() || "Machine learning engineer"
              : null,
          task_id: task.id,
          skill_id: task.skill_id,
          target_dimension: task.dimension,
          hints_used: false,
          prior_answer_shown: false,
        },
        crypto.randomUUID(),
      );
      transferDialog.current?.close();
      return att;
    });
  }

  function startEnglishRetry(parent: Attempt) {
    if (!ws) return;
    void runAction(async () => {
      setAnswer("");
      return api.startAttempt(
        ws.session.id,
        {
          mode: ws.session.mode,
          passage_version_id: parent.passage_version_id,
          revision: ws.session.revision,
          module: "interview",
          attempt_kind: "english_retry",
          retry_parent_attempt_id: parent.id,
          hints_used: false,
          prior_answer_shown: true,
        },
        crypto.randomUUID(),
      );
    });
  }

  function openTaskModal(task: PracticeTask) {
    setTransferTask(task);
    if (task.destination_module === "interview") {
      transferDialog.current?.showModal();
    } else {
      void startFromTask(task, targetRole);
    }
  }

  function confirmAnswer(e: FormEvent) {
    e.preventDefault();
    if (!currentAttempt?.turn) return;
    const trimmed = answer.trim();
    if (!trimmed) {
      setError("Write and review your answer before confirming.");
      return;
    }
    void runAction(async () => {
      const updated = await api.confirmTurn(
        currentAttempt.turn!.id,
        {
          mode: ws!.session.mode,
          text: trimmed,
          revision: currentAttempt.revision,
        },
        opKey.current,
      );
      setAnswer("");
      return updated;
    });
  }

  function openCorrect(turn: Turn) {
    setEditingTurn(turn);
    setCorrectedText(turn.confirmed_text || "");
    opKey.current = crypto.randomUUID();
    correctDialog.current?.showModal();
  }

  function submitCorrection(e: FormEvent) {
    e.preventDefault();
    if (!currentAttempt || !editingTurn || !ws) return;
    const trimmed = correctedText.trim();
    if (!trimmed) {
      setError("Enter the corrected answer text.");
      return;
    }
    void runAction(async () => {
      const updated = await api.correctTurn(
        editingTurn.id,
        {
          mode: ws.session.mode,
          text: trimmed,
          revision: currentAttempt.revision,
        },
        opKey.current,
      );
      setAnswer("");
      correctDialog.current?.close();
      return updated;
    });
  }

  function acceptVerdict() {
    if (!currentAttempt?.verdict || !ws) return;
    const v = currentAttempt.verdict;
    void runAction(async () => {
      return api.acceptVerdict(
        v.id,
        {
          mode: ws.session.mode,
          verdict_revision: v.verdict_revision,
          attempt_revision: currentAttempt.revision,
        },
        opKey.current,
      );
    });
  }

  function openObjection() {
    setObjectionReason("");
    setAltPassageId("");
    setAltText("");
    opKey.current = crypto.randomUUID();
    objectDialog.current?.showModal();
  }

  function submitObjection(e: FormEvent) {
    e.preventDefault();
    if (!currentAttempt?.verdict || !ws) return;
    const trimmedReason = objectionReason.trim();
    if (trimmedReason.length < 3) {
      setError("Explain why you are challenging this verdict.");
      return;
    }
    const v = currentAttempt.verdict;
    void runAction(async () => {
      let chosenAltId: string | null = altPassageId || null;
      if (altText.trim()) {
        const added = await api.addPassage(
          ws.session.id,
          {
            mode: ws.session.mode,
            label: altLabel.trim() || "Alternate passage",
            location: altLocation.trim() || "Paste · Alternate",
            text: altText.trim(),
            revision: ws.session.revision,
          },
          crypto.randomUUID(),
        );
        chosenAltId = added.id;
      }
      const updated = await api.objectVerdict(
        v.id,
        {
          mode: ws.session.mode,
          verdict_revision: v.verdict_revision,
          attempt_revision: currentAttempt.revision,
          reason: trimmedReason,
          alternate_passage_id: chosenAltId,
        },
        opKey.current,
      );
      objectDialog.current?.close();
      return updated;
    });
  }

  function retryAttempt() {
    if (!currentAttempt || !ws) return;
    void runAction(async () => {
      return api.retryAttempt(
        currentAttempt.id,
        {
          mode: ws.session.mode,
          revision: currentAttempt.revision,
        },
        crypto.randomUUID(),
      );
    });
  }

  function openEvidence(passage: Passage, excerpt = "") {
    setEvidencePassage(passage);
    setEvidenceExcerpt(excerpt);
    evidenceDialog.current?.showModal();
  }

  const latestSession = ws?.session || draft;
  const passages = ws?.passages || [];
  const verifiedPassage = passages[passages.length - 1];
  const attempts = ws?.attempts || (ws?.attempt ? [ws.attempt] : []);
  const currentAttempt =
    attempts.find((a) => a.id === selectedAttemptId) ||
    ws?.attempt ||
    undefined;
  const turns =
    currentAttempt?.turns ||
    (currentAttempt?.turn ? [currentAttempt.turn] : []);
  const activeTurn = currentAttempt?.turn;
  const verdict = currentAttempt?.verdict;
  const activeStep = ws ? stepIndex(ws) : 1;
  const modeBlocked = latestSession.mode === "live" && !livePractice;
  const prismBadge = verdict ? prismLabel(verdict.prism_status) : null;
  const sessionReadyTasks = (ws?.tasks || []).filter(
    (t) => t.state === "ready",
  );
  const isEnglishRetry = currentAttempt?.attempt_kind === "english_retry";
  const isIndependentCheck =
    currentAttempt?.attempt_kind === "independent_check";

  const findPassage = (id: string) => passages.find((p) => p.id === id);
  const turnPassage =
    currentAttempt && findPassage(currentAttempt.passage_version_id);

  const inReviewState =
    currentAttempt &&
    verdict &&
    (currentAttempt.state === "provisional_review" ||
      currentAttempt.state === "accepted" ||
      currentAttempt.state === "unresolved");

  return (
    <div className="workspace">
      <div className="row">
        <button className="link" onClick={onBack} disabled={busy}>
          <ArrowLeft size={18} />
          My History
        </button>
        <button
          className="outline danger"
          onClick={() => onDelete(latestSession)}
          disabled={busy}
        >
          <Trash2 size={16} /> Delete session
        </button>
      </div>

      <div className="meta-row">
        <span className={"pill " + latestSession.mode}>
          {latestSession.mode === "live"
            ? prismReady
              ? "Live · 105B + Prism"
              : "Live · sarvam-105b"
            : "Simulated"}
        </span>
        {latestSession.topic && (
          <span className="pill neutral">Topic: {latestSession.topic}</span>
        )}
        {latestSession.target_role && (
          <span className="pill neutral">
            Role: {latestSession.target_role}
          </span>
        )}
      </div>

      <h1>{latestSession.title}</h1>

      <ol className="steps" aria-label="Practice progress">
        {["Notes", "Verify", "Defense / Interview", "Review"].map(
          (label, i) => (
            <li
              key={label}
              className={
                i + 1 === activeStep
                  ? "current"
                  : i + 1 < activeStep
                    ? "done"
                    : ""
              }
            >
              <span>{i + 1}</span>
              {label}
            </li>
          ),
        )}
      </ol>

      {attempts.length > 1 && (
        <div className="controls" aria-label="Attempts in this session">
          {attempts.map((a) => (
            <button
              key={a.id}
              className="tab"
              aria-pressed={a.id === currentAttempt?.id}
              onClick={() => {
                setSelectedAttemptId(a.id);
                setAnswer("");
              }}
            >
              #{a.attempt_order} · {kindLabel(a)}
              {a.scenario && a.attempt_kind !== "english_retry"
                ? " · " + a.scenario
                : ""}
            </button>
          ))}
        </div>
      )}

      {modeBlocked && (
        <p role="status" className="callout">
          Live practice needs <code>SARVAM_API_KEY</code> and{" "}
          <code>PRACTICE_MAX_105B</code> on the server.
        </p>
      )}

      {error && (
        <p role="alert" className="callout alert">
          {error}
        </p>
      )}

      {loading && !ws && <p role="status">Loading session…</p>}

      {ws && (!ws.source || showPasteRecovery) && !verifiedPassage && (
        <div className="panel">
          <h2>1. Add study notes</h2>
          <p>
            Paste a short paragraph or upload a short PDF or clear image (up to
            8 MB / 5 pages). Questions stay blocked until you verify the passage
            and topic.
          </p>
          <div className="controls" aria-label="Source input mode">
            {(["paste", "pdf", "image"] as const).map((m) => (
              <button
                key={m}
                type="button"
                className="tab"
                aria-pressed={sourceMode === m}
                onClick={() => {
                  setSourceMode(m);
                  setError("");
                  setUploadFile(null);
                  opKey.current = crypto.randomUUID();
                }}
              >
                {m === "paste"
                  ? "Paste notes"
                  : m === "pdf"
                    ? "Upload PDF"
                    : "Upload image"}
              </button>
            ))}
          </div>

          {sourceMode === "paste" ? (
            <form onSubmit={submitSource}>
              <label>
                Source label
                <input
                  maxLength={120}
                  value={sourceLabel}
                  onChange={(e) => {
                    setSourceLabel(e.target.value);
                    opKey.current = crypto.randomUUID();
                  }}
                  placeholder="e.g. Week 3 ML notes"
                />
              </label>
              <label>
                Study material
                <textarea
                  required
                  rows={6}
                  maxLength={8000}
                  value={rawText}
                  onChange={(e) => {
                    setRawText(e.target.value);
                    opKey.current = crypto.randomUUID();
                  }}
                  placeholder="Paste the concept you want to defend..."
                />
              </label>
              <div className="row">
                <small>{rawText.length} / 8000 characters</small>
                <button
                  className="primary"
                  disabled={busy || !rawText.trim()}
                  type="submit"
                >
                  {busy ? "Saving…" : "Save notes"}
                </button>
              </div>
            </form>
          ) : (
            <form onSubmit={submitUpload}>
              {ws.session.mode === "live" && !documentReady && (
                <p role="status" className="callout">
                  Live file uploads need <code>PRACTICE_MAX_DOCUMENT</code> on
                  the server. Use <strong>Paste notes</strong> to continue right
                  away.
                </p>
              )}
              <p className="voice-disclosure">
                Files are sent to <strong>Sarvam Document AI</strong> only to
                extract page and block references. Sarvam reports retaining
                parsed jobs for 8 days separately from Pramaan AI deletion.
              </p>
              <label>
                Source label (optional)
                <input
                  maxLength={120}
                  value={sourceLabel === "Pasted notes" ? "" : sourceLabel}
                  onChange={(e) => {
                    setSourceLabel(e.target.value);
                    opKey.current = crypto.randomUUID();
                  }}
                  placeholder={
                    sourceMode === "pdf"
                      ? "e.g. ML lecture slides"
                      : "e.g. Whiteboard photo"
                  }
                />
              </label>
              <label className="upload-zone">
                {sourceMode === "pdf"
                  ? "Choose a PDF (max 8 MB, up to 5 pages)"
                  : "Choose a PNG or JPEG image (max 8 MB)"}
                <input
                  type="file"
                  accept={
                    sourceMode === "pdf"
                      ? "application/pdf,.pdf"
                      : "image/png,image/jpeg,.png,.jpg,.jpeg"
                  }
                  onChange={(e) => {
                    const f = e.target.files?.[0] || null;
                    setUploadFile(f);
                    setError("");
                    opKey.current = crypto.randomUUID();
                  }}
                />
              </label>
              <div className="row">
                <small>
                  {uploadFile
                    ? `${uploadFile.name} (${Math.max(1, Math.round(uploadFile.size / 1024))} KB)`
                    : "No file selected yet."}
                </small>
                <button
                  className="primary"
                  disabled={
                    busy ||
                    !uploadFile ||
                    (ws.session.mode === "live" && !documentReady)
                  }
                  type="submit"
                >
                  {busy ? "Uploading…" : "Extract text"}
                </button>
              </div>
            </form>
          )}
        </div>
      )}

      {ws &&
        ws.source &&
        !showPasteRecovery &&
        !verifiedPassage &&
        ws.source.state === "pending" && (
          <div className="panel">
            <h2>Extracting study notes…</h2>
            <p role="status" className="callout status-note">
              Waiting for Document AI to finish reading “{ws.source.label}”. You
              can wait here, check status manually, or switch to pasted notes.
            </p>
            <div className="controls action-bar">
              <button
                className="outline"
                disabled={polling || busy}
                onClick={() => void pollOnce()}
              >
                <RefreshCw size={15} />
                {polling ? "Checking…" : "Check status"}
              </button>
              <button
                className="link"
                onClick={() => {
                  setShowPasteRecovery(true);
                  setSourceMode("paste");
                  opKey.current = crypto.randomUUID();
                }}
              >
                Paste notes instead
              </button>
            </div>
          </div>
        )}

      {ws &&
        ws.source &&
        !showPasteRecovery &&
        !verifiedPassage &&
        ws.source.state === "failed" && (
          <div className="panel">
            <h2>Could not extract text</h2>
            <p role="alert" className="callout alert">
              {ws.source.last_error ||
                "Document extraction failed. Paste your notes below to keep practicing."}
            </p>
            <button
              className="primary"
              onClick={() => {
                setShowPasteRecovery(true);
                setSourceMode("paste");
                setError("");
                opKey.current = crypto.randomUUID();
              }}
            >
              Paste notes instead
            </button>
          </div>
        )}

      {ws &&
        ws.source &&
        !showPasteRecovery &&
        !verifiedPassage &&
        (ws.source.state === "ready" || ws.source.state === "partial") && (
          <form className="panel" onSubmit={submitVerify}>
            <h2>2. Verify passage and topic</h2>
            <p>
              Check the exact text you want tested. Once verified, it becomes a
              frozen reference attached to every verdict.
            </p>
            {ws.source.partial && (
              <div role="status" className="callout alert">
                <ShieldAlert size={16} />
                <span>
                  {ws.source.last_error ||
                    "Partial extraction: some pages could not be read. Verify the extracted text or paste missing content."}
                </span>
              </div>
            )}
            {ws.source.blocks && ws.source.blocks.length > 0 && (
              <div className="block-list" aria-label="Extracted page blocks">
                <div className="passage-meta">
                  Extracted blocks ({ws.source.blocks.length}) — select one to
                  verify
                </div>
                {ws.source.blocks.map((b) => (
                  <button
                    key={b.ref_code}
                    type="button"
                    className="block-card"
                    aria-pressed={selectedBlockRef === b.ref_code}
                    onClick={() => pickBlock(b)}
                  >
                    <span className="passage-meta">
                      <strong>{b.ref_code}</strong> · {b.location}
                    </span>
                    <span className="block-preview">{b.text}</span>
                  </button>
                ))}
              </div>
            )}
            <label>
              Topic
              <input
                required
                maxLength={120}
                value={topic}
                onChange={(e) => {
                  setTopic(e.target.value);
                  opKey.current = crypto.randomUUID();
                }}
                placeholder="e.g. Model evaluation"
              />
            </label>
            <label>
              Location label
              <input
                maxLength={120}
                value={location}
                onChange={(e) => {
                  setLocation(e.target.value);
                  opKey.current = crypto.randomUUID();
                }}
                placeholder="e.g. Paste · Block 1"
              />
            </label>
            <label>
              Exact passage to freeze
              <textarea
                required
                rows={6}
                maxLength={8000}
                value={selectedText}
                onChange={(e) => {
                  const val = e.target.value;
                  setSelectedText(val);
                  if (
                    selectedBlockRef &&
                    selectedBlockText !== null &&
                    val.trim() !== selectedBlockText.trim()
                  ) {
                    setSelectedBlockRef(null);
                  }
                  opKey.current = crypto.randomUUID();
                }}
              />
            </label>
            {ws.source.source_type !== "paste" && !selectedBlockRef && (
              <small>
                Edited text will be saved as a pasted reference instead of an
                unverified page citation.
              </small>
            )}
            <div className="row">
              <button
                type="button"
                className="link small-link"
                onClick={() => {
                  setShowPasteRecovery(true);
                  setSourceMode("paste");
                  opKey.current = crypto.randomUUID();
                }}
              >
                Use pasted notes instead
              </button>
              <button
                className="primary"
                disabled={busy || !topic.trim() || !selectedText.trim()}
                type="submit"
              >
                {busy ? "Verifying…" : "Verify passage"}
              </button>
            </div>
          </form>
        )}

      {ws && verifiedPassage && !currentAttempt && (
        <div className="panel">
          <h2>3. Ready for MindCourt</h2>
          <p>
            Your passage is verified and frozen. The Prosecutor asks Turn 1, the
            Expert Witness follows up on your claim in Turn 2, and the Judge
            evaluates both turns together.
          </p>
          <blockquote className="passage-box">
            <div className="passage-meta">
              <strong>{verifiedPassage.ref_code}</strong> ·{" "}
              {verifiedPassage.source_label} · {verifiedPassage.location} · v
              {verifiedPassage.version}
            </div>
            <p>{verifiedPassage.text}</p>
          </blockquote>
          <button
            className="primary"
            disabled={busy || modeBlocked}
            onClick={startTurn}
          >
            {busy ? "Starting MindCourt…" : "Start MindCourt"}
          </button>
        </div>
      )}

      {ws && currentAttempt?.why_question && !isIndependentCheck && (
        <details className="why-card">
          <summary>Why this question?</summary>
          <p>{currentAttempt.why_question.reason}</p>
          {currentAttempt.why_question.missed_step && (
            <p>
              <strong>Missed step:</strong>{" "}
              {currentAttempt.why_question.missed_step}
            </p>
          )}
          {currentAttempt.why_question.source_answer && (
            <p>
              <strong>Earlier answer:</strong>{" "}
              {currentAttempt.why_question.source_answer}
            </p>
          )}
          <p>
            <strong>
              Passage ({currentAttempt.why_question.source_passage_ref}):
            </strong>{" "}
            {currentAttempt.why_question.source_passage_text}
          </p>
        </details>
      )}

      {ws &&
        isIndependentCheck &&
        currentAttempt?.state === "awaiting_answer" && (
          <div className="callout status-note" role="status">
            <strong>Independent fresh check</strong> — prior answers and hints
            are hidden until review so an unassisted 2/2 can earn{" "}
            <strong>Demonstrated</strong>.
          </div>
        )}

      {ws &&
        (currentAttempt?.state === "generating" ||
          currentAttempt?.state === "assessing") && (
          <div className="panel">
            <h2>
              {currentAttempt.state === "generating"
                ? "Question generation was interrupted"
                : "Assessment was interrupted"}
            </h2>
            <p className="callout status-note" role="status">
              Your saved answers are safe. If the call timed out or the server
              restarted mid-request, wait a moment and click Retry to continue.
            </p>
            <button
              className="primary"
              disabled={busy || modeBlocked}
              onClick={retryAttempt}
            >
              <RefreshCw size={16} />
              {busy
                ? "Retrying…"
                : currentAttempt.state === "generating"
                  ? "Retry question"
                  : "Retry assessment"}
            </button>
          </div>
        )}

      {ws && currentAttempt?.state === "question_failed" && (
        <div className="panel">
          <h2>Question generation failed</h2>
          <p role="alert" className="callout alert">
            {currentAttempt.last_error ||
              "Could not generate the next question."}
          </p>
          <button
            className="primary"
            disabled={busy || modeBlocked}
            onClick={retryAttempt}
          >
            <RefreshCw size={16} />
            {busy ? "Retrying…" : "Retry question"}
          </button>
        </div>
      )}

      {ws && currentAttempt?.state === "awaiting_answer" && activeTurn && (
        <div className="panel">
          {turns.length > 1 && turns[0].confirmed_text && (
            <div className="evidence-card prior-turn">
              <div className="row">
                <div className="passage-meta">
                  Turn 1 · {roleLabel(turns[0].role)} (confirmed rev{" "}
                  {turns[0].answer_revision})
                </div>
                <button
                  type="button"
                  className="link small-link"
                  disabled={busy || modeBlocked}
                  onClick={() => openCorrect(turns[0])}
                >
                  <Pencil size={14} /> Edit Turn 1
                </button>
              </div>
              <p className="question-recap">{turns[0].question}</p>
              <p>{turns[0].confirmed_text}</p>
            </div>
          )}

          <form onSubmit={confirmAnswer}>
            <div className="eyebrow">
              <i /> {kindLabel(currentAttempt).toUpperCase()} ·{" "}
              {roleLabel(activeTurn.role)}
              {!isEnglishRetry ? ` · TURN ${activeTurn.turn_order} OF 2` : ""}
            </div>
            {currentAttempt.scenario && !isEnglishRetry && (
              <div className="passage-meta scenario-line">
                Scenario: {currentAttempt.scenario}
              </div>
            )}
            <h2 className="question-text">{activeTurn.question}</h2>
            <QuestionPlayer
              api={api}
              mode={ws.session.mode}
              turn={activeTurn}
              language={voiceLang}
              ttsReady={voiceTtsReady}
              disabled={recordingActive || busy}
              stopSignal={stopAudioSignal}
              onPlayingChange={setPlaybackActive}
            />
            {turnPassage && !isIndependentCheck && (
              <button
                type="button"
                className="link evidence-btn"
                onClick={() => openEvidence(turnPassage)}
              >
                <BookOpenCheck size={17} /> Inspect verified passage (
                {turnPassage.ref_code})
              </button>
            )}
            <AnswerRecorder
              api={api}
              sessionId={ws.session.id}
              sessionRevision={ws.session.revision}
              mode={ws.session.mode}
              turnId={activeTurn.id}
              consentGranted={Boolean(ws.session.voice_consent_granted)}
              sttReady={voiceSttReady}
              language={voiceLang}
              onLanguageChange={setVoiceLang}
              playbackActive={playbackActive}
              onConsentUpdated={refresh}
              onTranscript={(text) => {
                setAnswer((prev) =>
                  prev.trim() ? prev.trimEnd() + " " + text : text,
                );
                opKey.current = crypto.randomUUID();
                answerInputRef.current?.focus();
              }}
              onBeforeRecord={() => setStopAudioSignal((n) => n + 1)}
              onRecordingChange={setRecordingActive}
              onFocusTyping={() => answerInputRef.current?.focus()}
            />
            <label>
              Your answer (review and edit before confirming)
              <textarea
                ref={answerInputRef}
                required
                rows={5}
                maxLength={4000}
                value={answer}
                onChange={(e) => {
                  setAnswer(e.target.value);
                  opKey.current = crypto.randomUUID();
                }}
                placeholder={
                  isEnglishRetry
                    ? "Re-explain your previous reasoning clearly in English..."
                    : "Explain your reasoning in your own words..."
                }
              />
            </label>
            <div className="row">
              <small>
                {isEnglishRetry
                  ? "English retry updates communication feedback only — technical progress stays unchanged."
                  : activeTurn.turn_order === 1
                    ? "Confirming sends your answer to Turn 2."
                    : "Confirming asks the Judge for a provisional verdict. Nothing enters your profile until you accept."}
              </small>
              <button
                className="primary"
                disabled={
                  busy || recordingActive || modeBlocked || !answer.trim()
                }
                type="submit"
              >
                {busy
                  ? activeTurn.turn_order === 1 && !isEnglishRetry
                    ? "Preparing Turn 2…"
                    : "Reviewing…"
                  : "Confirm answer"}
              </button>
            </div>
          </form>
        </div>
      )}

      {ws && currentAttempt?.state === "assessment_failed" && (
        <div className="panel">
          <h2>
            {isEnglishRetry ? "Feedback needs a retry" : "Judge needs a retry"}
          </h2>
          <p role="alert" className="callout alert">
            {currentAttempt.last_error ||
              "Assessment failed. Your confirmed answers are saved."}
          </p>
          {turns
            .filter((t) => t.confirmed_text)
            .map((t) => (
              <div className="evidence-card prior-turn" key={t.id}>
                <div className="passage-meta">
                  Turn {t.turn_order} · {roleLabel(t.role)} (confirmed rev{" "}
                  {t.answer_revision})
                </div>
                <p>{t.confirmed_text}</p>
              </div>
            ))}
          <button
            className="primary"
            disabled={busy || modeBlocked}
            onClick={retryAttempt}
          >
            <RefreshCw size={16} />
            {busy ? "Retrying…" : "Retry assessment"}
          </button>
        </div>
      )}

      {ws && inReviewState && verdict && (
        <div className="panel">
          {isEnglishRetry ? (
            <>
              <div className="callout status-note" role="status">
                <strong>
                  English retry feedback (
                  {verdict.review_state === "accepted"
                    ? "accepted"
                    : "provisional"}
                  )
                </strong>{" "}
                — updates communication feedback only. Technical rating and
                mastery status are unchanged.
              </div>
              <h2>Communication feedback</h2>
              <p>{verdict.communication_feedback || verdict.reason}</p>
              {verdict.supported_points.length > 0 && (
                <div className="evidence-card">
                  <div className="passage-meta">Clarity highlights</div>
                  <ul className="plain-list">
                    {verdict.supported_points.map((pt, i) => (
                      <li key={i}>{pt}</li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="evidence-card prior-turn">
                <div className="passage-meta">Your English retry</div>
                <p>{verdict.learner_words}</p>
              </div>
              {verdict.review_state === "provisional" && (
                <div className="controls action-bar">
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={acceptVerdict}
                  >
                    <CheckCircle2 size={17} /> Accept communication feedback
                  </button>
                </div>
              )}
            </>
          ) : (
            <>
              {verdict.review_state === "accepted" ? (
                <div className="callout accepted-note" role="status">
                  <CheckCircle2 size={17} />
                  <span>
                    <strong>Accepted &amp; saved to your profile</strong>{" "}
                    (verdict v{verdict.verdict_revision}
                    {verdict.status_after ? " · " + verdict.status_after : ""}
                    ).
                  </span>
                </div>
              ) : verdict.review_state === "unresolved" ||
                verdict.status === "unresolved" ? (
                <div className="callout" role="status">
                  <strong>Unresolved · Unrated</strong> — no penalty or practice
                  task was added to your profile.
                </div>
              ) : (
                <div className="callout status-note" role="status">
                  <strong>
                    Provisional verdict (v{verdict.verdict_revision})
                  </strong>{" "}
                  — not added to your profile yet. Reloading leaves your profile
                  unchanged until you click <strong>Accept verdict</strong>.
                </div>
              )}

              {verdict.needs_review && (
                <div className="callout alert" role="status">
                  <ShieldAlert size={16} />
                  <span>
                    Prism flagged uncertainty or disagreement with the Judge
                    proposal. Review the cited passage carefully before
                    accepting.
                  </span>
                </div>
              )}

              <div className="verdict-head">
                <span
                  className={
                    "rating-pill " +
                    ratingLabel(verdict.rating, verdict.status).tone
                  }
                >
                  {ratingLabel(verdict.rating, verdict.status).text}
                </span>
                <span className="pill neutral">Skill: {verdict.skill_id}</span>
                {verdict.status_after && (
                  <span className="pill live">{verdict.status_after}</span>
                )}
                <span className="pill neutral">{verdict.rubric_version}</span>
                {prismBadge && (
                  <span className={"rating-pill " + prismBadge.tone}>
                    {prismBadge.text}
                  </span>
                )}
              </div>

              {verdict.evidence_note && (
                <p className="evidence-note">{verdict.evidence_note}</p>
              )}

              <div className="review-section">
                <div className="passage-meta">
                  Transcript reviewed ({turns.length} turn
                  {turns.length === 1 ? "" : "s"})
                </div>
                {turns.map((t) => (
                  <div className="evidence-card prior-turn" key={t.id}>
                    <div className="row">
                      <div className="passage-meta">
                        Turn {t.turn_order} · {roleLabel(t.role)} · answer rev{" "}
                        {t.answer_revision}
                      </div>
                      <button
                        type="button"
                        className="link small-link"
                        disabled={busy || modeBlocked}
                        onClick={() => openCorrect(t)}
                      >
                        <Pencil size={14} /> Correct Turn {t.turn_order}
                      </button>
                    </div>
                    <p className="question-recap">{t.question}</p>
                    <p>{t.confirmed_text}</p>
                  </div>
                ))}
              </div>

              {verdict.open_question && (
                <div className="callout status-note">
                  <strong>Open question:</strong> {verdict.open_question}
                </div>
              )}

              <h2>Judge rubric breakdown</h2>
              <p>{verdict.reason}</p>

              {verdict.dimensions.length > 0 ? (
                <div className="dim-grid">
                  {verdict.dimensions.map((d) => {
                    const p = findPassage(d.passage_version_id);
                    const badge = ratingLabel(d.rating, d.status);
                    return (
                      <div className="evidence-card" key={d.dimension}>
                        <div className="dim-head">
                          <strong className="dim-title">{d.dimension}</strong>
                          <span className={"rating-pill " + badge.tone}>
                            {badge.text}
                          </span>
                        </div>
                        <p>{d.reason}</p>
                        {d.prism_choice && (
                          <small>
                            Prism label: <strong>{d.prism_choice}</strong>{" "}
                            {d.prism_agrees === true
                              ? "(agrees)"
                              : d.prism_agrees === false
                                ? "(differs)"
                                : ""}
                          </small>
                        )}
                        {p && (
                          <button
                            type="button"
                            className="link evidence-btn"
                            onClick={() => openEvidence(p, d.passage_excerpt)}
                          >
                            <BookOpenCheck size={16} /> Inspect {d.passage_ref}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="evidence-grid">
                  <div className="evidence-card">
                    <div className="passage-meta">Your confirmed answer</div>
                    <p>
                      <HighlightedText
                        full={verdict.learner_words}
                        excerpt={verdict.answer_excerpt}
                      />
                    </p>
                  </div>
                  <div className="evidence-card">
                    <div className="passage-meta">
                      Supporting passage ·{" "}
                      <strong>{verdict.passage_ref}</strong> ·{" "}
                      {verdict.passage_location}
                    </div>
                    <p>{verdict.passage_excerpt}</p>
                    {findPassage(verdict.passage_version_id) && (
                      <button
                        type="button"
                        className="link evidence-btn"
                        onClick={() =>
                          openEvidence(
                            findPassage(verdict.passage_version_id)!,
                            verdict.passage_excerpt,
                          )
                        }
                      >
                        <BookOpenCheck size={17} /> Open exact verified passage
                      </button>
                    )}
                  </div>
                </div>
              )}

              {(verdict.supported_points.length > 0 || verdict.missed_step) && (
                <div className="evidence-grid">
                  {verdict.supported_points.length > 0 && (
                    <div className="evidence-card">
                      <div className="passage-meta">Supported points</div>
                      <ul className="plain-list">
                        {verdict.supported_points.map((pt, i) => (
                          <li key={i}>{pt}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {verdict.missed_step && (
                    <div className="evidence-card">
                      <div className="passage-meta">Missed reasoning step</div>
                      <p>{verdict.missed_step}</p>
                    </div>
                  )}
                </div>
              )}

              {verdict.communication_feedback && (
                <div className="evidence-card comm-card">
                  <div className="passage-meta">
                    Communication feedback (separate from technical rating)
                  </div>
                  <p>{verdict.communication_feedback}</p>
                </div>
              )}

              <div className="controls action-bar">
                {verdict.review_state === "provisional" &&
                  verdict.status === "supported" && (
                    <button
                      className="primary"
                      disabled={busy}
                      onClick={acceptVerdict}
                    >
                      <CheckCircle2 size={17} />
                      {busy ? "Saving…" : "Accept verdict"}
                    </button>
                  )}
                <button
                  type="button"
                  className="outline"
                  disabled={busy || modeBlocked}
                  onClick={openObjection}
                >
                  <ShieldAlert size={16} /> Object / Challenge
                </button>
                {verdict.review_state === "accepted" && (
                  <button
                    type="button"
                    className="outline"
                    disabled={busy || modeBlocked}
                    onClick={() => startEnglishRetry(currentAttempt)}
                  >
                    <Languages size={16} /> Retry in English
                  </button>
                )}
              </div>

              {verdict.review_state === "accepted" &&
                sessionReadyTasks.length > 0 && (
                  <div className="recommended-card next-step-box">
                    <div className="passage-meta">
                      Next recommended exercise
                    </div>
                    <p>{sessionReadyTasks[0].reason}</p>
                    <button
                      type="button"
                      className="primary"
                      disabled={busy || modeBlocked}
                      onClick={() => openTaskModal(sessionReadyTasks[0])}
                    >
                      {sessionReadyTasks[0].purpose === "independent_check"
                        ? "Start independent check"
                        : sessionReadyTasks[0].destination_module ===
                            "interview"
                          ? "Start InterviewMitra"
                          : "Return to MindCourt"}
                      <ArrowRight size={16} />
                    </button>
                  </div>
                )}

              {currentAttempt.objections.length > 0 && (
                <details>
                  <summary>
                    Objection history ({currentAttempt.objections.length})
                  </summary>
                  {currentAttempt.objections.map((o) => (
                    <div className="evidence-card prior-turn" key={o.id}>
                      <div className="passage-meta">Outcome: {o.outcome}</div>
                      <p>{o.reason}</p>
                    </div>
                  ))}
                </details>
              )}
            </>
          )}
        </div>
      )}

      <dialog
        ref={evidenceDialog}
        aria-labelledby="evidence-title"
        className="evidence-dialog"
      >
        <button
          className="close"
          type="button"
          aria-label="Close"
          onClick={() => evidenceDialog.current?.close()}
        >
          <X />
        </button>
        <h2 id="evidence-title">Verified passage</h2>
        {evidencePassage && (
          <>
            <p className="passage-meta">
              <strong>{evidencePassage.ref_code}</strong> ·{" "}
              {evidencePassage.source_label} · {evidencePassage.location} ·
              version {evidencePassage.version}
            </p>
            <blockquote className="passage-box">
              <p>
                <HighlightedText
                  full={evidencePassage.text}
                  excerpt={evidenceExcerpt}
                />
              </p>
            </blockquote>
          </>
        )}
      </dialog>

      <dialog
        ref={transferDialog}
        aria-labelledby="transfer-title"
        className="evidence-dialog"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (transferTask) void startFromTask(transferTask, targetRole);
          }}
        >
          <button
            className="close"
            type="button"
            disabled={busy}
            aria-label="Close"
            onClick={() => transferDialog.current?.close()}
          >
            <X />
          </button>
          <h2 id="transfer-title">
            {transferTask?.purpose === "independent_check"
              ? "Start independent check"
              : "Start InterviewMitra"}
          </h2>
          <p>
            {transferTask?.purpose === "independent_check"
              ? "You'll get a brand-new scenario with prior answers and hints hidden."
              : "Enter your target role or a short project description to tailor the new scenario."}
          </p>
          <label>
            Target role or project
            <input
              required
              maxLength={200}
              value={targetRole}
              onChange={(e) => setTargetRole(e.target.value)}
              placeholder="e.g. Machine learning engineer"
            />
          </label>
          <button
            className="primary"
            type="submit"
            disabled={busy || !targetRole.trim()}
          >
            {busy ? "Generating scenario…" : "Start interview"}
          </button>
        </form>
      </dialog>

      <dialog
        ref={correctDialog}
        aria-labelledby="correct-title"
        className="evidence-dialog"
      >
        <form onSubmit={submitCorrection}>
          <button
            className="close"
            type="button"
            disabled={busy}
            aria-label="Close"
            onClick={() => correctDialog.current?.close()}
          >
            <X />
          </button>
          <h2 id="correct-title">
            Correct Turn {editingTurn?.turn_order} answer
          </h2>
          <p>
            {editingTurn?.turn_order === 1
              ? "Updating Turn 1 supersedes any current verdict, removes it from your profile, and regenerates a fresh Turn 2 follow-up."
              : "Updating Turn 2 supersedes any current verdict, removes it from your profile, and requests a fresh provisional Judge verdict."}
          </p>
          <label>
            Corrected answer
            <textarea
              required
              rows={5}
              maxLength={4000}
              value={correctedText}
              onChange={(e) => {
                setCorrectedText(e.target.value);
                opKey.current = crypto.randomUUID();
              }}
            />
          </label>
          <button
            className="primary"
            type="submit"
            disabled={busy || !correctedText.trim()}
          >
            {busy ? "Updating…" : "Save correction"}
          </button>
        </form>
      </dialog>

      <dialog
        ref={objectDialog}
        aria-labelledby="object-title"
        className="evidence-dialog"
      >
        <form onSubmit={submitObjection}>
          <button
            className="close"
            type="button"
            disabled={busy}
            aria-label="Close"
            onClick={() => objectDialog.current?.close()}
          >
            <X />
          </button>
          <h2 id="object-title">Challenge this verdict</h2>
          <p>
            Challenging suspends this verdict immediately and cancels any queued
            task from it. If your notes cannot settle the objection, it remains
            unrated with no penalty.
          </p>
          <label>
            Why are you objecting?
            <textarea
              required
              rows={3}
              maxLength={1000}
              value={objectionReason}
              onChange={(e) => {
                setObjectionReason(e.target.value);
                opKey.current = crypto.randomUUID();
              }}
              placeholder="e.g. The passage does not cover this claim, or here is a clearer verified passage."
            />
          </label>
          {passages.length > 1 && (
            <label>
              Optional existing passage
              <select
                value={altPassageId}
                onChange={(e) => setAltPassageId(e.target.value)}
              >
                <option value="">Use current passages</option>
                {passages.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.ref_code} · {p.location}
                  </option>
                ))}
              </select>
            </label>
          )}
          <details className="alt-passage-details">
            <summary>Optional · Add an alternate verified passage</summary>
            <label>
              Label
              <input
                maxLength={120}
                value={altLabel}
                onChange={(e) => setAltLabel(e.target.value)}
              />
            </label>
            <label>
              Location
              <input
                maxLength={120}
                value={altLocation}
                onChange={(e) => setAltLocation(e.target.value)}
              />
            </label>
            <label>
              Alternate study passage
              <textarea
                rows={4}
                maxLength={8000}
                value={altText}
                onChange={(e) => setAltText(e.target.value)}
                placeholder="Leave blank to challenge with existing passages only."
              />
            </label>
          </details>
          <button
            className="primary"
            type="submit"
            disabled={busy || objectionReason.trim().length < 3}
          >
            {busy ? "Reassessing…" : "Submit objection"}
          </button>
        </form>
      </dialog>
    </div>
  );
}
