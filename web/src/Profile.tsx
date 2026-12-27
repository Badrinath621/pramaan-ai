import { useRef, useState } from "react";
import { ArrowRight, X } from "lucide-react";
import type {
  Mode,
  PracticeTask,
  ProfileSummary,
  TargetProgress,
} from "./api/client";

function statusTone(status: string | null | undefined, rating: number): string {
  if (status === "Demonstrated") return "good";
  if (status === "Improving") return "mid";
  if (rating === 2) return "good";
  if (rating === 1) return "mid";
  return "low";
}

export function ProfilePanel({
  mode,
  profile,
  busy,
  onStartTask,
}: {
  mode: Mode;
  profile: ProfileSummary;
  busy: boolean;
  onStartTask: (task: PracticeTask) => void;
}) {
  const [selectedTarget, setSelectedTarget] = useState<TargetProgress>();
  const dialog = useRef<HTMLDialogElement>(null);

  const hasAnything =
    profile.entries.length > 0 ||
    profile.targets.length > 0 ||
    profile.tasks.length > 0 ||
    profile.english_retries.length > 0 ||
    profile.open_questions.length > 0;

  if (!hasAnything) return null;

  const rec = profile.recommended_task;
  const targetRetries = selectedTarget
    ? profile.english_retries.filter((r) =>
        selectedTarget.history.some(
          (h) => h.attempt_id === r.retry_parent_attempt_id,
        ),
      )
    : [];

  return (
    <div className="profile-panel" aria-label="Learning profile">
      <h2>Learning profile · {mode}</h2>
      <p className="profile-sub">
        Technical progress comes only from accepted verdicts in distinct
        scenarios. English retries update communication feedback separately.
      </p>

      {rec && (
        <div className="recommended-card">
          <div className="passage-meta">
            Recommended next exercise ·{" "}
            {rec.purpose === "independent_check"
              ? "Independent check"
              : rec.destination_module === "interview"
                ? "InterviewMitra"
                : "Focused MindCourt"}
          </div>
          <h3>
            {rec.skill_id} · {rec.dimension}
          </h3>
          <p>{rec.reason}</p>
          {rec.purpose !== "independent_check" && rec.origin_passage_ref && (
            <details className="why-details">
              <summary>Why this exercise?</summary>
              {rec.origin_answer_excerpt && (
                <p>
                  <strong>Source answer:</strong> {rec.origin_answer_excerpt}
                </p>
              )}
              <p>
                <strong>Passage ({rec.origin_passage_ref}):</strong>{" "}
                {rec.origin_passage_text}
              </p>
            </details>
          )}
          <button
            className="primary"
            disabled={busy}
            onClick={() => onStartTask(rec)}
          >
            {rec.purpose === "independent_check"
              ? "Start independent check"
              : rec.destination_module === "interview"
                ? "Start InterviewMitra"
                : "Return to MindCourt"}
            <ArrowRight size={16} />
          </button>
        </div>
      )}

      {profile.targets.length > 0 && (
        <div className="profile-block">
          <div className="passage-meta">Progress by skill &amp; dimension</div>
          <div className="profile-list">
            {profile.targets.map((t) => (
              <div
                className="profile-row"
                key={t.concept_id + t.skill_id + t.dimension}
              >
                <div>
                  <strong>{t.topic}</strong> · {t.skill_id} · {t.dimension}
                  <small className="target-meta">
                    {t.history.length} accepted attempt
                    {t.history.length === 1 ? "" : "s"}
                    {t.independent_check_pending
                      ? " · Independent check pending"
                      : ""}
                  </small>
                </div>
                <div className="controls compact-controls">
                  <span
                    className={
                      "rating-pill " +
                      statusTone(t.current_status, t.latest_rating)
                    }
                  >
                    {t.latest_rating} / 2 ·{" "}
                    {t.current_status || "Check pending"}
                  </span>
                  <button
                    className="link small-link"
                    onClick={() => {
                      setSelectedTarget(t);
                      dialog.current?.showModal();
                    }}
                  >
                    Compare
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {profile.tasks.length > 1 && (
        <div className="profile-block">
          <div className="passage-meta">Other queued tasks</div>
          {profile.tasks
            .filter((t) => t.id !== rec?.id)
            .map((t) => (
              <div className="evidence-card" key={t.id}>
                <div className="row">
                  <div className="passage-meta">
                    {t.purpose === "independent_check"
                      ? "Independent check"
                      : t.destination_module === "interview"
                        ? "InterviewMitra"
                        : "MindCourt"}{" "}
                    · {t.skill_id} · {t.dimension} · {t.state}
                  </div>
                  {t.state === "ready" && (
                    <button
                      className="link small-link"
                      disabled={busy}
                      onClick={() => onStartTask(t)}
                    >
                      Open
                    </button>
                  )}
                </div>
                <p>{t.reason}</p>
              </div>
            ))}
        </div>
      )}

      {profile.english_retries.length > 0 && (
        <div className="profile-block">
          <div className="passage-meta">
            English retries (communication feedback only — technical rating
            unchanged)
          </div>
          {profile.english_retries.map((r) => (
            <div className="evidence-card comm-card" key={r.verdict_id}>
              <div className="passage-meta">{r.skill_id} · English retry</div>
              <p>{r.communication_feedback}</p>
            </div>
          ))}
        </div>
      )}

      {profile.open_questions.length > 0 && (
        <div className="profile-block">
          <div className="passage-meta">
            Open unresolved questions (unrated, separate from profile)
          </div>
          {profile.open_questions.map((q) => (
            <div className="evidence-card" key={q.verdict_id}>
              <div className="passage-meta">{q.session_title}</div>
              <p>{q.open_question}</p>
            </div>
          ))}
        </div>
      )}

      <dialog
        ref={dialog}
        aria-labelledby="compare-title"
        className="evidence-dialog"
      >
        <button
          className="close"
          type="button"
          aria-label="Close"
          onClick={() => dialog.current?.close()}
        >
          <X />
        </button>
        <h2 id="compare-title">Attempt comparison &amp; evidence</h2>
        {selectedTarget && (
          <>
            <p className="passage-meta">
              {selectedTarget.topic} · {selectedTarget.skill_id} ·{" "}
              {selectedTarget.dimension} · Current:{" "}
              <strong>
                {selectedTarget.current_status || "Check pending"}
              </strong>
            </p>
            {selectedTarget.history.map((h) => (
              <div className="evidence-card prior-turn" key={h.id}>
                <div className="row">
                  <strong>
                    #{h.attempt_order} ·{" "}
                    {h.scenario ||
                      (h.attempt_kind === "interview"
                        ? "InterviewMitra"
                        : "MindCourt")}
                  </strong>
                  <span
                    className={"rating-pill " + statusTone(h.status, h.rating)}
                  >
                    {h.rating} / 2 · {h.status || "Check pending"}
                  </span>
                </div>
                <p>
                  <strong>Your answer</strong>
                  <br />
                  {h.learner_words}
                </p>
                <p>
                  <strong>Passage ({h.passage_ref})</strong>
                  <br />
                  {h.passage_excerpt}
                </p>
                {h.evidence_reason && <p>{h.evidence_reason}</p>}
                {h.communication_feedback && (
                  <small>
                    Communication feedback: {h.communication_feedback}
                  </small>
                )}
              </div>
            ))}
            {targetRetries.length > 0 && (
              <div className="evidence-card comm-card">
                <div className="passage-meta">
                  Linked English retries (communication only)
                </div>
                {targetRetries.map((r) => (
                  <p key={r.verdict_id}>{r.communication_feedback}</p>
                ))}
              </div>
            )}
          </>
        )}
      </dialog>
    </div>
  );
}
