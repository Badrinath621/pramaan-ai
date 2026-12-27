import { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import type { Session, SupabaseClient } from "@supabase/supabase-js";
import "@fontsource-variable/dm-sans";
import "@fontsource-variable/newsreader";
import "@fontsource-variable/newsreader/wght-italic.css";
import "./style.css";
import { account, connect } from "./api/client";
import { Landing } from "./Landing";
import { History } from "./History";

const pending = "pramaan-sign-out";
function App() {
  const [client, setClient] = useState<SupabaseClient>();
  const [session, setSession] = useState<Session | null>(null);
  const [locked, lock] = useState(!!localStorage.getItem(pending));
  const [busy, wait] = useState(true);
  const [error, report] = useState("");
  const [attempt, retry] = useState(0);
  // The SDK clears the local session before attempting remote revocation.
  // Keep only the current access token in this tab until that request succeeds.
  const revoking = useRef<string | null>(null);
  useEffect(() => {
    let unsub: (() => void) | undefined;
    const restore = (e: PageTransitionEvent) => {
      if (e.persisted) window.location.reload();
    };
    const storage = (e: StorageEvent) => {
      if (e.key === pending) {
        if (!e.newValue) setSession(null);
        lock(!!e.newValue);
      }
    };
    window.addEventListener("storage", storage);
    window.addEventListener("pageshow", restore);
    connect()
      .then((c) => {
        setClient(c);
        const { data } = c.auth.onAuthStateChange((event, s) => {
          setSession(s);
          if (event === "SIGNED_OUT" && !revoking.current) {
            lock(false);
          }
          if (event === "INITIAL_SESSION") {
            wait(false);
            if (!s && locked) {
              localStorage.removeItem(pending);
              lock(false);
            }
            if (!s && /[?&#](error|code)=/.test(location.href))
              report("Sign-in did not finish. Try Google again.");
            if (
              /[?&#](code|error|error_description|access_token|refresh_token)=/.test(
                location.href,
              )
            )
              history.replaceState(null, "", "/");
            if (attempt && !s) void signIn(c);
          }
        });
        unsub = () => data.subscription.unsubscribe();
      })
      .catch((e) => {
        wait(false);
        if (attempt || locked) report(e.message);
      });
    return () => {
      unsub?.();
      window.removeEventListener("storage", storage);
      window.removeEventListener("pageshow", restore);
    };
  }, [attempt]);

  async function signIn(c: SupabaseClient) {
    report("");
    wait(true);
    try {
      const { error } = await c.auth.signInWithOAuth({
        provider: "google",
        options: {
          redirectTo: location.origin + "/",
          queryParams: { prompt: "select_account" },
        },
      });
      if (error) throw error;
    } catch {
      report("Could not start Google sign-in. Try again.");
      wait(false);
    }
  }
  async function exit() {
    lock(true);
    localStorage.setItem(pending, "1");
    wait(true);
    try {
      if (!client) throw Error();
      const token = revoking.current;
      revoking.current = token || session?.access_token || null;
      const { error } = token
        ? await client.auth.admin.signOut(token, "local")
        : await client.auth.signOut({ scope: "local" });
      if (error) throw error;
      revoking.current = null;
      report("");
      localStorage.removeItem(pending);
      history.replaceState(null, "", "/");
      lock(false);
      setSession(null);
    } catch {
      report("Sign-out could not be confirmed. Reconnect and retry.");
    } finally {
      wait(false);
    }
  }
  const id = session?.user.id;
  const api = useMemo(
    () =>
      client && id
        ? account(client, id, () => {
            report("Sign in again with Google.");
            void exit();
          })
        : null,
    [client, id],
  );
  if (locked)
    return (
      <main className="locked">
        <h2>History hidden</h2>
        <p role="alert">{error || "Finishing sign-out…"}</p>
        <button
          className="primary"
          disabled={busy}
          onClick={() => (client ? exit() : location.reload())}
        >
          Retry sign-out
        </button>
      </main>
    );
  if (api && session)
    return (
      <History
        key={id}
        api={api}
        email={session.user.email || "Google account"}
        exit={exit}
      />
    );
  return (
    <Landing
      busy={busy}
      error={error}
      go={() => {
        if (client) void signIn(client);
        else {
          wait(true);
          retry((n) => n + 1);
        }
      }}
    />
  );
}
createRoot(document.getElementById("root")!).render(<App />);
