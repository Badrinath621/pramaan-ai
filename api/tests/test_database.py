"""Runs only on an isolated loopback cluster created by this test."""

import json
import secrets
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import psycopg
import pytest
from app.auth import User
from app.config import ROOT, Settings
from app.domain.contracts import Problem
from app.main import create_app
from app.providers.practice import PracticeProvider
from app.storage.db import Store
from check_config import check_storage
from fastapi.testclient import TestClient
from psycopg import sql

from pramaan import setup_sql

BIN = ROOT.parent / ".local/pg/node_modules/@embedded-postgres/windows-x64/native/bin"
pytestmark = pytest.mark.skipif(
    not (BIN / "initdb.exe").exists(),
    reason="Install the isolated Windows PostgreSQL test binaries",
)
A = User(uuid4(), uuid4())
B = User(uuid4(), uuid4())
A2 = User(A.id, uuid4())

PASSAGE_TEXT = (
    "High training accuracy can reflect overfitting. "
    "Evaluate generalization on independent labeled examples that the model has never seen."
)


@pytest.fixture(scope="module")
def cluster():
    password = secrets.token_hex(24)
    with TemporaryDirectory(dir=ROOT.parent / ".local") as temp:
        path = Path(temp)
        pw = path / "pw"
        pw.write_text(password + "\n", encoding="ascii")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        subprocess.run(
            [
                BIN / "initdb.exe",
                "-D",
                path / "data",
                "--encoding=UTF8",
                "--locale=C",
                "-U",
                "postgres",
                "--auth=scram-sha-256",
                "--pwfile",
                pw,
                "--no-sync",
            ],
            check=True,
        )
        ctl = [BIN / "pg_ctl.exe", "-D", path / "data", "-w"]
        subprocess.run(
            [*ctl, "-l", path / "db.log", "-o", f"-h 127.0.0.1 -p {port}", "start"],
            check=True,
        )
        try:

            def dsn(name):
                return f"postgresql://{name}:{password}@127.0.0.1:{port}/postgres"

            with psycopg.connect(dsn("postgres"), autocommit=True) as db:
                db.execute("""create schema auth;
                    create table auth.users(id uuid primary key);
                    create table auth.sessions(id uuid primary key,user_id uuid,not_after timestamptz);
                    create table auth.identities(user_id uuid,provider text);""")
                db.execute(setup_sql())
                assert db.execute(
                    "select rolname, rolcanlogin from pg_roles "
                    "where rolname in ('pramaan_dev_app','pramaan_prod_app') order by 1"
                ).fetchall() == [("pramaan_dev_app", True), ("pramaan_prod_app", False)]
                for migration in sorted((ROOT / "migrations").glob("*.sql")):
                    db.execute(migration.read_text(encoding="utf8"))
                for role in ("pramaan_dev_app", "pramaan_prod_app"):
                    db.execute(
                        sql.SQL("alter role {} login password {}").format(
                            sql.Identifier(role), sql.Literal(password)
                        )
                    )
                for user in (A, B):
                    db.execute("insert into auth.users values(%s)", (user.id,))
                    db.execute(
                        "insert into auth.identities values(%s,'google')", (user.id,)
                    )
                for user in (A, B, A2):
                    db.execute(
                        "insert into auth.sessions values(%s,%s,null)",
                        (user.session, user.id),
                    )
                yield (
                    db,
                    Settings(
                        "https://test.supabase.co",
                        "sb_publishable_test",
                        dsn("pramaan_dev_app"),
                        sarvam_key="server-only",
                        practice_105b_bound="0.5",
                        practice_prism_bound="0.25",
                        practice_bulbul_bound="0.5",
                        practice_saaras_bound="0.5",
                        practice_document_bound="1.0",
                    ),
                    Settings("", "", "" + dsn("pramaan_prod_app"), "production"),
                )
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


def test_setup_storage_check(cluster):
    _, cfg, _ = cluster
    check_storage(cfg)


def test_history(cluster):
    db, cfg, prod = cluster
    app = create_app(cfg)
    app.state.auth.verify = {
        "one": A,
        "two": A2,
        "other": B,
        "revoked": User(A.id, uuid4()),
    }.__getitem__
    client = TestClient(app)
    url = "/api/v1/sessions"

    def headers(token, key=None):
        return {
            "Authorization": "Bearer " + token,
            "Idempotency-Key": str(key or uuid4()),
        }

    h = headers("one")
    draft = {"title": "Model evaluation", "mode": "simulated"}

    def send():
        return client.post(url, headers=h, json=draft).json()

    with ThreadPoolExecutor(2) as workers:
        first, second = list(workers.map(lambda _: send(), range(2)))
    assert first == second and first["step"] == "draft"
    assert client.post(url, headers=h, json=dict(draft, mode="live")).status_code == 409
    path = url + "/" + first["id"] + "?mode=simulated"
    assert client.get(path, headers=headers("two")).json() == first
    assert client.get(url + "?mode=live", headers=h).json() == []
    assert client.get(url + "?mode=simulated", headers=headers("other")).json() == []
    assert client.get(path, headers=headers("other")).status_code == 404
    assert (
        client.delete(path + "&revision=1", headers=headers("other")).status_code == 404
    )
    assert client.get(path, headers=headers("revoked")).status_code == 401
    with Store(cfg).owned(B) as connection:
        assert not connection.execute("select * from sessions").fetchall()
    assert Store(prod).list(A, "simulated") == []
    assert client.delete(path + "&revision=2", headers=h).status_code == 409
    assert (
        client.delete(path + "&revision=1", headers=headers("two")).status_code == 204
    )
    assert client.get(path, headers=h).status_code == 404
    assert client.post(url, headers=h, json=draft).status_code == 409
    assert not db.execute("select * from pramaan_dev.sessions").fetchall()


def test_shared_budget(cluster):
    db, cfg, prod = cluster

    def reserve(user, n, key=None, settings=cfg):
        try:
            Store(settings).reserve(user, key or uuid4(), "105b", n)
            return "ok"
        except Problem as exc:
            return exc.message

    assert "paused" in reserve(A, 1)
    db.execute("insert into pramaan_control.budget(initial) values(100)")
    assert "exhausted" in reserve(A, 51)
    key = uuid4()
    assert reserve(A, 10, key) == "ok"
    Store(cfg).finish(A, key, "unknown", 50, {"total_tokens": 2})
    assert "duplicate" in reserve(A, 10, key)
    with ThreadPoolExecutor(6) as workers:
        results = list(workers.map(lambda user: reserve(user, 20), [A, B, A, B, A, B]))
    assert results.count("ok") == 2
    assert "exhausted" in reserve(B, 1)
    fresh = create_app(cfg)
    with pytest.raises(Problem, match="exhausted"):
        fresh.state.store.reserve(A, uuid4(), "bulbul", 1)
    assert "paused" in reserve(B, 1, settings=prod)
    db.execute("update pramaan_control.budget set phase='rehearsal'")
    assert reserve(B, 10) == "ok"
    db.execute("update pramaan_control.budget set phase='hosted'")
    assert "paused" in reserve(A, 1)
    assert reserve(B, 40, settings=prod) == "ok"
    assert "exhausted" in reserve(A, 1, settings=prod)
    assert db.execute(
        "select development,demo from pramaan_control.budget"
    ).fetchone() == (50, 50)
    assert db.execute(
        "select usage from pramaan_control.reservations where request_id=%s", (key,)
    ).fetchone() == ({"total_tokens": 2},)


def test_m2_mindcourt_review_correction_objection_and_delete(cluster):
    db, cfg, _prod = cluster
    db.execute(
        "update pramaan_control.budget set initial=20000000, phase='development'"
    )
    app = create_app(cfg)
    app.state.auth.verify = {"a": A, "b": B}.__getitem__
    client = TestClient(app)

    def hdr(tok, key=None):
        return {
            "Authorization": "Bearer " + tok,
            "Idempotency-Key": str(key or uuid4()),
        }

    # --- 1. Simulated 2-turn MindCourt + Review + Accept (R1) + Correction (A2, R2) + Objection (A3) ---
    session = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "MindCourt eval", "mode": "simulated"},
    ).json()
    sid = session["id"]
    # Reject blank source & attempt before verify
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/sources",
            headers=hdr("a"),
            json={"mode": "simulated", "text": "   ", "revision": 1},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/attempts",
            headers=hdr("a"),
            json={
                "mode": "simulated",
                "passage_version_id": str(uuid4()),
                "revision": 1,
            },
        ).status_code
        == 409
    )

    src = client.post(
        f"/api/v1/sessions/{sid}/sources",
        headers=hdr("a"),
        json={"mode": "simulated", "text": PASSAGE_TEXT, "revision": 1},
    ).json()
    assert (
        client.get(
            f"/api/v1/sources/{src['id']}?mode=simulated", headers=hdr("b")
        ).status_code
        == 404
    )
    verified = client.post(
        f"/api/v1/sources/{src['id']}/verify",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "topic": "Model evaluation",
            "selected_text": PASSAGE_TEXT,
            "revision": 2,
        },
    ).json()
    pid = verified["passage"]["id"]

    # Turn 1: Prosecutor
    att = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={"mode": "simulated", "passage_version_id": pid, "revision": 3},
    ).json()
    assert att["state"] == "awaiting_answer"
    assert att["turn"]["turn_order"] == 1 and att["turn"]["role"] == "prosecutor"
    assert "expected_reasoning" not in json.dumps(att)
    assert (
        client.get(
            f"/api/v1/sessions/{sid}/workspace?mode=simulated", headers=hdr("b")
        ).status_code
        == 404
    )

    # Confirm Turn 1 -> Expert Witness Turn 2
    t1_id = att["turn"]["id"]
    att = client.post(
        f"/api/v1/turns/{t1_id}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I will check training accuracy again.",
            "revision": att["revision"],
        },
    ).json()
    assert att["state"] == "awaiting_answer"
    assert len(att["turns"]) == 2
    assert att["turns"][1]["role"] == "expert_witness"
    assert "memorized" in att["turns"][1]["question"].lower()
    assert "expected_reasoning" not in json.dumps(att)

    # Confirm Turn 2 -> Provisional Judge verdict (profile STILL untouched!)
    t2_id = att["turns"][1]["id"]
    att = client.post(
        f"/api/v1/turns/{t2_id}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Still check the training set accuracy.",
            "revision": att["revision"],
        },
    ).json()
    assert att["state"] == "provisional_review"
    verdict = att["verdict"]
    assert verdict["review_state"] == "provisional"
    assert verdict["rating"] == 0
    assert len(verdict["dimensions"]) == 3
    assert verdict["communication_feedback"]
    prof_before = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert prof_before["entries"] == [] and prof_before["tasks"] == []

    # Accept twice with same Idempotency-Key (double-click), then stale accept from tab 2 (R1)
    accept_key = uuid4()
    accept_body = {
        "mode": "simulated",
        "verdict_revision": verdict["verdict_revision"],
        "attempt_revision": att["revision"],
    }
    acc1 = client.post(
        f"/api/v1/verdicts/{verdict['id']}/accept",
        headers=hdr("a", accept_key),
        json=accept_body,
    ).json()
    acc2 = client.post(
        f"/api/v1/verdicts/{verdict['id']}/accept",
        headers=hdr("a", accept_key),
        json=accept_body,
    ).json()
    assert acc1 == acc2 and acc1["verdict"]["review_state"] == "accepted"
    assert (
        client.post(
            f"/api/v1/verdicts/{verdict['id']}/accept",
            headers=hdr("a"),
            json=accept_body,
        ).status_code
        == 409
    )
    prof_after = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert len(prof_after["entries"]) == 3
    assert len(prof_after["tasks"]) == 3
    assert all(t["destination_module"] == "interview" for t in prof_after["tasks"])
    assert prof_after["recommended_task"] is not None
    assert prof_after["recommended_task"]["destination_module"] == "interview"

    # A2: Correct Turn 2 ("training set" -> "independent test set") supersedes accepted verdict & clears profile
    corrected = client.post(
        f"/api/v1/turns/{t2_id}/correct",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I would evaluate on an independent test set of unseen emails.",
            "revision": acc1["revision"],
        },
    ).json()
    assert corrected["state"] == "provisional_review"
    assert corrected["verdict"]["verdict_revision"] == 2
    assert corrected["verdict"]["review_state"] == "provisional"
    assert corrected["verdict"]["rating"] == 2
    prof_mid = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert prof_mid["entries"] == [] and prof_mid["tasks"] == []

    # R2: Correct Turn 1 regenerates Turn 2 (generation=2) and marks old Turn 2 inactive
    regen = client.post(
        f"/api/v1/turns/{t1_id}/correct",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I will test on unseen examples and inspect why overfitting happens.",
            "revision": corrected["revision"],
        },
    ).json()
    assert regen["state"] == "awaiting_answer"
    assert len(regen["turns"]) == 2
    assert regen["turns"][1]["id"] != t2_id
    assert regen["turns"][1]["generation"] == 2

    # Confirm regenerated Turn 2 -> provisional verdict v3 -> Accept -> Object (A3)
    t2_new = regen["turns"][1]["id"]
    rev3 = client.post(
        f"/api/v1/turns/{t2_new}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I will keep an independent test set untouched.",
            "revision": regen["revision"],
        },
    ).json()
    assert rev3["verdict"]["verdict_revision"] == 3
    acc3 = client.post(
        f"/api/v1/verdicts/{rev3['verdict']['id']}/accept",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": 3,
            "attempt_revision": rev3["revision"],
        },
    ).json()
    assert acc3["verdict"]["review_state"] == "accepted"

    # A3: Unsettled objection suspends accepted verdict, clears profile/tasks, leaves unresolved unrated
    obj = client.post(
        f"/api/v1/verdicts/{acc3['verdict']['id']}/object",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": 3,
            "attempt_revision": acc3["revision"],
            "reason": "The notes cannot settle this deployment edge case.",
        },
    ).json()
    assert obj["state"] == "unresolved"
    assert obj["verdict"]["review_state"] == "unresolved"
    assert obj["verdict"]["rating"] is None
    assert obj["verdict"]["open_question"]
    prof_obj = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert prof_obj["entries"] == [] and prof_obj["tasks"] == []
    assert len(prof_obj["open_questions"]) == 1

    # Add alternate passage owner isolation check
    alt_rev = client.get(
        f"/api/v1/sessions/{sid}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    alt = client.post(
        f"/api/v1/sessions/{sid}/passages",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": PASSAGE_TEXT,
            "revision": alt_rev,
        },
    )
    assert alt.status_code == 200 and alt.json()["version"] == 2
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/passages",
            headers=hdr("b"),
            json={"mode": "simulated", "text": PASSAGE_TEXT, "revision": alt_rev + 1},
        ).status_code
        == 404
    )

    # --- 2. Live 105B + Prism mocked failure/retry/delete cleanup ---
    ls = client.post(
        "/api/v1/sessions", headers=hdr("a"), json={"title": "Live M2", "mode": "live"}
    ).json()
    lsid = ls["id"]
    lsrc = client.post(
        f"/api/v1/sessions/{lsid}/sources",
        headers=hdr("a"),
        json={"mode": "live", "text": PASSAGE_TEXT, "revision": 1},
    ).json()
    lver = client.post(
        f"/api/v1/sources/{lsrc['id']}/verify",
        headers=hdr("a"),
        json={
            "mode": "live",
            "topic": "Model evaluation",
            "selected_text": PASSAGE_TEXT,
            "revision": 2,
        },
    ).json()
    lpid = lver["passage"]["id"]
    calls = {"n": 0}

    def mock_live(req: httpx.Request):
        if req.url.path == "/v2/systemone":
            return httpx.Response(
                200,
                json={
                    "answers": {"application": {"choice": "0"}},
                    "usage": {"input_tokens": 12},
                },
            )
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "question": "How do you test generalization?",
                                        "expected_reasoning": "Use independent unseen labeled examples.",
                                        "passage_id": lpid,
                                        "dimension": "application",
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        if calls["n"] == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "question": "What if training accuracy is 99% from memorization?",
                                        "expected_reasoning": "Evaluate on independent unseen examples.",
                                        "passage_id": lpid,
                                        "dimension": "application",
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        if calls["n"] == 3:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "skill_id": "unseen-data",
                                    "dimensions": [
                                        {
                                            "dimension": dim,
                                            "rating": 0,
                                            "status": "supported",
                                            "passage_id": lpid,
                                            "passage_excerpt": PASSAGE_TEXT,
                                            "answer_excerpt": "training accuracy",
                                            "reason": f"{dim} misses unseen labeled examples.",
                                        }
                                        for dim in (
                                            "understanding",
                                            "reasoning",
                                            "application",
                                        )
                                    ],
                                    "supported_points": [],
                                    "missed_step": "Need independent unseen data.",
                                    "communication_feedback": "Clear answer (clarity only).",
                                    "open_question": None,
                                }
                            )
                        }
                    }
                ]
            },
        )

    app.state.practice = PracticeProvider(
        cfg, app.state.store, httpx.MockTransport(mock_live)
    )
    la = client.post(
        f"/api/v1/sessions/{lsid}/attempts",
        headers=hdr("a"),
        json={"mode": "live", "passage_version_id": lpid, "revision": 3},
    ).json()
    la = client.post(
        f"/api/v1/turns/{la['turn']['id']}/confirm",
        headers=hdr("a"),
        json={"mode": "live", "text": "training accuracy", "revision": la["revision"]},
    ).json()
    # Timeout during Judge preserves both turns
    la_fail = client.post(
        f"/api/v1/turns/{la['turns'][1]['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "live",
            "text": "still training accuracy",
            "revision": la["revision"],
        },
    ).json()
    assert la_fail["state"] == "assessment_failed" and len(la_fail["turns"]) == 2
    # Retry succeeds and reconciles Prism
    la_ok = client.post(
        f"/api/v1/attempts/{la_fail['id']}/retry",
        headers=hdr("a"),
        json={"mode": "live", "revision": la_fail["revision"]},
    ).json()
    assert la_ok["state"] == "provisional_review"
    assert la_ok["verdict"]["prism_status"] == "ok"

    # Delete wipes all M2 tables while preserving reservations
    res_before = db.execute(
        "select count(*) from pramaan_control.reservations"
    ).fetchone()[0]
    rev_del = client.get(f"/api/v1/sessions/{lsid}?mode=live", headers=hdr("a")).json()[
        "revision"
    ]
    assert (
        client.delete(
            f"/api/v1/sessions/{lsid}?mode=live&revision={rev_del}", headers=hdr("a")
        ).status_code
        == 204
    )
    assert (
        db.execute(
            "select count(*) from pramaan_dev.verdicts where session_id=%s", (lsid,)
        ).fetchone()[0]
        == 0
    )
    assert (
        db.execute(
            "select count(*) from pramaan_dev.objections where session_id=%s", (lsid,)
        ).fetchone()[0]
        == 0
    )
    assert (
        db.execute(
            "select count(*) from pramaan_dev.operations where session_id=%s and response is not null",
            (lsid,),
        ).fetchone()[0]
        == 0
    )
    assert (
        db.execute("select count(*) from pramaan_control.reservations").fetchone()[0]
        == res_before
    )


def test_m3_interview_transfer_english_retry_and_progression(cluster):
    _db, cfg, _prod = cluster
    app = create_app(cfg)
    app.state.auth.verify = {"a": A, "b": B}.__getitem__
    client = TestClient(app)

    def hdr(tok, key=None):
        return {
            "Authorization": "Bearer " + tok,
            "Idempotency-Key": str(key or uuid4()),
        }

    # 1. MindCourt defense scoring 0/2 on application -> Needs practice + InterviewMitra task
    sess = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "M3 loop", "mode": "simulated"},
    ).json()
    sid = sess["id"]
    src = client.post(
        f"/api/v1/sessions/{sid}/sources",
        headers=hdr("a"),
        json={"mode": "simulated", "text": PASSAGE_TEXT, "revision": 1},
    ).json()
    ver = client.post(
        f"/api/v1/sources/{src['id']}/verify",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "topic": "Model evaluation",
            "selected_text": PASSAGE_TEXT,
            "revision": 2,
        },
    ).json()
    pid = ver["passage"]["id"]
    cid = ver["concept_id"]

    d1 = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={"mode": "simulated", "passage_version_id": pid, "revision": 3},
    ).json()
    d1 = client.post(
        f"/api/v1/turns/{d1['turn']['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I will check training accuracy again.",
            "revision": d1["revision"],
        },
    ).json()
    d1 = client.post(
        f"/api/v1/turns/{d1['turns'][1]['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Still training accuracy.",
            "revision": d1["revision"],
        },
    ).json()
    acc1 = client.post(
        f"/api/v1/verdicts/{d1['verdict']['id']}/accept",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": d1["verdict"]["verdict_revision"],
            "attempt_revision": d1["revision"],
        },
    ).json()
    assert acc1["verdict"]["status_after"] == "Needs practice"

    prof1 = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    rec = prof1["recommended_task"]
    assert rec is not None and rec["destination_module"] == "interview"
    assert rec["purpose"] == "gap" and rec["skill_id"] == "unseen-data"

    # 2. Launch InterviewMitra transfer (spam filter) from recommended task
    srev = client.get(
        f"/api/v1/sessions/{sid}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    iv = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "passage_version_id": pid,
            "revision": srev,
            "module": "interview",
            "attempt_kind": "interview",
            "target_role": "Machine learning engineer",
            "task_id": rec["id"],
            "skill_id": rec["skill_id"],
            "target_dimension": rec["dimension"],
        },
    ).json()
    assert iv["why_question"] is not None
    assert "spam" in iv["turn"]["question"].lower()

    iv = client.post(
        f"/api/v1/turns/{iv['turn']['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Use unseen separately labeled emails never used in training.",
            "revision": iv["revision"],
        },
    ).json()
    iv = client.post(
        f"/api/v1/turns/{iv['turns'][1]['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Because independent unseen emails show generalization instead of overfitting.",
            "revision": iv["revision"],
        },
    ).json()
    # Pending interview cannot change status yet!
    prof_pending = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    app_target = next(
        t
        for t in prof_pending["targets"]
        if t["skill_id"] == "unseen-data" and t["dimension"] == "application"
    )
    assert app_target["current_status"] == "Needs practice"

    # Accept 0 -> 2 => Improving first (NOT Demonstrated!) (R4)
    iv_acc = client.post(
        f"/api/v1/verdicts/{iv['verdict']['id']}/accept",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": iv["verdict"]["verdict_revision"],
            "attempt_revision": iv["revision"],
        },
    ).json()
    assert iv_acc["verdict"]["status_after"] == "Improving"

    # 3. English retry updates communication feedback ONLY (A6)
    srev2 = client.get(
        f"/api/v1/sessions/{sid}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    en = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "passage_version_id": pid,
            "revision": srev2,
            "module": "interview",
            "attempt_kind": "english_retry",
            "retry_parent_attempt_id": iv_acc["id"],
        },
    ).json()
    en = client.post(
        f"/api/v1/turns/{en['turn']['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "I test my spam filter on fresh unseen emails to detect overfitting.",
            "revision": en["revision"],
        },
    ).json()
    en_acc = client.post(
        f"/api/v1/verdicts/{en['verdict']['id']}/accept",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": en["verdict"]["verdict_revision"],
            "attempt_revision": en["revision"],
        },
    ).json()
    assert en_acc["verdict"]["is_english_retry"] is True
    prof_en = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert len(prof_en["english_retries"]) == 1
    app_after_en = next(
        t
        for t in prof_en["targets"]
        if t["skill_id"] == "unseen-data" and t["dimension"] == "application"
    )
    assert app_after_en["current_status"] == "Improving"
    first, second = app_after_en["history"]
    assert first["learner_words"] == acc1["verdict"]["learner_words"]
    assert second["learner_words"] == iv_acc["verdict"]["learner_words"]
    evidence = next(
        d for d in iv_acc["verdict"]["dimensions"] if d["dimension"] == "application"
    )
    assert second["passage_ref"] == evidence["passage_ref"]
    assert second["passage_excerpt"] == evidence["passage_excerpt"]

    # 4. Independent check (crop disease classifier) -> Demonstrated (R4), no prior answer shown
    check_task = prof_en["recommended_task"]
    assert check_task is not None and check_task["purpose"] == "independent_check"
    srev3 = client.get(
        f"/api/v1/sessions/{sid}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    # Old, waiting and mismatched tasks cannot dispatch a new question.
    waiting = next(t for t in prof_en["tasks"] if t["state"] == "waiting")
    for task, kind in (
        (rec, "interview"),
        (waiting, "independent_check"),
        (check_task, "interview"),
    ):
        rejected = client.post(
            f"/api/v1/sessions/{sid}/attempts",
            headers=hdr("a"),
            json={
                "mode": "simulated",
                "passage_version_id": pid,
                "revision": srev3,
                "module": "interview",
                "attempt_kind": kind,
                "task_id": task["id"],
            },
        )
        assert rejected.status_code == 409
    ind = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "passage_version_id": pid,
            "revision": srev3,
            "module": "interview",
            "attempt_kind": "independent_check",
            "task_id": check_task["id"],
            "target_role": "ML engineer",
        },
    ).json()
    assert ind["why_question"] is None and ind["prior_answer_shown"] is False
    assert "crop disease" in ind["turn"]["question"].lower()
    ind = client.post(
        f"/api/v1/turns/{ind['turn']['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Collect separately labeled unseen leaf images outside training.",
            "revision": ind["revision"],
        },
    ).json()
    ind = client.post(
        f"/api/v1/turns/{ind['turns'][1]['id']}/confirm",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "text": "Independent unseen images measure real generalization without memorization.",
            "revision": ind["revision"],
        },
    ).json()
    ind_acc = client.post(
        f"/api/v1/verdicts/{ind['verdict']['id']}/accept",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": ind["verdict"]["verdict_revision"],
            "attempt_revision": ind["revision"],
        },
    ).json()
    assert ind_acc["verdict"]["status_after"] == "Demonstrated"

    # Concept profile endpoint owner isolation
    cd = client.get(f"/api/v1/profile/concepts/{cid}?mode=simulated", headers=hdr("a"))
    assert cd.status_code == 200
    assert (
        client.get(
            f"/api/v1/profile/concepts/{cid}?mode=simulated", headers=hdr("b")
        ).status_code
        == 404
    )

    # 5. Withdraw final Demonstrated verdict -> recomputes back to Improving (R4)
    client.post(
        f"/api/v1/verdicts/{ind_acc['verdict']['id']}/object",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "verdict_revision": ind_acc["verdict"]["verdict_revision"],
            "attempt_revision": ind_acc["revision"],
            "reason": "Notes do not cover this lighting edge case.",
        },
    )
    prof_rev = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    app_rev = next(
        t
        for t in prof_rev["targets"]
        if t["skill_id"] == "unseen-data" and t["dimension"] == "application"
    )
    assert app_rev["current_status"] == "Improving"


def test_two_gaps_from_same_notes_and_focused_court_return(cluster):
    _, cfg, _ = cluster
    app = create_app(cfg)
    app.state.auth.verify = lambda token: B
    client = TestClient(app)
    headers = {"Authorization": "Bearer b"}
    notes = PASSAGE_TEXT + (
        " Use validation data to tune model choices. Repeated tuning on the final "
        "test set makes its estimate optimistic."
    )

    def post(path, **body):
        response = client.post(
            "/api/v1/" + path,
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={"mode": "simulated", **body},
        )
        assert response.is_success, response.status_code
        return response.json()

    def start(task=None):
        revision = client.get(
            f"/api/v1/sessions/{sid}?mode=simulated", headers=headers
        ).json()["revision"]
        return post(
            f"sessions/{sid}/attempts",
            revision=revision,
            passage_version_id=pid,
            module=task["destination_module"] if task else "mindcourt",
            attempt_kind="interview"
            if task and task["destination_module"] == "interview"
            else "defense",
            task_id=task["id"] if task else None,
        )

    def accept_weak(attempt, answer):
        for _ in range(2):
            attempt = post(
                f"turns/{attempt['turn']['id']}/confirm",
                revision=attempt["revision"],
                text=answer,
            )
        verdict = attempt["verdict"]
        post(
            f"verdicts/{verdict['id']}/accept",
            verdict_revision=verdict["verdict_revision"],
            attempt_revision=attempt["revision"],
        )
        profile = client.get("/api/v1/profile?mode=simulated", headers=headers).json()
        return next(
            t
            for t in profile["tasks"]
            if t["verdict_id"] == verdict["id"] and t["dimension"] == "application"
        )

    for skill, answer, keyword in (
        ("unseen-data", "I will check training accuracy again.", "spam filter"),
        (
            "test-leakage",
            "I would tune the model on the final test set after every change.",
            "recommendation models",
        ),
    ):
        sid = post("sessions", title=skill)["id"]
        source = post(f"sessions/{sid}/sources", text=notes, revision=1)
        pid = post(
            f"sources/{source['id']}/verify",
            topic="Model evaluation",
            selected_text=notes,
            revision=2,
        )["passage"]["id"]
        initial = start()
        gap = accept_weak(initial, answer)
        assert gap["skill_id"] == skill
        interview = start(gap)
        assert keyword in interview["turn"]["question"]
        task = accept_weak(interview, answer)
        assert task["destination_module"] == "mindcourt"
        court = start(task)
        assert court["turn"]["question"] != initial["turn"]["question"]
        assert court["why_question"]["source_answer"] == answer
        assert court["target_dimension"] == task["dimension"]
        assert court["skill_id"] == skill


def test_m4_voice_consent_playback_transcribe_and_delete(cluster):
    import base64

    from app.providers.voice import _synthetic_wav_base64

    db, cfg, _prod = cluster
    app = create_app(cfg)
    app.state.auth.verify = {"a": A, "b": B}.__getitem__
    client = TestClient(app)

    def hdr(tok, key=None):
        return {
            "Authorization": "Bearer " + tok,
            "Idempotency-Key": str(key or uuid4()),
        }

    acc = client.get("/api/v1/access", headers=hdr("a")).json()
    assert acc["voice_tts_ready"] is True and acc["voice_stt_ready"] is True

    sess = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "M4 Voice", "mode": "simulated"},
    ).json()
    sid = sess["id"]
    src = client.post(
        f"/api/v1/sessions/{sid}/sources",
        headers=hdr("a"),
        json={"mode": "simulated", "text": PASSAGE_TEXT, "revision": 1},
    ).json()
    ver = client.post(
        f"/api/v1/sources/{src['id']}/verify",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "topic": "Model evaluation",
            "selected_text": PASSAGE_TEXT,
            "revision": 2,
        },
    ).json()
    att = client.post(
        f"/api/v1/sessions/{sid}/attempts",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "passage_version_id": ver["passage"]["id"],
            "revision": 3,
        },
    ).json()
    tid = att["turn"]["id"]
    wav_b64 = _synthetic_wav_base64("prosecutor")

    # No consent -> 403
    no_consent = client.post(
        f"/api/v1/turns/{tid}/transcribe",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "audio_base64": wav_b64,
            "mime_type": "audio/wav",
            "duration_ms": 450,
            "language_code": "te-IN",
        },
    )
    assert no_consent.status_code == 403

    # Wrong owner -> 404
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/consent",
            headers=hdr("b"),
            json={"mode": "simulated", "granted": True, "revision": 4},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/turns/{tid}/speech",
            headers=hdr("b"),
            json={"mode": "simulated", "language_code": "en-IN"},
        ).status_code
        == 404
    )

    # Grant consent (idempotent replay + stale rejection)
    ws_rev = client.get(
        f"/api/v1/sessions/{sid}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    ck = uuid4()
    c1 = client.post(
        f"/api/v1/sessions/{sid}/consent",
        headers=hdr("a", ck),
        json={"mode": "simulated", "granted": True, "revision": ws_rev},
    )
    assert c1.status_code == 200 and c1.json()["voice_consent_granted"] is True
    c2 = client.post(
        f"/api/v1/sessions/{sid}/consent",
        headers=hdr("a", ck),
        json={"mode": "simulated", "granted": True, "revision": ws_rev},
    )
    assert c2.status_code == 200 and c2.json() == c1.json()
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/consent",
            headers=hdr("a"),
            json={"mode": "simulated", "granted": True, "revision": ws_rev},
        ).status_code
        == 409
    )

    # Simulated TTS returns playable WAV
    sp = client.post(
        f"/api/v1/turns/{tid}/speech",
        headers=hdr("a"),
        json={"mode": "simulated", "language_code": "en-IN"},
    )
    assert sp.status_code == 200 and sp.json()["simulated"] is True
    assert len(base64.b64decode(sp.json()["audio_base64"])) > 100

    # Transcribe returns editable codemix draft, stores no raw audio, leaves profile empty
    tk = uuid4()
    st = client.post(
        f"/api/v1/turns/{tid}/transcribe",
        headers=hdr("a", tk),
        json={
            "mode": "simulated",
            "audio_base64": wav_b64,
            "mime_type": "audio/wav",
            "duration_ms": 450,
            "language_code": "te-IN",
        },
    )
    assert st.status_code == 200 and "overfitting" in st.json()["transcript"].lower()
    # Repeated voice Idempotency-Key returns 409 (no cached audio replay)
    assert (
        client.post(
            f"/api/v1/turns/{tid}/transcribe",
            headers=hdr("a", tk),
            json={
                "mode": "simulated",
                "audio_base64": wav_b64,
                "mime_type": "audio/wav",
                "duration_ms": 450,
                "language_code": "te-IN",
            },
        ).status_code
        == 409
    )
    ops_dump = db.execute(
        "select coalesce(response::text,'') from pramaan_dev.operations where session_id=%s",
        (sid,),
    ).fetchall()
    for row in ops_dump:
        assert wav_b64[:40] not in row[0]
    prof = client.get("/api/v1/profile?mode=simulated", headers=hdr("a")).json()
    assert not any(e["session_id"] == sid for e in prof["entries"])
    assert not any(t["session_id"] == sid for t in prof["tasks"])

    # Withdraw consent -> transcribe blocked again with 403
    w_rev = c1.json()["session_revision"]
    wc = client.post(
        f"/api/v1/sessions/{sid}/consent",
        headers=hdr("a"),
        json={"mode": "simulated", "granted": False, "revision": w_rev},
    )
    assert wc.status_code == 200 and wc.json()["voice_consent_granted"] is False
    assert (
        client.post(
            f"/api/v1/turns/{tid}/transcribe",
            headers=hdr("a"),
            json={
                "mode": "simulated",
                "audio_base64": wav_b64,
                "mime_type": "audio/wav",
                "duration_ms": 450,
                "language_code": "te-IN",
            },
        ).status_code
        == 403
    )

    # Delete cleans up cleanly
    del_rev = wc.json()["session_revision"]
    assert (
        client.delete(
            f"/api/v1/sessions/{sid}?mode=simulated&revision={del_rev}",
            headers=hdr("a"),
        ).status_code
        == 204
    )


def test_m5_document_upload_poll_paste_recovery_r7_delete_and_privacy(cluster):
    import base64
    from io import BytesIO

    from app.domain.contracts import SourceBlockView
    from app.providers.document import DocumentProvider, PollOutcome
    from PIL import Image

    db, cfg, _prod = cluster
    app = create_app(cfg)
    app.state.auth.verify = {"a": A, "b": B}.__getitem__
    client = TestClient(app)

    def hdr(tok, key=None):
        return {
            "Authorization": "Bearer " + tok,
            "Idempotency-Key": str(key or uuid4()),
        }

    def make_pdf_b64() -> str:
        img = Image.new("RGB", (200, 120), "white")
        buf = BytesIO()
        img.save(buf, format="PDF")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def make_png_b64() -> str:
        img = Image.new("RGB", (200, 120), "white")
        buf = BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    acc = client.get("/api/v1/access", headers=hdr("a")).json()
    assert acc["document_ready"] is True

    # 1. PDF upload -> poll -> block ref verified; provider_job_id never exposed
    s1 = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "M5 PDF", "mode": "simulated"},
    ).json()
    sid1 = s1["id"]
    up = client.post(
        f"/api/v1/sessions/{sid1}/sources/upload",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "source_type": "pdf",
            "label": "ML notes PDF",
            "filename": "lecture.pdf",
            "mime_type": "application/pdf",
            "file_base64": make_pdf_b64(),
            "revision": 1,
        },
    )
    assert up.status_code == 200 and up.json()["state"] == "pending"
    assert "provider_job_id" not in json.dumps(up.json())
    src_id = up.json()["id"]

    # Wrong owner cannot poll
    assert (
        client.post(
            f"/api/v1/sources/{src_id}/poll?mode=simulated", headers=hdr("b")
        ).status_code
        == 404
    )

    polled = client.post(
        f"/api/v1/sources/{src_id}/poll?mode=simulated", headers=hdr("a")
    ).json()
    assert polled["state"] == "ready"
    assert polled["blocks"][0]["ref_code"] == "doc-p1-b1"
    # Repeated poll is idempotent
    polled2 = client.post(
        f"/api/v1/sources/{src_id}/poll?mode=simulated", headers=hdr("a")
    ).json()
    assert polled2 == polled

    # Cannot attribute altered pasted text to an unverified PDF page block
    s1_rev = client.get(
        f"/api/v1/sessions/{sid1}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    bad_ver = client.post(
        f"/api/v1/sources/{src_id}/verify",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "topic": "Model evaluation",
            "selected_text": "Totally unrelated pasted text.",
            "block_ref": "doc-p1-b1",
            "revision": s1_rev,
        },
    )
    assert bad_ver.status_code == 422

    ok_ver = client.post(
        f"/api/v1/sources/{src_id}/verify",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "topic": "Model evaluation",
            "selected_text": polled["blocks"][0]["text"],
            "block_ref": "doc-p1-b1",
            "revision": s1_rev,
        },
    )
    assert ok_ver.status_code == 200
    assert ok_ver.json()["passage"]["ref_code"] == "doc-p1-b1"

    # 2. Failed scan recovers cleanly via Paste notes
    s2 = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "M5 BadScan", "mode": "simulated"},
    ).json()
    sid2 = s2["id"]
    up_bad = client.post(
        f"/api/v1/sessions/{sid2}/sources/upload",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "source_type": "image",
            "label": "Blurry photo",
            "filename": "badscan.png",
            "mime_type": "image/png",
            "file_base64": make_png_b64(),
            "revision": 1,
        },
    ).json()
    bad_poll = client.post(
        f"/api/v1/sources/{up_bad['id']}/poll?mode=simulated", headers=hdr("a")
    ).json()
    assert bad_poll["state"] == "failed"

    s2_rev = client.get(
        f"/api/v1/sessions/{sid2}?mode=simulated", headers=hdr("a")
    ).json()["revision"]
    pasted = client.post(
        f"/api/v1/sessions/{sid2}/sources",
        headers=hdr("a"),
        json={
            "mode": "simulated",
            "label": "Recovered paste",
            "text": PASSAGE_TEXT,
            "revision": s2_rev,
        },
    )
    assert pasted.status_code == 200 and pasted.json()["source_type"] == "paste"

    # 3. R7: Delete mid-extraction prevents late poll result from restoring session
    s3 = client.post(
        "/api/v1/sessions",
        headers=hdr("a"),
        json={"title": "M5 R7 Live", "mode": "live"},
    ).json()
    sid3 = s3["id"]
    job_id = str(uuid4())
    res_before = db.execute(
        "select count(*) from pramaan_control.reservations"
    ).fetchone()[0]

    def mock_doc(req: httpx.Request):
        if req.url.path == "/doc-ai/v1/job/parse":
            return httpx.Response(200, json={"job_id": job_id, "usage": {"pages": 1}})
        return httpx.Response(200, json={"status": "processing"})

    orig_doc = app.state.document
    app.state.document = DocumentProvider(
        cfg, app.state.store, httpx.MockTransport(mock_doc)
    )
    try:
        up_live = client.post(
            f"/api/v1/sessions/{sid3}/sources/upload",
            headers=hdr("a"),
            json={
                "mode": "live",
                "source_type": "pdf",
                "label": "Pending PDF",
                "filename": "pending.pdf",
                "mime_type": "application/pdf",
                "file_base64": make_pdf_b64(),
                "revision": 1,
            },
        )
        assert up_live.status_code == 200 and up_live.json()["state"] == "pending"
        live_src_id = up_live.json()["id"]

        s3_rev = client.get(
            f"/api/v1/sessions/{sid3}?mode=live", headers=hdr("a")
        ).json()["revision"]
        assert (
            client.delete(
                f"/api/v1/sessions/{sid3}?mode=live&revision={s3_rev}",
                headers=hdr("a"),
            ).status_code
            == 204
        )

        # Late result arrives after delete -> discarded (returns None), session stays absent, reservation kept
        late = app.state.store.finalize_source_poll(
            A,
            source_id=live_src_id,
            session_id=sid3,
            mode="live",
            expected_job_id=job_id,
            outcome=PollOutcome(
                state="ready",
                blocks=[
                    SourceBlockView(
                        ref_code="doc-p1-b1",
                        page_num=1,
                        block_id="b1",
                        location="PDF · Page 1 · Block 1",
                        text=PASSAGE_TEXT,
                    )
                ],
                page_count=1,
                partial=False,
            ),
        )
        assert late is None
        assert (
            client.get(
                f"/api/v1/sessions/{sid3}/workspace?mode=live", headers=hdr("a")
            ).status_code
            == 404
        )
        # Unrelated session s1 still exists; credit ledger preserved
        assert (
            client.get(
                f"/api/v1/sessions/{sid1}?mode=simulated", headers=hdr("a")
            ).status_code
            == 200
        )
        assert (
            db.execute("select count(*) from pramaan_control.reservations").fetchone()[
                0
            ]
            == res_before + 1
        )
    finally:
        app.state.document = orig_doc
