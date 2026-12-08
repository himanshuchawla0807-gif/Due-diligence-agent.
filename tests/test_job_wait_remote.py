import asyncio

import pytest

from backend.jobs import JobManager
from backend.persistence import Database


@pytest.mark.asyncio
async def test_wait_follows_job_claimed_by_another_manager(tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()

    async def runner(session, payload):
        started.set()
        await release.wait()
        return {"status": "completed", "value": 42}

    database = Database(tmp_path / "jobs.sqlite3")
    owner = JobManager(database, runner)
    observer = JobManager(database, runner)
    job_id = owner.submit("case", {})
    try:
        await asyncio.wait_for(started.wait(), 1)
        waiting = asyncio.create_task(observer.wait(job_id))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        release.set()
        result = await asyncio.wait_for(waiting, 2)
        assert result["value"] == 42
    finally:
        release.set()
        await owner.close()
        await observer.close()
