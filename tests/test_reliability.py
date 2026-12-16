import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import Principal, get_principal
from backend.config import Settings, get_settings
from backend.jobs import JobManager
from backend.main import app
from backend.persistence import Database, validate_id
from backend.providers import MockProvider, ProviderError
from backend.rag import LocalRagIndex
from backend.api import citations_from_findings


def settings_for(tmp_path, **extra):
    return Settings(app_env="test", due_diligence_provider="mock", local_embedding_provider="local-hashing",
        local_storage_dir=tmp_path/"uploads", session_store=tmp_path/"sessions.json", rag_storage_dir=tmp_path/"rag", **extra)


@pytest.mark.parametrize("value", ["../escape", "/absolute", "C:\\escape", "a/b", "..", ""])
def test_session_ids_cannot_escape_or_alias(value):
    with pytest.raises(ValueError):
        validate_id(value)


def test_transactions_preserve_concurrent_updates(tmp_path):
    database = Database(tmp_path/"state.sqlite3")
    def append(value):
        database.update("case", lambda state: state["uploaded_files"].append(value))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(append, range(32)))
    assert sorted(Database(tmp_path/"state.sqlite3").session("case")["uploaded_files"]) == list(range(32))


def test_unknown_source_and_invented_quote_rejected(tmp_path):
    provider = MockProvider(settings_for(tmp_path))
    documents = [{"file_name": "terms.pdf", "source_path": "private/terms.pdf", "text": "Termination on change of control.", "page": 5, "chunk_id": "chunk-5"}]
    finding = {"finding": "Review termination", "category": "Legal", "severity": "High", "recommendation": "Request waiver", "source_file": "terms.pdf", "text_snippet": "Termination on change of control."}
    for mutation in ({"source_file": None}, {"source_file": "invented.pdf"}, {"text_snippet": "Nonexistent quote"}, {"severity": "Extreme"}):
        with pytest.raises(ProviderError):
            provider._normalize_finding({**finding, **mutation}, documents)
    verified = provider._normalize_finding(finding, documents)
    citations = citations_from_findings([verified], documents)
    assert citations[0]["page"] == 5
    assert citations[0]["chunk_id"] == "chunk-5"
    assert citations[0]["source_path"] == "terms.pdf"


def test_changed_content_invalidates_index_and_runtime_cache_not_persisted(tmp_path):
    rag = LocalRagIndex(settings_for(tmp_path))
    rag.index_documents("case", [{"file_name": "facts.txt", "source_path": "same", "text": "Revenue is ten million"}])
    rag.query("case", "revenue")
    rag.index_documents("case", [{"file_name": "facts.txt", "source_path": "same", "text": "Revenue is twenty million"}])
    assert rag.status("case")["documents"] == 1
    assert "twenty" in rag.query("case", "revenue")[0]["text"]
    payload = json.loads(rag.index_path_for("case").read_text())
    assert not any(key.startswith("_") for chunk in payload["chunks"] for key in chunk)


def test_semantic_encoder_failure_never_persists_wrong_vector_space(tmp_path, monkeypatch):
    rag = LocalRagIndex(settings_for(tmp_path))
    class Broken:
        def encode(self, *args, **kwargs):
            raise RuntimeError("encoder unavailable")
    monkeypatch.setattr(rag, "_embedding_metadata", lambda: {"provider": "sentence-transformers", "model": "fixture", "dimensions": 384})
    monkeypatch.setattr(rag, "_semantic_model", lambda: Broken())
    with pytest.raises(ValueError, match="Semantic embedding failed"):
        rag.index_documents("case", [{"file_name": "facts.txt", "text": "revenue risk"}])
    assert not rag.index_path_for("case").exists()


@pytest.mark.asyncio
async def test_jobs_cancel_real_work_and_recover_queued_state(tmp_path):
    database = Database(tmp_path/"state.sqlite3")
    started = asyncio.Event()
    async def runner(session, payload):
        started.set()
        await asyncio.sleep(10)
        return {"status": "completed"}
    manager = JobManager(database, runner)
    job = manager.submit("case", {"focus": "revenue"}, "same")
    assert manager.submit("case", {"focus": "revenue"}, "same") == job
    with pytest.raises(ValueError):
        manager.submit("case", {"focus": "different"}, "same")
    await started.wait()
    assert manager.cancel_session("case") == 1
    await asyncio.gather(*list(manager.tasks.values()), return_exceptions=True)
    assert manager.get(job)["status"] == "cancelled"
    recovery_job = manager.submit("recovery", {"focus": "legal"})
    await manager.close()
    async def recovered(session, payload):
        return {"status": "completed", "focus": payload["focus"]}
    replacement = JobManager(Database(tmp_path/"state.sqlite3"), recovered)
    replacement.recover()
    result = await replacement.wait(recovery_job)
    assert result["focus"] == "legal"
    assert replacement.get(recovery_job)["status"] == "completed"
    await replacement.close()


def test_verified_principal_isolates_documents_and_http_directory_disabled(tmp_path):
    settings = settings_for(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_principal] = lambda: Principal("alice")
    try:
        with TestClient(app) as client:
            response = client.post("/api/upload", data={"session_id": "case"}, files={"files": ("memo.txt", b"Revenue risk", "text/plain")})
            assert response.status_code == 200
            app.dependency_overrides[get_principal] = lambda: Principal("bob")
            assert client.get("/api/document/case/memo.txt").status_code == 404
            assert client.post("/api/rag/index-local-directory", json={"session_id": "case", "directory": str(tmp_path)}).status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_local_auth_rejects_remote_clients_and_production(tmp_path):
    app.dependency_overrides[get_settings] = lambda: settings_for(tmp_path, auth_mode="local")
    try:
        with TestClient(app, client=("203.0.113.10", 1234)) as client:
            assert client.get("/api/session/case/documents").status_code == 403
        app.dependency_overrides[get_settings] = lambda: settings_for(tmp_path).model_copy(update={"app_env": "production"})
        with TestClient(app) as client:
            assert client.get("/api/session/case/documents").status_code == 403
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_job_cancelled_before_task_starts_is_terminal(tmp_path):
    async def runner(session, payload):
        pytest.fail("Cancelled job ran")

    manager = JobManager(Database(tmp_path / "jobs.sqlite3"), runner)
    job = manager.submit("case", {"focus": "risk"})
    assert manager.cancel_session("case") == 1
    with pytest.raises(ValueError, match="Analysis cancelled"):
        await manager.wait(job)
    assert manager.get(job)["status"] == "cancelled"
    assert manager.cancel_session("case") == 0


def test_index_retries_replace_then_clear_failed_source(tmp_path):
    rag = LocalRagIndex(settings_for(tmp_path))
    source = {"file_name": "report.txt", "source_path": "report"}
    for _ in range(2):
        result = rag.index_documents("case", [source])
        assert len(result["skipped"]) == 1
    result = rag.index_documents("case", [{**source, "text": "Recorded revenue"}])
    assert result["skipped"] == []
    assert result["total_documents"] == 1


def test_citations_with_identical_text_keep_distinct_page_coordinates():
    docs = [
        {"file_name": "memo.pdf", "text": "Same contract clause", "page": page, "chunk_id": f"chunk-{page}"}
        for page in (2, 4)
    ]
    findings = [
        {"source_file": "memo.pdf", "text_snippet": doc["text"], "chunk_id": doc["chunk_id"]}
        for doc in docs
    ]
    citations = citations_from_findings(findings, docs)
    assert [citation["page"] for citation in citations] == [2, 4]
    assert findings[0]["_citation_id"] != findings[1]["_citation_id"]


@pytest.mark.asyncio
async def test_invalid_session_cannot_claim_another_jobs_idempotency_key(tmp_path):
    async def runner(session, payload):
        return {"status": "completed", "session": session}

    database = Database(tmp_path / "state.sqlite3")
    manager = JobManager(database, runner)
    with pytest.raises(ValueError, match="Invalid session identifier"):
        manager.submit("case:part", {"focus": "risk"}, "key")
    job = manager.submit("case", {"focus": "risk"}, "part:key")
    assert (await manager.wait(job))["session"] == "case"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_readable_file", [False, True])
async def test_single_pass_reports_unreadable_uploads(tmp_path, with_readable_file):
    from io import BytesIO
    from fastapi import UploadFile
    from backend.api import _execute_analysis
    from backend.storage import SessionStore

    settings = settings_for(tmp_path, due_diligence_multi_pass=False)
    store = SessionStore(settings)
    files = [UploadFile(BytesIO(b"   "), filename="unreadable.txt")]
    if with_readable_file:
        files.append(UploadFile(BytesIO(b"Revenue reached 100"), filename="revenue.txt"))
    await store.save_uploads("case", files)
    provider = MockProvider(settings)
    analyzed = []

    async def analyze(documents, focus):
        analyzed.extend(doc["file_name"] for doc in documents)
        return []

    provider.analyze = analyze
    result = await _execute_analysis("case", "revenue", provider, store, LocalRagIndex(settings), settings)
    assert result["status"] == ("partial" if with_readable_file else "incomplete")
    assert result["errors"] == ["Document has no extractable text"]
    assert analyzed == (["revenue.txt"] if with_readable_file else [])


def test_repeated_evidence_requires_the_source_chunk(tmp_path):
    provider = MockProvider(settings_for(tmp_path))
    quote = "Termination on change of control."
    documents = [
        {"file_name": "terms.pdf", "source_path": "terms.pdf", "text": f"Page {page}: {quote}",
         "page": page, "chunk_id": f"chunk-{page}"}
        for page in (2, 5)
    ]
    finding = {"finding": "Review termination", "category": "Legal", "severity": "High",
               "recommendation": "Request waiver", "source_file": "terms.pdf", "text_snippet": quote}

    with pytest.raises(ProviderError, match="ambiguous"):
        provider._normalize_finding(finding, documents)

    verified = provider._normalize_finding({**finding, "chunk_id": "chunk-5"}, documents)
    citation = citations_from_findings([verified], documents)[0]
    assert citation["page"] == 5
    assert citation["chunk_id"] == "chunk-5"


@pytest.mark.asyncio
@pytest.mark.parametrize("old_fails", [False, True])
async def test_expired_attempt_cannot_finish_reclaimed_job(tmp_path, old_fails):
    old_started, new_started = asyncio.Event(), asyncio.Event()
    release_old, release_new = asyncio.Event(), asyncio.Event()

    async def stale_runner(session, payload):
        old_started.set()
        await release_old.wait()
        if old_fails:
            raise ValueError("stale failure")
        return {"status": "completed", "attempt": "old"}

    async def current_runner(session, payload):
        new_started.set()
        await release_new.wait()
        return {"status": "completed", "attempt": "new"}

    db = Database(tmp_path / "reclaimed.sqlite3")
    def persist_result(connection, session, result):
        db.update_session_in_transaction(connection, session, lambda state: state.update(findings=[result["attempt"]]))

    old = JobManager(db, stale_runner, on_result=persist_result)
    new = JobManager(db, current_runner, on_result=persist_result)
    job = old.submit("case", {})
    try:
        await asyncio.wait_for(old_started.wait(), 2)
        with db.connect() as connection:
            connection.execute("UPDATE jobs SET lease_until=0 WHERE id=?", (job,))
        new.recover()
        await asyncio.wait_for(new_started.wait(), 2)
        previous_attempt = old.tasks[job]
        release_old.set()
        await asyncio.wait_for(previous_attempt, 2)
        assert new.get(job)["status"] == "running"
        assert db.session("case")["findings"] == []
        release_new.set()
        assert (await new.wait(job))["attempt"] == "new"
        assert db.session("case")["findings"] == ["new"]
        with db.connect() as connection:
            states = connection.execute("SELECT state FROM job_events WHERE job_id=? ORDER BY sequence", (job,))
            assert [row[0] for row in states] == ["running", "running", "completed"]
    finally:
        await old.close()
        await new.close()


@pytest.mark.asyncio
async def test_cancel_from_cold_worker_invalidates_remote_result(tmp_path):
    from backend.api import job_managers
    from backend.storage import SessionStore

    settings = settings_for(tmp_path)
    store = SessionStore(settings)
    started = asyncio.Event()
    release = asyncio.Event()
    persisted = []

    async def run(session, payload):
        started.set()
        await release.wait()
        return {"status": "completed"}

    owner = JobManager(store.database, run, on_result=lambda *args: persisted.append(args))
    key = str(store.database.path.resolve())
    try:
        job = owner.submit("case", {})
        other = owner.submit("other", {})
        await asyncio.wait_for(started.wait(), 1)
        assert key not in job_managers
        with TestClient(app) as client:
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[get_principal] = lambda: Principal("local")
            response = client.post("/api/cancel/case")
            assert response.status_code == 200
            assert response.json()["jobs_affected"] == 1
            assert client.post("/api/cancel/case").json()["jobs_affected"] == 0
        release.set()
        await asyncio.gather(*list(owner.tasks.values()))
        assert owner.get(job)["status"] == "cancelled"
        assert owner.get(job)["result"] is None
        assert owner.get(other)["status"] == "completed"
        assert [args[1] for args in persisted] == ["other"]
    finally:
        app.dependency_overrides.clear()
        release.set()
        await owner.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["partial", "incomplete"])
async def test_empty_rerun_preserves_restorable_findings(tmp_path, monkeypatch, status):
    from backend import api
    from backend.storage import SessionStore

    settings = settings_for(tmp_path)
    store = SessionStore(settings)
    earlier = [{"finding": "Verify recurring revenue", "category": "Financial"}]
    results = iter([
        {"findings": earlier, "status": "completed"},
        {"findings": [], "status": status, "errors": ["Evidence could not be read"]},
        {"findings": [], "status": "completed"},
    ])

    async def execute(*args):
        return next(results)

    monkeypatch.setattr(api, "_execute_analysis", execute)
    manager = api.get_job_manager(settings, store, None)
    try:
        first = manager.submit("case", {"focus": "Revenue"})
        await manager.wait(first)
        second = manager.submit("case", {"focus": "Recheck"})
        assert (await manager.wait(second))["status"] == status
        restored = await api.get_session("local", "case", SessionStore(settings))
        assert restored["findings"] == earlier
        assert "Verify recurring revenue" in restored["report"]
        third = manager.submit("case", {"focus": "Successful run without findings"})
        assert (await manager.wait(third))["status"] == "completed"
        assert (await api.get_session("local", "case", SessionStore(settings)))["findings"] == []
    finally:
        await manager.close()
        api.job_managers.pop(str(store.database.path.resolve()), None)


def test_job_failure_returns_analysis_error_instead_of_invalid_request(tmp_path, monkeypatch):
    from backend import api

    settings = settings_for(tmp_path)

    async def execute(*args):
        raise ProviderError("Provider returned no parseable response")

    monkeypatch.setattr(api, "_execute_analysis", execute)
    try:
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_principal] = lambda: Principal("local")
        with TestClient(app) as client:
            response = client.post("/api/chat", json={"content": "Review revenue", "session_id": "case"})
        assert response.status_code == 502
        assert response.json() == {"detail": "The analysis could not be completed."}
    finally:
        app.dependency_overrides.clear()


def test_cancelled_job_returns_conflict(tmp_path, monkeypatch):
    from backend import api
    from backend.jobs import JobCancelled

    settings = settings_for(tmp_path)

    class CancelledManager:
        def submit(self, session_id, payload):
            return "cancelled"

        async def wait(self, job_id):
            raise JobCancelled("Analysis cancelled")

    monkeypatch.setattr(api, "get_job_manager", lambda *_: CancelledManager())
    try:
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_principal] = lambda: Principal("local")
        with TestClient(app) as client:
            response = client.post("/api/chat", json={"content": "Review revenue", "session_id": "case"})
        assert response.status_code == 409
        assert response.json() == {"detail": "Analysis cancelled"}
    finally:
        app.dependency_overrides.clear()
