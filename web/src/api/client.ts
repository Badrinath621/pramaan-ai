import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import type { components } from "./schema";

export type Schema = components["schemas"];
export type Draft = Schema["Draft"];
export type Mode = Draft["mode"];
export type Probe = Schema["ProbeResult"];
export type Workspace = Schema["WorkspaceView"];
export type Passage = Schema["PassageView"];
export type Attempt = Schema["AttemptView"];
export type Turn = Schema["TurnPublicView"];
export type Verdict = Schema["VerdictView"];
export type DimensionVerdict = Schema["DimensionVerdictView"];
export type PracticeTask = Schema["PracticeTaskView"];
export type ProfileSummary = Schema["ProfileSummaryView"];
export type ConceptDetail = Schema["ConceptDetailView"];
export type TargetProgress = Schema["TargetProgressView"];
export type ConsentView = Schema["ConsentView"];
export type SpeechResult = Schema["SpeechResult"];
export type TranscribeResult = Schema["TranscribeResult"];
export type SourceBlock = Schema["SourceBlockView"];

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch("/api/v1/" + path, {
    ...init,
    cache: "no-store",
  }).catch(() => {
    throw new ApiError(
      503,
      "Could not reach the API. Start the local server and retry.",
    );
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      response.status,
      body?.detail || "API unavailable. Check the local server and retry.",
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export async function connect() {
  const config = await request<Schema["PublicConfig"]>("config");
  return createClient(config.url, config.key, { auth: { flowType: "pkce" } });
}

export function account(
  client: SupabaseClient,
  user: string,
  invalid: () => void,
) {
  async function call<T>(
    path: string,
    method = "GET",
    data?: unknown,
    key?: string,
  ): Promise<T> {
    const send = async (recover: boolean): Promise<T> => {
      const {
        data: { session },
      } = await client.auth.getSession();
      if (!session || session.user.id !== user)
        throw new ApiError(401, "Session changed.");
      try {
        return await request<T>(path, {
          method,
          headers: {
            Authorization: "Bearer " + session.access_token,
            ...(key ? { "Idempotency-Key": key } : {}),
            ...(data ? { "Content-Type": "application/json" } : {}),
          },
          body: data ? JSON.stringify(data) : undefined,
        });
      } catch (error) {
        if (
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403)
        ) {
          if ((await client.auth.getSession()).data.session?.user.id !== user)
            throw error;
          if (recover && error.status === 401 && !path.startsWith("probes/")) {
            const result = await client.auth.refreshSession();
            if (result.data.session?.user.id === user) return send(false);
          }
          if ((await client.auth.getSession()).data.session?.user.id === user)
            invalid();
        }
        throw error;
      }
    };
    return send(true);
  }
  return {
    access: () => call<Schema["Access"]>("access"),
    profile: (mode: Mode) => call<ProfileSummary>("profile?mode=" + mode),
    conceptProfile: (conceptId: string, mode: Mode) =>
      call<ConceptDetail>("profile/concepts/" + conceptId + "?mode=" + mode),
    list: (mode: Mode) => call<Draft[]>("sessions?mode=" + mode),
    open: (draft: Draft) =>
      call<Draft>("sessions/" + draft.id + "?mode=" + draft.mode),
    workspace: (draft: Draft) =>
      call<Workspace>("sessions/" + draft.id + "/workspace?mode=" + draft.mode),
    create: (draft: Schema["DraftInput"], key: string) =>
      call<Draft>("sessions", "POST", draft, key),
    createSource: (
      sessionId: string,
      input: Schema["SourceInput"],
      key: string,
    ) =>
      call<Schema["SourceView"]>(
        "sessions/" + sessionId + "/sources",
        "POST",
        input,
        key,
      ),
    uploadSource: (
      sessionId: string,
      input: Schema["UploadSourceInput"],
      key: string,
    ) =>
      call<Schema["SourceView"]>(
        "sessions/" + sessionId + "/sources/upload",
        "POST",
        input,
        key,
      ),
    pollSource: (sourceId: string, mode: Mode) =>
      call<Schema["SourceView"]>(
        "sources/" + sourceId + "/poll?mode=" + mode,
        "POST",
      ),
    verifySource: (
      sourceId: string,
      input: Schema["VerifySourceInput"],
      key: string,
    ) =>
      call<Schema["VerifyResult"]>(
        "sources/" + sourceId + "/verify",
        "POST",
        input,
        key,
      ),
    addPassage: (
      sessionId: string,
      input: Schema["AddPassageInput"],
      key: string,
    ) =>
      call<Passage>("sessions/" + sessionId + "/passages", "POST", input, key),
    startAttempt: (
      sessionId: string,
      input: Schema["AttemptInput"],
      key: string,
    ) =>
      call<Attempt>("sessions/" + sessionId + "/attempts", "POST", input, key),
    confirmTurn: (
      turnId: string,
      input: Schema["ConfirmTurnInput"],
      key: string,
    ) => call<Attempt>("turns/" + turnId + "/confirm", "POST", input, key),
    correctTurn: (
      turnId: string,
      input: Schema["CorrectTurnInput"],
      key: string,
    ) => call<Attempt>("turns/" + turnId + "/correct", "POST", input, key),
    retryAttempt: (
      attemptId: string,
      input: Schema["RetryAttemptInput"],
      key: string,
    ) => call<Attempt>("attempts/" + attemptId + "/retry", "POST", input, key),
    acceptVerdict: (
      verdictId: string,
      input: Schema["AcceptVerdictInput"],
      key: string,
    ) => call<Attempt>("verdicts/" + verdictId + "/accept", "POST", input, key),
    objectVerdict: (
      verdictId: string,
      input: Schema["ObjectVerdictInput"],
      key: string,
    ) => call<Attempt>("verdicts/" + verdictId + "/object", "POST", input, key),
    setConsent: (
      sessionId: string,
      input: Schema["ConsentInput"],
      key: string,
    ) =>
      call<ConsentView>(
        "sessions/" + sessionId + "/consent",
        "POST",
        input,
        key,
      ),
    turnSpeech: (turnId: string, input: Schema["SpeechInput"], key: string) =>
      call<SpeechResult>("turns/" + turnId + "/speech", "POST", input, key),
    turnTranscribe: (
      turnId: string,
      input: Schema["TranscribeInput"],
      key: string,
    ) =>
      call<TranscribeResult>(
        "turns/" + turnId + "/transcribe",
        "POST",
        input,
        key,
      ),
    remove: (draft: Draft) =>
      call<void>(
        "sessions/" +
          draft.id +
          "?mode=" +
          draft.mode +
          "&revision=" +
          draft.revision,
        "DELETE",
        undefined,
        crypto.randomUUID(),
      ),
    probe: (name: Probe["service"]) =>
      call<Probe>("probes/" + name, "POST", undefined, crypto.randomUUID()),
  };
}
export type Api = ReturnType<typeof account>;
