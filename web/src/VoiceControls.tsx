import { useEffect, useRef, useState } from "react";
import {
  Keyboard,
  Mic,
  RotateCcw,
  ShieldCheck,
  Square,
  Volume2,
} from "lucide-react";
import { type Api, type Mode, type Turn } from "./api/client";

const MAX_RECORD_MS = 30_000;

function formatClock(ms: number): string {
  const sec = Math.min(30, Math.floor(ms / 1000));
  return `0:${String(sec).padStart(2, "0")}`;
}

function base64ToBlobUrl(b64: string, mime: string): string {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return URL.createObjectURL(new Blob([bytes], { type: mime }));
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = reader.result;
      if (typeof result !== "string") {
        reject(new Error("Could not encode recording."));
        return;
      }
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error("Could not read recording."));
    reader.readAsDataURL(blob);
  });
}

function pickRecorderMime(): string {
  if (typeof MediaRecorder === "undefined") return "";
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/mp4",
  ];
  for (const c of candidates) {
    if (MediaRecorder.isTypeSupported(c)) return c;
  }
  return "";
}

function speakerLabel(role: Turn["role"]): string {
  if (role === "prosecutor") return "Prosecutor voice";
  if (role === "expert_witness") return "Expert Witness voice";
  if (role === "interviewer") return "Interviewer voice";
  return "Judge voice";
}

export function QuestionPlayer({
  api,
  mode,
  turn,
  language,
  ttsReady,
  disabled,
  stopSignal,
  onPlayingChange,
}: {
  api: Api;
  mode: Mode;
  turn: Turn;
  language: "en-IN" | "te-IN";
  ttsReady: boolean;
  disabled: boolean;
  stopSignal: number;
  onPlayingChange: (playing: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [hasAudio, setHasAudio] = useState(false);
  const [error, setError] = useState("");
  const [simNote, setSimNote] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const cachedKeyRef = useRef<string>("");

  const liveMissing = mode === "live" && !ttsReady;

  function cleanupAudio() {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
    }
    if (urlRef.current) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
    cachedKeyRef.current = "";
    setHasAudio(false);
    setPlaying(false);
    onPlayingChange(false);
  }

  function stopPlayback() {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
    }
    setPlaying(false);
    onPlayingChange(false);
  }

  useEffect(() => {
    return () => {
      cleanupAudio();
    };
  }, [turn.id, turn.question]);

  useEffect(() => {
    if (stopSignal > 0) stopPlayback();
  }, [stopSignal]);

  async function playOrReplay() {
    if (disabled || busy) return;
    setError("");
    const cacheKey = `${turn.id}:${mode}:${language}`;
    if (
      urlRef.current &&
      cachedKeyRef.current === cacheKey &&
      audioRef.current
    ) {
      try {
        audioRef.current.currentTime = 0;
        await audioRef.current.play();
        setPlaying(true);
        onPlayingChange(true);
        return;
      } catch {
        setError(
          "Browser blocked audio playback. Tap Play again or read the question.",
        );
        return;
      }
    }

    setBusy(true);
    try {
      const res = await api.turnSpeech(
        turn.id,
        { mode, language_code: language },
        crypto.randomUUID(),
      );
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      const nextUrl = base64ToBlobUrl(res.audio_base64, res.mime_type);
      urlRef.current = nextUrl;
      cachedKeyRef.current = cacheKey;
      setHasAudio(true);
      setSimNote(Boolean(res.simulated));
      const el = new Audio(nextUrl);
      audioRef.current = el;
      el.onended = () => {
        setPlaying(false);
        onPlayingChange(false);
      };
      el.onerror = () => {
        setPlaying(false);
        onPlayingChange(false);
        setError(
          "Could not play question audio. The question text stays available.",
        );
      };
      await el.play();
      setPlaying(true);
      onPlayingChange(true);
    } catch (e) {
      setPlaying(false);
      onPlayingChange(false);
      setError(
        (e as Error).message ||
          "Voice playback failed. Read the question below.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="voice-bar" aria-label="Question audio controls">
      <div className="voice-row">
        <span className="passage-meta">{speakerLabel(turn.role)}</span>
        <div className="controls compact-controls">
          {!playing ? (
            <button
              type="button"
              className="outline voice-btn"
              disabled={disabled || busy || liveMissing}
              onClick={playOrReplay}
            >
              {hasAudio ? <RotateCcw size={15} /> : <Volume2 size={15} />}
              {busy ? "Loading audio…" : hasAudio ? "Replay" : "Play question"}
            </button>
          ) : (
            <button
              type="button"
              className="outline voice-btn"
              onClick={stopPlayback}
            >
              <Square size={14} /> Stop audio
            </button>
          )}
        </div>
      </div>
      {liveMissing && (
        <small>
          Live playback needs <code>PRACTICE_MAX_BULBUL</code> on the server.
          Question text stays available.
        </small>
      )}
      {simNote && !error && (
        <small>
          Simulated tone cue ({speakerLabel(turn.role)} — no Sarvam call).
        </small>
      )}
      {error && (
        <p role="alert" className="voice-error">
          {error}
        </p>
      )}
    </div>
  );
}

export function AnswerRecorder({
  api,
  sessionId,
  sessionRevision,
  mode,
  turnId,
  consentGranted,
  sttReady,
  language,
  onLanguageChange,
  playbackActive,
  onConsentUpdated,
  onTranscript,
  onBeforeRecord,
  onRecordingChange,
  onFocusTyping,
}: {
  api: Api;
  sessionId: string;
  sessionRevision: number;
  mode: Mode;
  turnId: string;
  consentGranted: boolean;
  sttReady: boolean;
  language: "en-IN" | "te-IN";
  onLanguageChange: (lang: "en-IN" | "te-IN") => void;
  playbackActive: boolean;
  onConsentUpdated: () => void;
  onTranscript: (text: string) => void;
  onBeforeRecord: () => void;
  onRecordingChange: (recording: boolean) => void;
  onFocusTyping: () => void;
}) {
  const [consentBusy, setConsentBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [clipCount, setClipCount] = useState(0);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<number | null>(null);
  const startedAtRef = useRef(0);
  const cancelledRef = useRef(false);

  const liveMissing = mode === "live" && !sttReady;

  function releaseHardware() {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      for (const track of streamRef.current.getTracks()) track.stop();
      streamRef.current = null;
    }
    recorderRef.current = null;
  }

  function discardRecording(showMessage?: string) {
    cancelledRef.current = true;
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      try {
        recorderRef.current.stop();
      } catch {
        // Ignore already-stopped recorder.
      }
    }
    chunksRef.current = [];
    releaseHardware();
    setRecording(false);
    setElapsedMs(0);
    onRecordingChange(false);
    if (showMessage) setNotice(showMessage);
  }

  useEffect(() => {
    setClipCount(0);
    setNotice("");
    setError("");
    return () => {
      discardRecording();
    };
  }, [turnId]);

  async function toggleConsent(granted: boolean) {
    setError("");
    setNotice("");
    setConsentBusy(true);
    try {
      await api.setConsent(
        sessionId,
        { mode, granted, notice_version: "m4-v1", revision: sessionRevision },
        crypto.randomUUID(),
      );
      if (!granted)
        discardRecording("Recording consent withdrawn. Audio is disabled.");
      else
        setNotice(
          "Consent saved for this session. You can record clips or keep typing.",
        );
      onConsentUpdated();
    } catch (e) {
      setError((e as Error).message || "Could not update consent.");
    } finally {
      setConsentBusy(false);
    }
  }

  async function sendClip(blob: Blob, durationMs: number) {
    setTranscribing(true);
    setError("");
    setNotice("Transcribing clip into an editable draft…");
    try {
      if (blob.size < 64) {
        throw new Error(
          "Recording looks empty or silent. Speak closer to the mic or type your answer.",
        );
      }
      const audio_base64 = await blobToBase64(blob);
      const result = await api.turnTranscribe(
        turnId,
        {
          mode,
          audio_base64,
          mime_type: blob.type || "audio/webm",
          duration_ms: Math.max(100, Math.min(MAX_RECORD_MS, durationMs)),
          language_code: language,
        },
        crypto.randomUUID(),
      );
      onTranscript(result.transcript);
      setClipCount((n) => n + 1);
      setNotice(
        result.simulated
          ? "Simulated transcript added to your draft. Edit any word before confirming."
          : "Transcript added to your draft. Review and edit any technical terms before confirming.",
      );
    } catch (e) {
      setNotice("");
      setError(
        (e as Error).message ||
          "Transcription failed. Your previous text is unchanged — retry or keep typing.",
      );
    } finally {
      chunksRef.current = [];
      setTranscribing(false);
    }
  }

  async function startRecording() {
    if (recording || transcribing || liveMissing) return;
    setError("");
    setNotice("");
    onBeforeRecord();
    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      setError(
        "This browser cannot record microphone audio. Continue typing your answer below.",
      );
      onFocusTyping();
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const mimeType = pickRecorderMime();
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);
      recorderRef.current = recorder;
      chunksRef.current = [];
      cancelledRef.current = false;
      startedAtRef.current = Date.now();
      setElapsedMs(0);
      setRecording(true);
      onRecordingChange(true);

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };

      recorder.onstop = () => {
        const duration = Math.min(
          MAX_RECORD_MS,
          Date.now() - startedAtRef.current,
        );
        const type = recorder.mimeType || mimeType || "audio/webm";
        const recorded = chunksRef.current.slice();
        const wasCancelled = cancelledRef.current;
        chunksRef.current = [];
        releaseHardware();
        setRecording(false);
        setElapsedMs(0);
        onRecordingChange(false);
        if (wasCancelled) return;
        const blob = new Blob(recorded, { type });
        void sendClip(blob, duration);
      };

      recorder.start();
      timerRef.current = window.setInterval(() => {
        const next = Date.now() - startedAtRef.current;
        if (next >= MAX_RECORD_MS) {
          setElapsedMs(MAX_RECORD_MS);
          if (
            recorderRef.current &&
            recorderRef.current.state === "recording"
          ) {
            recorderRef.current.stop();
          }
        } else {
          setElapsedMs(next);
        }
      }, 200);
    } catch (e) {
      releaseHardware();
      setRecording(false);
      onRecordingChange(false);
      const name = (e as { name?: string })?.name || "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        setError(
          "Microphone permission was denied. Your turn is still active — continue typing your answer below.",
        );
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        setError(
          "No microphone was found on this device. Continue typing your answer below.",
        );
      } else {
        setError(
          "Could not start recording. Your turn is still active — type your answer below.",
        );
      }
      onFocusTyping();
    }
  }

  function stopAndTranscribe() {
    if (!recorderRef.current || recorderRef.current.state !== "recording")
      return;
    cancelledRef.current = false;
    recorderRef.current.stop();
  }

  return (
    <div className="voice-consent" aria-label="Voice answer controls">
      <div className="voice-row">
        <div className="passage-meta">
          <ShieldCheck size={15} /> Voice input (optional · up to 30s per clip)
        </div>
        <button
          type="button"
          className="link small-link"
          onClick={onFocusTyping}
        >
          <Keyboard size={14} /> Type instead
        </button>
      </div>

      {!consentGranted ? (
        <>
          <p className="voice-disclosure">
            To transcribe speech, your audio clip is sent to{" "}
            <strong>Sarvam Saaras v4</strong> only to create an editable draft
            transcript and is discarded immediately afterward (never saved in
            your history). You can always type instead.
          </p>
          <div className="controls compact-controls">
            <button
              type="button"
              className="outline voice-btn"
              disabled={consentBusy}
              onClick={() => void toggleConsent(true)}
            >
              <Mic size={15} />
              {consentBusy ? "Saving consent…" : "Allow voice recording"}
            </button>
          </div>
        </>
      ) : (
        <>
          <div className="voice-row voice-controls-row">
            <label className="voice-lang-label">
              Speech language
              <select
                aria-label="Speech language"
                value={language}
                disabled={recording || transcribing}
                onChange={(e) =>
                  onLanguageChange(e.target.value as "en-IN" | "te-IN")
                }
              >
                <option value="en-IN">
                  English (India) · mixed tech terms
                </option>
                <option value="te-IN">Telugu + English (codemix)</option>
              </select>
            </label>
          </div>

          <div className="controls compact-controls">
            {!recording ? (
              <button
                type="button"
                className="outline voice-btn"
                disabled={transcribing || playbackActive || liveMissing}
                onClick={() => void startRecording()}
              >
                <Mic size={15} />
                {transcribing
                  ? "Transcribing…"
                  : clipCount > 0
                    ? "Record another clip"
                    : "Record answer"}
              </button>
            ) : (
              <>
                <span className="rating-pill low timer-pill" role="status">
                  Recording {formatClock(elapsedMs)} / 0:30
                </span>
                <button
                  type="button"
                  className="primary voice-btn"
                  onClick={stopAndTranscribe}
                >
                  <Square size={14} /> Stop &amp; transcribe
                </button>
                <button
                  type="button"
                  className="outline voice-btn"
                  onClick={() =>
                    discardRecording("Recording cancelled and discarded.")
                  }
                >
                  Cancel
                </button>
              </>
            )}
            <button
              type="button"
              className="link small-link"
              disabled={consentBusy || recording || transcribing}
              onClick={() => void toggleConsent(false)}
            >
              Withdraw consent
            </button>
          </div>
          {liveMissing && (
            <small>
              Live transcription needs <code>PRACTICE_MAX_SAARAS</code> on the
              server. Typing remains available.
            </small>
          )}
          {playbackActive && !recording && (
            <small>Stop question audio before starting a recording.</small>
          )}
        </>
      )}

      {notice && (
        <small role="status" className="voice-notice">
          {notice}
        </small>
      )}
      {error && (
        <p role="alert" className="voice-error">
          {error}
        </p>
      )}
    </div>
  );
}
