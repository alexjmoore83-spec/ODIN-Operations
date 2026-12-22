#!/usr/bin/env python3
"""
Live-HTTP security regression for the REST API. Starts uvicorn on 127.0.0.1 against a DISPOSABLE database
(never a project database) with synthetic users, issues real HTTP requests, and reports pass/fail booleans.
No credential is printed; nothing is sent off-host.

    python3 scripts/live_api_security_check.py [--port 8765] [--json-out /tmp/live_api_check.json]
"""
from __future__ import annotations

import argparse, json, os, secrets, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def http(method, url, headers=None, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--json-out", default=None)
    a = ap.parse_args()

    run = Path(tempfile.mkdtemp(prefix="odin_live_api_"))
    data = run / "data"
    data.mkdir()
    db = data / "api_check.db"
    admin_pw, scoped_pw = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    from app.auth.password import hash_password

    env = dict(os.environ)
    env.update({
        "DATABASE_URL": f"sqlite:///{db}", "ODIN_TEST_DATABASE_URL": f"sqlite:///{db}", "DATA_DIR": str(data),
        "ARCHIVES_DIR": str(data / "archives"), "CASES_DIR": str(data / "cases"), "EXPORTS_DIR": str(data / "exports"),
        "APP_ENV": "development", "ODIN_TESTING": "1", "AI_PROVIDER": "mock", "AI_ROUTING_MODE": "specific",
        "AI_ACTIVE_PROVIDER": "mock", "COLLECTION_KILL_SWITCH": "true", "ODIN_ALLOW_EXTERNAL_CREDENTIAL_DISCOVERY": "false",
        "AUTH_ENABLED": "true", "AUTH_SECRET_KEY": secrets.token_hex(32),
        "AUTH_ADMIN_USERNAME": "live_admin", "AUTH_ADMIN_PASSWORD_HASH": hash_password(admin_pw),
        "AUTH_ANALYST1_USERNAME": "live_scoped", "AUTH_ANALYST1_PASSWORD_HASH": hash_password(scoped_pw),
        "AUTH_ANALYST1_INVESTIGATIONS": "2", "API_CORS_ORIGINS": "http://127.0.0.1:8501",
        "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "", "OPENAI_COMPAT_API_KEY": "", "NVIDIA_API_KEY": "", "OLLAMA_CLOUD_API_KEY": "",
    })
    # Build the synthetic fixture database exactly as the test-suite does (refuses non-temp targets).
    subprocess.run([sys.executable, "-W", "ignore", "-c",
                    "from tests.fixtures.build_fixture_db import build_fixture_database as b; b()"],
                   cwd=str(ROOT), env=env, check=True, capture_output=True)
    base = f"http://127.0.0.1:{a.port}"
    log = open(run / "uvicorn.log", "wb")
    srv = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "uvicorn", "app.api_app:api_app", "--host", "127.0.0.1",
                            "--port", str(a.port), "--log-level", "warning"], cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
    results: dict[str, bool] = {}
    try:
        for _ in range(60):
            try:
                if http("GET", base + "/api/health")[0] == 200: break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("server did not start")

        def chk(name, cond): results[name] = bool(cond)

        s, h, b = http("GET", base + "/api/health"); chk("health 200 minimal body", s == 200 and json.loads(b) == {"status": "healthy"})
        s, _, b = http("GET", base + "/api/ready"); chk("ready 200 and leaks no filesystem path", s == 200 and str(data) not in b and str(ROOT) not in b)
        for p in ("/docs", "/openapi.json", "/redoc"):
            chk(f"{p} not exposed", http("GET", base + p)[0] == 404)
        for p in ("/api/documents", "/api/narratives", "/api/themes", "/api/network", "/api/coordination", "/api/propagation", "/api/evidence/EVID-000001"):
            chk(f"unauthenticated {p} -> 401", http("GET", base + p)[0] == 401)
        chk("unauthenticated POST /api/ai/query -> 401", http("POST", base + "/api/ai/query", body={"question": "x"})[0] == 401)
        chk("unauthenticated POST /api/reports/analyst -> 401", http("POST", base + "/api/reports/analyst", body={"investigation_id": 1})[0] == 401)
        chk("bad login -> 401", http("POST", base + "/api/auth/login", body={"username": "live_admin", "password": "wrong-wrong-wrong"})[0] == 401)
        chk("forged bearer -> 401", http("GET", base + "/api/documents", headers={"Authorization": "Bearer aaaa.bbbb.cccc"})[0] == 401)
        chk("malformed Authorization header -> 401", http("GET", base + "/api/documents", headers={"Authorization": "Token abc"})[0] == 401)
        chk("query-param token ignored", http("GET", base + "/api/documents?token=abc&access_token=abc")[0] == 401)

        s, _, b = http("POST", base + "/api/auth/login", body={"username": "live_admin", "password": admin_pw})
        adm = json.loads(b).get("access_token") or json.loads(b).get("token") if s == 200 else None
        s2, _, b2 = http("POST", base + "/api/auth/login", body={"username": "live_scoped", "password": scoped_pw})
        sco = json.loads(b2).get("access_token") or json.loads(b2).get("token") if s2 == 200 else None
        chk("admin login ok", bool(adm)); chk("scoped login ok", bool(sco))
        A, S = {"Authorization": f"Bearer {adm}"}, {"Authorization": f"Bearer {sco}"}

        for who, hdr in (("admin", A), ("scoped", S)):
            chk(f"{who} GET /api/documents -> 200", http("GET", base + "/api/documents?limit=5", headers=hdr)[0] == 200)
        chk("scoped analyst denied other case report (403)", http("POST", base + "/api/reports/analyst", headers=S, body={"investigation_id": 3})[0] == 403)
        chk("scoped analyst denied nonexistent case the same way (no oracle)", http("POST", base + "/api/reports/analyst", headers=S, body={"investigation_id": 999999})[0] == 403)
        chk("scoped analyst own-case report 200", http("POST", base + "/api/reports/analyst", headers=S, body={"investigation_id": 2})[0] == 200)
        chk("admin other-case report 200", http("POST", base + "/api/reports/analyst", headers=A, body={"investigation_id": 3})[0] == 200)
        chk("admin missing case 404", http("POST", base + "/api/reports/analyst", headers=A, body={"investigation_id": 999999})[0] == 404)
        chk("scoped AI query on other case -> 403", http("POST", base + "/api/ai/query", headers=S, body={"question": "Summarize", "investigation_id": 3})[0] == 403)

        # cross-case isolation on the catalog, measured over real HTTP
        from urllib.parse import quote
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app.database.models import Document
        from app.investigations.scoping import get_investigation_document_ids
        sess = sessionmaker(bind=create_engine(f"sqlite:///{db}"))()
        others = (get_investigation_document_ids(sess, 1) | get_investigation_document_ids(sess, 3)) - get_investigation_document_ids(sess, 2)
        own = get_investigation_document_ids(sess, 2)
        victim = sess.query(Document).filter(Document.id.in_(others)).first()
        mine = sess.query(Document).filter(Document.id.in_(own)).first()
        v_id, v_author, m_id, m_author = victim.id, victim.author, mine.id, mine.author
        sess.close()
        def ids(hdr, author):
            return {d["id"] for d in json.loads(http("GET", base + f"/api/documents?limit=500&author={quote(author)}", headers=hdr)[2])}
        chk("scoped analyst cannot fetch another case's document by its author", v_id not in ids(S, v_author))
        chk("admin CAN fetch that same document (visibility is role-based, not broken)", v_id in ids(A, v_author))
        chk("scoped analyst CAN fetch their own case's document", m_id in ids(S, m_author))
        full = {d["id"] for d in json.loads(http("GET", base + "/api/documents?limit=500", headers=S)[2])}
        chk("scoped catalog page contains no other-case document", not (full & others))

        # evidence object-level access
        s, _, _ = http("GET", base + "/api/evidence/EVID-000001", headers=S)
        chk("scoped analyst cannot read case-1 evidence (404, no oracle)", s == 404)
        chk("admin can read case-1 evidence", http("GET", base + "/api/evidence/EVID-000001", headers=A)[0] == 200)

        # CORS
        s, h, _ = http("GET", base + "/api/health", headers={"Origin": "https://evil.example"})
        chk("CORS: foreign origin not allowed", "access-control-allow-origin" not in {k.lower() for k in h})
        s, h, _ = http("GET", base + "/api/health", headers={"Origin": "http://127.0.0.1:8501"})
        chk("CORS: configured origin allowed", {k.lower(): v for k, v in h.items()}.get("access-control-allow-origin") == "http://127.0.0.1:8501")
        s, h, _ = http("OPTIONS", base + "/api/documents", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
        chk("CORS preflight: foreign origin refused", "access-control-allow-origin" not in {k.lower() for k in h})

        # size / abuse
        s, _, _ = http("POST", base + "/api/ai/query", headers=A, body={"question": "x" * 200000})
        chk("oversize body rejected (413/422)", s in (413, 422))
        s, _, _ = http("GET", base + "/api/documents?limit=-5", headers=A)
        chk("invalid limit rejected (422)", s == 422)
        s, _, b = http("GET", base + "/api/evidence/" + "A" * 200, headers=A)
        chk("overlong evidence id rejected cleanly", s in (404, 422) and "Traceback" not in b)
        s, _, b = http("GET", base + "/api/documents?author=%27%3B%20DROP%20TABLE%20documents%3B--", headers=A)
        chk("SQL metacharacters handled (200, no error text)", s == 200 and "sqlite" not in b.lower() and "Traceback" not in b)

        # error hygiene
        for p in ("/api/nope", "/api/documents/abc"):
            s, _, b = http("GET", base + p, headers=A)
            chk(f"{p} clean error", s in (404, 405, 422) and "Traceback" not in b and "sqlite" not in b.lower() and str(db) not in b)

        # logout invalidates the token
        chk("logout 200", http("POST", base + "/api/auth/logout", headers=S)[0] == 200)
        chk("token unusable after logout", http("GET", base + "/api/documents", headers=S)[0] == 401)
        chk("admin token still valid (sessions independent)", http("GET", base + "/api/documents?limit=1", headers=A)[0] == 200)

        # lockout (3rd party account): repeated bad logins for one account
        codes = [http("POST", base + "/api/auth/login", body={"username": "live_scoped", "password": "bad-" + str(i)})[0] for i in range(7)]
        chk("repeated bad logins never succeed", all(c in (401, 429) for c in codes))
        chk("locked account refuses even the right passphrase", http("POST", base + "/api/auth/login", body={"username": "live_scoped", "password": scoped_pw})[0] in (401, 429))

        log.flush()
        server_log = (run / "uvicorn.log").read_text(errors="replace")
        chk("no tracebacks in server log", "Traceback" not in server_log)
        chk("no secrets in server log", not any(x in server_log for x in (admin_pw, scoped_pw, adm or "~", sco or "~")))
    finally:
        srv.terminate()
        try: srv.wait(timeout=10)
        except Exception: srv.kill()
        log.close()
        shutil.rmtree(run, ignore_errors=True)

    failed = [k for k, v in results.items() if not v]
    for k, v in results.items(): print(f"  [{'PASS' if v else 'FAIL'}] {k}")
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if a.json_out: Path(a.json_out).write_text(json.dumps(results, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
