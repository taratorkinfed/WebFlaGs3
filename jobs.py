import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import rq

from config import Settings
from mailer import Notice
from submission import Command, Submission

CLUSTERS_LEGEND = "protein_clusters_legend.txt"
SYSTEMS_SUMMARY = "systems_summary.txt"
CLUSTER_FIGURES = ("classic", "neighbors", "tree", "all-in-one")
SYSTEM_FIGURES = ("sismis", "genomad", "plasmids", "defence", "all-in-one")
PART = re.compile(r"_part\d+$")


@dataclass(frozen=True)
class FigureView:
	title: str
	svg: str
	pdf: Optional[str]
	clusters_legend: Optional[str]
	systems_summary: Optional[str]


STAGE_STATUS = "status.tsv"
STAGE_OK = "ok"
STAGE_FAILED = "failed"
STAGE_WAITING = "waiting"
WATCH_SECONDS = 5.0
LAST_STAGE = "figures"
LOG_LIMIT = 200_000
SAVE_INTERVAL = 0.5
SCRUBBED_FILES = ("run.tsv", "config.tsv", "console.log", "report/run_summary.txt", "report/digest.md")


class JobDir:
	def __init__(self, root: Path, job_id: str):
		self.root = Path(root)
		self.job_id = job_id
		self.path = self.root / job_id

	@property
	def list_file(self) -> Path:
		return self.path / "input.txt"

	@property
	def request_file(self) -> Path:
		return self.path / "request.json"

	@property
	def run_dir(self) -> Path:
		return self.path / "run"

	@property
	def log_file(self) -> Path:
		return self.path / "log.txt"

	@property
	def figures_dir(self) -> Path:
		return self.run_dir / "figures"

	@property
	def report_dir(self) -> Path:
		return self.run_dir / "report"

	@property
	def exists(self) -> bool:
		return self.path.is_dir()

	def archive(self, run_name: str) -> Path:
		return self.path / (run_name + ".zip")

	def create(self, submission: Submission) -> "JobDir":
		self.path.mkdir(parents=True, exist_ok=False)
		self.list_file.write_text(submission.input_text + "\n")
		self.request_file.write_text(json.dumps(submission.to_dict(), indent=1))
		return self

	def submission(self) -> Submission:
		return Submission.from_dict(json.loads(self.request_file.read_text()))

	def figures(self) -> list[str]:
		if not self.figures_dir.is_dir():
			return []
		return sorted(p.name for p in self.figures_dir.iterdir() if p.suffix == ".svg" and p.is_file())

	def figure_views(self) -> list[FigureView]:
		present = {p.name for p in self.figures_dir.iterdir()} if self.figures_dir.is_dir() else set()
		views = []
		for svg in self.figures():
			title = svg[:-len(".svg")]
			kind = PART.sub("", title)
			pdf = kind + ".pdf"
			views.append(FigureView(title, svg, pdf if pdf in present else None,
				CLUSTERS_LEGEND if kind in CLUSTER_FIGURES and CLUSTERS_LEGEND in present else None,
				SYSTEMS_SUMMARY if kind in SYSTEM_FIGURES and SYSTEMS_SUMMARY in present else None))
		return views

	def report_files(self) -> list[str]:
		if not self.report_dir.is_dir():
			return []
		return sorted(p.name for p in self.report_dir.iterdir() if p.is_file())

	def summary(self) -> str:
		path = self.report_dir / "run_summary.txt"
		return path.read_text(errors="replace") if path.is_file() else ""

	def stage_values(self) -> dict[str, dict[str, str]]:
		found = {}
		for path in sorted(self.run_dir.glob("*/" + STAGE_STATUS)):
			try:
				text = path.read_text(errors="replace")
			except OSError:
				continue
			found[path.parent.name] = dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)
		return found

	def stage_statuses(self) -> dict[str, tuple[str, str]]:
		return {name: (values.get("status", ""), values.get("error", "")) for name, values in self.stage_values().items()}

	def waited(self, now: Optional[float] = None) -> float:
		now = time.time() if now is None else now
		total = 0.0
		for values in self.stage_values().values():
			try:
				total += float(values.get("waited", 0) or 0)
				if values.get("status") == STAGE_WAITING and values.get("waiting_since"):
					total += max(0.0, now - float(values["waiting_since"]))
			except ValueError:
				continue
		return total

	@property
	def completed(self) -> bool:
		return self.stage_statuses().get(LAST_STAGE, ("", ""))[0] == STAGE_OK

	def failed_steps(self) -> list[tuple[str, str]]:
		return [(name, error) for name, (status, error) in self.stage_statuses().items() if status == STAGE_FAILED]

	def served_file(self, relative: str) -> Path:
		return self.run_dir / relative


class LogSink:
	def __init__(self, job, replacements: list[tuple[str, str]]):
		self.job = job
		self.replacements = [(old, new) for old, new in replacements if old]
		self.text = ""
		self.saved_at = 0.0

	def add(self, line: str) -> None:
		line = line.rstrip("\n").split("\r")[-1]
		for old, new in self.replacements:
			line = line.replace(old, new)
		if not line.strip():
			return
		self.text += line + "\n"
		if len(self.text) > LOG_LIMIT:
			self.text = self.text[-LOG_LIMIT:]
		self.save()

	def save(self, force: bool = False) -> None:
		now = time.monotonic()
		if self.job is None:
			return
		if force or now - self.saved_at >= SAVE_INTERVAL:
			self.job.meta["log"] = self.text
			self.job.save_meta()
			self.saved_at = now


class Scrubber:
	def __init__(self, secrets: list[str]):
		self.secrets = [s for s in secrets if s]

	def scrub(self, directory: Path) -> list[str]:
		touched = []
		for name in SCRUBBED_FILES:
			path = directory / name
			if not path.is_file():
				continue
			text = path.read_text(errors="replace")
			clean = text
			for secret in self.secrets:
				clean = clean.replace(secret, "***")
			if clean != text:
				path.write_text(clean)
				touched.append(name)
		return touched


class Runner:
	def __init__(self, settings: Settings, job_dir: JobDir, job=None):
		self.settings = settings
		self.job_dir = job_dir
		self.job = job

	def run(self) -> dict:
		submission = self.job_dir.submission()
		command = Command(self.settings, submission, str(self.job_dir.list_file), str(self.job_dir.run_dir))
		sink = LogSink(self.job, [(self.settings.ncbi_api_key, "***"), (submission.email, "***"),
			(str(self.job_dir.path), "<job>"), (self.settings.blast_db, "<blastdb>"),
			(os.path.dirname(self.settings.blast_db), "<blastdb>")])
		if self.job is not None:
			self.job.meta["run_name"] = submission.run_name
			self.job.save_meta()
		try:
			code = self._execute(command, sink)
		finally:
			Scrubber([self.settings.ncbi_api_key, submission.email, self.settings.blast_db,
				os.path.dirname(self.settings.blast_db)]).scrub(self.job_dir.run_dir)
		sink.save(force=True)
		self.job_dir.log_file.write_text(sink.text)
		if code != 0 and not self.job_dir.completed:
			raise RuntimeError("flags3 exited with status {}".format(code))
		archive = self._archive(submission.run_name)
		return {"run_name": submission.run_name, "archive": archive.name, "figures": self.job_dir.figures()}

	def _execute(self, command: Command, sink: LogSink) -> int:
		process = subprocess.Popen(command.argv(), cwd=str(self.job_dir.path), env=command.environment(os.environ),
			stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
		watch = RunClock(process, self.job_dir, self.settings.run_limit, WATCH_SECONDS)
		watch.start()
		try:
			for raw in process.stdout:
				sink.add(raw.decode("utf-8", errors="replace"))
			code = process.wait()
		except BaseException:
			process.kill()
			process.wait()
			raise
		finally:
			watch.stop()
		if watch.expired:
			raise RuntimeError("the job ran longer than {}, not counting the time it waited for a free slot".format(self.settings.job_timeout))
		return code

	def _archive(self, run_name: str) -> Path:
		target = self.job_dir.archive(run_name)
		shutil.make_archive(str(target.with_suffix("")), "zip", root_dir=str(self.job_dir.path), base_dir="run")
		return target


class RunClock(threading.Thread):
	def __init__(self, process, job_dir: JobDir, limit: float, interval: float):
		super().__init__(daemon=True)
		self.process = process
		self.job_dir = job_dir
		self.limit = limit
		self.interval = interval
		self.started = time.time()
		self.halt = threading.Event()
		self.expired = False

	def used(self) -> float:
		return time.time() - self.started - self.job_dir.waited()

	def run(self) -> None:
		while not self.halt.wait(self.interval):
			if self.limit > 0 and self.used() > self.limit:
				self.expired = True
				self.process.kill()
				return

	def stop(self) -> None:
		self.halt.set()


class Sweeper:
	def __init__(self, root: Path, ttl_hours: int):
		self.root = Path(root)
		self.ttl_seconds = ttl_hours * 3600

	def sweep(self) -> list[str]:
		removed = []
		if not self.root.is_dir():
			return removed
		cutoff = time.time() - self.ttl_seconds
		for entry in os.scandir(self.root):
			if entry.is_dir(follow_symlinks=False) and entry.stat().st_mtime < cutoff:
				shutil.rmtree(entry.path, ignore_errors=True)
				removed.append(entry.name)
		return removed


def run_job(job_id: str) -> dict:
	settings = Settings.load()
	Sweeper(settings.jobs_dir, settings.results_ttl_hours).sweep()
	job = rq.get_current_job()
	job_dir = JobDir(settings.jobs_dir, job_id)
	notice = Notice(settings, job_id, job_dir.submission())
	try:
		result = Runner(settings, job_dir, job).run()
	except Exception:
		notice.failed()
		raise
	result["notified"] = notice.finished()
	return result
