from cocytus.db import init_db
from cocytus.jobs import claim_job, enqueue_job, get_job, recover_interrupted_jobs


def test_restart_recovers_running_but_keeps_queued(tmp_path):
    db = tmp_path / "jobs.db"
    init_db(db)
    first = enqueue_job(db, {"dataset_dir": "first"})
    second = enqueue_job(db, {"dataset_dir": "second"})
    assert claim_job(db)["job_id"] == first["job_id"]
    assert get_job(db, first["job_id"])["status"] == "running"
    recover_interrupted_jobs(db)
    assert get_job(db, first["job_id"])["status"] == "failed"
    assert get_job(db, second["job_id"])["status"] == "queued"
    assert claim_job(db)["job_id"] == second["job_id"]
