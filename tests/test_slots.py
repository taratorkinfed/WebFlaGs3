import subprocess
import sys
import time
from pathlib import Path

import pytest

import jobs
from config import Settings
from jobs import JobDir, RunClock, Runner
from submission import Command, Submission


def _settings(tmp_path, **extra):
	return Settings({"flags3_bin": str(Path(__file__).with_name("fake_flags3.py")), "flags3_home": str(tmp_path / "home"),
		"jobs_dir": str(tmp_path / "jobs"), **extra})


def test_settings_for_slots_and_the_time_limit(tmp_path):
	settings = _settings(tmp_path)
	assert settings.run_limit == 3 * 3600 and settings.hard_timeout == 27 * 3600 and settings.cpu_per_job == 8
	assert settings.slots_dir == str(tmp_path / "home" / "slots")
	assert _settings(tmp_path, slots_dir="/srv/slots").slots_dir == "/srv/slots"
	off = _settings(tmp_path, slots_dir="off", job_timeout="90")
	assert off.slots_dir == "" and off.run_limit == 90
	sub = Submission(lines=["WP_1.1"], email="a@b.c")
	assert Command(settings, sub, "l", "r").environment({})["FLAGS3_SLOTS"] == settings.slots_dir
	assert "FLAGS3_SLOTS" not in Command(off, sub, "l", "r").environment({})


def test_waiting_is_read_from_the_stage_status_files(tmp_path):
	job_dir = JobDir(tmp_path, "j")
	assert job_dir.waited() == 0.0
	for name, text in (("fetch", "status\tok\nwaited\t0.00\n"), ("blast", "status\tok\nwaited\t12.50\n"),
			("genomad", "status\twaiting\nwaiting_since\t1000\n"), ("tree", "status\tok\n"), ("odd", "status\tok\nwaited\tx\n")):
		(job_dir.run_dir / name).mkdir(parents=True)
		(job_dir.run_dir / name / "status.tsv").write_text(text)
	assert job_dir.waited(now=1030.0) == pytest.approx(42.5)
	assert job_dir.stage_statuses()["genomad"] == ("waiting", "")


def test_the_clock_stops_a_long_run_but_not_a_waiting_one(tmp_path):
	job_dir = JobDir(tmp_path, "busy")
	job_dir.run_dir.mkdir(parents=True)
	process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
	clock = RunClock(process, job_dir, 0.5, 0.1)
	clock.start()
	assert process.wait(timeout=10) != 0 and clock.expired
	waiting = JobDir(tmp_path, "waiting")
	(waiting.run_dir / "blast").mkdir(parents=True)
	(waiting.run_dir / "blast" / "status.tsv").write_text("status\twaiting\nwaiting_since\t{:.0f}\n".format(time.time()))
	process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
	clock = RunClock(process, waiting, 0.5, 0.1)
	clock.start()
	assert process.wait(timeout=10) == 0 and not clock.expired
	clock.stop()
	unlimited = RunClock(subprocess.Popen([sys.executable, "-c", "pass"]), job_dir, 0, 0.05)
	unlimited.start()
	time.sleep(0.3)
	unlimited.stop()
	assert not unlimited.expired


def _job(tmp_path, name, line, **extra):
	settings = _settings(tmp_path, **extra)
	job_dir = JobDir(settings.jobs_dir, name)
	job_dir.create(Submission(lines=[line], email="a@b.c", run_name=name))
	return Runner(settings, job_dir)


def test_a_job_over_its_limit_fails_and_a_waiting_one_finishes(tmp_path, monkeypatch):
	monkeypatch.setattr(jobs, "WATCH_SECONDS", 0.1)
	with pytest.raises(RuntimeError, match="not counting the time it waited"):
		_job(tmp_path, "slow", "WP_NAP.1", job_timeout="1").run()
	runner = _job(tmp_path, "patient", "WP_NAPWAIT.1", job_timeout="1")
	result = runner.run()
	assert result["figures"] and "slots: {}".format(tmp_path / "home" / "slots") in runner.job_dir.log_file.read_text()
	assert _job(tmp_path, "roomy", "WP_NAP.1", job_timeout="60").run()["figures"]
