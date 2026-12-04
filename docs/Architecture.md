# flags3_web architecture

## Shape

Eight Python files, five templates, no database beyond Redis.

- `config.py` — `Settings`, read once from `.env` (python-dotenv). Nothing
  machine-specific or secret is in code; `DEFAULTS` are the lab server's paths.
- `submission.py` — `Validator` turns a form into a `Submission`
  (validated fields plus an `errors` dict); `Command` turns a `Submission`
  into the `flags3 run` argv and environment. The web app's whole knowledge of
  FlaGs3's command line is in `Command.argv` and the `SCANNERS` table beside
  it: one row per optional tool (form name, flag, label, note, and whether
  it scans sequence windows). The form section is rendered from that table,
  so adding a tool is one row. `-sr` (the form's scan range, 20 000 bp each
  side by default, 5 000–200 000) is passed only when a windowed scanner —
  geNomad or Sismis — is selected; PlasmidFinder keeps its own
  whole-contig span from the tools table and the defence tools read the
  flanking proteins, so neither is affected by it. The clustering
  method is a choice between `jackhmmer` and `mmseqs_cluster` (`-cm`),
  the second offered when the `mmseqs` component is installed: it is the
  cheap way to cluster and the form says so, because long lists on
  jackhmmer are what loads the server. `-n` is passed only with jackhmmer,
  and `-ce` only when the E-value box is filled, so an empty box leaves each
  method its own default from FlaGs3's tools table (1e-10 and 1e-3) rather
  than forcing one method's number on the other. RNA clustering (`-cr`)
  and the digest (`-dg`) are plain switches: both come with FlaGs3 itself
  and need no installed component. `report/digest.md` reaches the user as
  one of the report-file buttons on the results page, like every other
  file FlaGs3 writes there.
- `capabilities.py` — `Capabilities`, what this server's FlaGs3 can do.
  At start-up the app runs `flags3 install` with no arguments, which lists
  every component with its state, and keeps the names whose state is not
  `-`. `FEATURES` maps each optional form control to the components it
  needs (tree → core; domains → pfam; DefenseFinder, PadLoc, geNomad and
  Sismis → their own component; PlasmidFinder → its database and core's
  BLAST+). A control whose feature is missing is drawn disabled and its
  value is dropped by the validator, so the form can never start a run the
  server cannot finish. The web app holds no path into the FlaGs3 home for
  this; FlaGs3 answers for itself. The probe runs once per process, so after
  `flags3 install <component>` the web service is restarted to show it. One
  ambiguity is inherited from that listing: a PlasmidFinder database
  without its `commit.txt` stamp reports `-` and reads as absent; one
  installed by `flags3 install plasmidfinder` always has the stamp.
  A feature can also depend on the FlaGs3 version instead of a component:
  `SINCE` maps it to the first version that has it, and the probe reads
  `flags3 --version` beside the listing. The protein clusters legend
  (`-pcl`, FlaGs3 3.6.0) is the first such feature, so its switch is
  disabled on a server whose FlaGs3 is older rather than failing the job on
  an unknown option. A feature may need both: BlastP needs FlaGs3 3.7.0,
  the `core` component for `blastp`, and the database, which the probe
  enters as the pseudo-component `blastdb` when `blast_db` or `blast_db_small` in `.env` names
  a path with a `.pal` or `.pin` file beside it.
- `blastinput.py` — `BlastQueries`, the parser of the "Starting proteins"
  box (see BlastP below).
- `jobs.py` — `JobDir` (the layout of one job's directory), `Runner` (worker
  side: run the subprocess, stream its output into RQ meta, scrub, archive),
  `Sweeper` (delete expired job directories), `run_job` (the RQ entry point).
- `limits.py` — `BlastLimit`, how many BlastP jobs one address or one
  email may have queued or running (see Limits below).
- `mailer.py` — `Mailer` (one plain-text message through SMTP with
  STARTTLS and a login) and `Notice` (the finished and failed texts for one
  job, with its results link built from `site_url`).
- `app.py` — Flask routes and `JobStatus`, the view model of an RQ job.

## Request flow

1. `POST /` — the form is validated in the request (regex and bounds only, no
   network), so a bad list comes straight back with the fields marked.
   `atkinsonlab_web` validates in a worker because uORF4u's validation calls
   NCBI; ours does not, so there is no helper queue, no validation page and no
   second worker unit.
2. A valid submission gets a job id (`uuid4().hex`, 32 hex chars, the only id
   format any route accepts), `jobs/<id>/input.txt` and `request.json`, and is
   enqueued on the `flags3` queue with that id. `result_ttl` and
   `failure_ttl` equal `results_ttl_hours`, so RQ forgets the job when the
   directory is due to go.
3. `Runner.run` in the worker: `flags3 run -i input.txt -o run -nt …` with
   `cwd` the job directory and `FLAGS3_HOME` in the environment, plus
   `PYTHONUNBUFFERED=1`: FlaGs3 is a Python program writing to a pipe, and
   without it the interpreter holds its output in 8 kB blocks, so the page
   would show nothing until the run ended. Stdout and
   stderr are read line by line (bytes split on `\n` only, so a tool's `\r`
   progress keeps only its last segment) into `job.meta["log"]`, saved at
   most twice a second, capped at 200 kB from the tail. A non-zero exit raises,
   which RQ records as a failed job; the log stays in meta and `log.txt`.
4. `GET /results/<id>` renders the state from RQ and the files from the job
   directory; a script polls `GET /status/<id>` every two seconds, refreshes
   the log in place while the job runs, and reloads the page when the state
   changes.

## Form defaults

A fresh form has the tree on, with rows in tree order, and the protein
clusters legend ticked. Both were opt-in at first; in the first days of
testing every user turned the tree on, some reran a finished job to get it,
and it costs seconds. The defaults are the field defaults of `Submission`,
which is what `GET /` renders; a posted form is read as sent, so unticking
or choosing "No tree" is respected. A default the server's FlaGs3 cannot
deliver is shown off and disabled, not ticked and greyed. A job without a
tree still gets the all-in-one figure from FlaGs3 3.7.0 on.

The nucleotide similarity graph (called synteny until FlaGs3 3.10.0; the form
value, the feature name and the option the job passes, `-sy`, keep the old
word, which every FlaGs3 from 3.8.0 accepts) is a fourth choice of the tree select, not a
switch of its own: it means nothing without rows in tree order, and as a
choice of the same field it cannot be combined with anything else.
`TREE_FLAGS` maps each choice to its one option; `-sy` implies `-to` in
FlaGs3. The choice is offered only when the `synteny` feature is there
(`core` for `blastn`, and the version); a posted `synteny` on a server
without it falls back to `tree_order`. It stays opt-in: it makes the job
fetch the genome sequence of every assembly, which a job without scanners
otherwise does not.

## BlastP

The form can start a job from proteins instead of a finished list: FlaGs3
searches a local database for their homologues and the hits become
queries. The web app adds nothing to FlaGs3's own mechanism. Each starting
protein is written to the job's `input.txt` as a line marked `BLAST`
(`Submission.input_text`), and the command gets `-bm local -bd <database>
-bh <n> -bx <blast_exclude>`.

The service is shaped so that it is of no use as a BLAST server, because a
fast RefSeq search without a login would otherwise attract exactly that:

- at most `blast_max_queries` (5) starting proteins a job;
- `blast_total_hits` (50) hits a job in all. FlaGs3's `-bh` is per
  starting protein, so `Command` passes the total divided by their number:
  50, 25, 16, 12 or 10 each;
- nothing of the search is returned but what FlaGs3 keeps for itself,
  `blast/hits.tsv` (accession, E-value, bit score, description of the hits
  that became queries) — no alignments, no other output format, and no
  option on the form that reaches `blastp` beyond a choice between the
  server's own databases and between two tasks: the E-value is the server's;
- the number of BlastP jobs one address or one email may have in the queue
  at a time (Limits below).

`BlastQueries` reads the box line by line. An accession on a line of its
own (RefSeq `WP_`/`NP_`/`YP_`/`XP_`/`AP_`, or an INSDC protein id) is a
query; other lines are collected into a sequence until a FASTA header or
an empty line ends it. Headers are dropped — FlaGs3's inline form has no
place for a name — and a sequence is upper-cased, stripped of spaces and a
final `*`, and must be 10 to 5000 residues of the amino-acid alphabet.
What is written to `input.txt` is therefore an accession or one line of
residues, never the user's text. With starting proteins the accession list
may be empty.

The server may keep two databases, and the user chooses between them
(`blast_database` on the form). `blast_db` is the whole of NCBI's
`refseq_protein`; `blast_db_small` is `refseq_select_prot`, the proteins of
reference and representative genomes, several times smaller (a 40 GB
download against 253 GB in late 2026). A search of the whole database
reads all of it from disk and is bound by the disk, so the time follows
the size. The small database is therefore listed first and is what an untouched form submits; the whole
one is for a user who wants every strain. `Settings.blast_databases` holds
those of the two that `.env` names, as `BlastDatabase` (key `select` or
`full`, path, label), `Capabilities.probe` marks the ones whose files are
there (`blastdb:<key>`, and `blastdb` when there is any), and the form and
the validator see only those. A server with one database shows a select
with one entry. The submission stores the key, never a path; a stored
submission without a key (a job from before the choice existed) gets the
first database.

The BlastP task is the user's choice too, `blastp` or `blastp-fast`
(`blast_task`, `BLAST_TASKS`), from FlaGs3 3.13.0 on, whose `-bt` it
becomes. `blastp-fast` is listed first and is what an untouched form
submits (`Validator.default_task`, `Validator.blank` for the empty form);
`blastp` passes no `-bt`. On an older FlaGs3 the select is not drawn
(feature `blast_task`), the default is `blastp`, and a posted
`blastp-fast` falls back to it. A stored submission without a task (a job
from before the choice existed) is a `blastp` job.

The default follows a measurement on the lab server on 4 December 2026:
twenty RefSeq proteins of 200 to 500 residues, 6 threads, 50 hits each,
eukaryotes excluded, one `blastp` process per line.

| database | proteins in the pass | blastp | blastp-fast |
|---|---|---|---|
| RefSeq Select (25.6 Gaa) | 1 | 1:16 | 0:21 |
| | 5 | 3:44 | 0:26 |
| | 20 | 14:42 | 1:00 |
| whole RefSeq (170 Gaa) | 1 | 7:24 | 3:17 |
| | 5 | — | 4:03 |
| | 20 | — | 6:57 |

A `blastp` pass of several proteins over the whole database was not timed.

On RefSeq Select both tasks returned the same fifty subjects for every one
of the twenty proteins, and on the whole database for the one protein
compared. All twenty filled their fifty hits, so the test
says nothing about proteins with few or distant homologues; `blastp` stays
on the form for those. RefSeq Select is searched from memory and the time
is CPU. The whole database is read from disk, which takes about three
minutes whatever the task: `blastp-fast` waits for the disk there (237%
CPU with 6 threads), `blastp` for the processor (491%), and a further
protein in a `blastp-fast` pass adds about 11 s. FlaGs3 caches a
search under its task, so searches that many users repeat are one cache
entry as long as they leave the default.

`blast_exclude` (2759, eukaryotes) is the reason for the FlaGs3 3.7.0
requirement: both databases are NCBI's, with eukaryotes in them, and the
exclusion is applied at search time by `-bx`. `Command.environment` sets
`BLASTDB` to the database's directory so that `blastp` finds
`taxonomy4blast.sqlite3` there whatever its search path; the two databases
are expected in one directory with one copy of that file. The database paths
and their directories are replaced by `<blastdb>` in the live log and scrubbed
from the run's files like the other server paths. An accession's sequence
is fetched from NCBI by FlaGs3, so an accession start still depends on
NCBI answering; a pasted sequence does not, until the hits are resolved to
genomes.

## Limits

A BlastP job is refused when its submitter already has `blast_limit` (10)
BlastP jobs queued or running, counted separately for the client address
and for the email address, so three from one address and any email, or
three for one email from any address, close the door. Jobs without BlastP
are not counted and not limited, and there is no daily allowance: the
limit is on what waits and runs at once, which is what a flood would
occupy.

`limits.ActiveJobs` keeps one Redis set of job ids per address and per
email, under `<queue>:blast:active:<kind>:<hash>`; the key is a truncated
SHA-256 of the lower-cased value, so neither addresses nor emails are
readable in the shared Redis. Nothing removes a job from its set when it
ends. Instead the count asks RQ for the status of each id and drops those
no longer queued or running, so a job that finished, failed, was killed
with its worker or expired frees its place the same way, with no callback
to miss. The sets expire a week after their last addition. Check and
record are two steps and not atomic: two submissions in the same instant
could both pass at two, giving four; that is accepted, the limit being a
brake and not an account.

The address is `REMOTE_ADDR` as nginx hands it over in `uwsgi_params`, the
peer of the TLS connection, and not a forwarded-for header, which a client
could write itself. Everyone behind one NAT address shares one allowance;
`blast_limit` in `.env` is the dial, and 0 turns the limit off. A refused
submission is answered 429 with the form filled in as it was sent.

## Email

Testers close the tab, so a job tells its submitter when it ends. The route
is the one the lab server already uses: `smtps.lu.se:587`, STARTTLS, a
function account's login (`smtp_user`, `email_pass`) and the lab's sender
address (`mail_from`), all from `.env`. Mail is on only when all three are
set; `Mailer.enabled` is what the form and the results page ask, so a
server without credentials says "no email is sent" instead of promising
one. The form's box is ticked by default and the submitter can untick it.

`run_job` builds the `Notice` before the run and sends after it: the
finished text when `Runner.run` returns, the failed text when it raises
(the exception is re-raised, so RQ still records the failure). Sending
happens in the worker, which is why the link comes from `site_url` and not
from a request. A message that cannot be sent — SMTP down, login refused
— returns `False` and never fails the job; `notified` in the job's result
records which it was. A worker killed outright (a restart mid-job) sends
nothing. The address is validated to contain no whitespace and the run
name to a fixed alphabet before either reaches a header. Both messages, the
failed-job page and the foot of the main page name `contact_email` from
`.env` as the place to write to.

## What the user can reach

`/jobs/<id>/<path>` serves files only from `jobs/<id>/run/` (figures, report,
anything FlaGs3 wrote) and only once the RQ job is finished;
`send_from_directory` rejects traversal. `/download/<id>` serves the archive,
which `shutil.make_archive` builds from `run/` alone, so `input.txt`,
`request.json` and `log.txt` are never in it. The job id is the only
credential: a results link is private to whoever has it, as on the lab server.

Each figure on the results page is a `FigureView` (`JobDir.figure_views`):
its SVG, its PDF when there is one (a figure split into parts shares one
PDF), and two text companions FlaGs3 writes beside the figures —
`protein_clusters_legend.txt` for the figures that show families by number
(`CLUSTER_FIGURES`: classic, neighbors, tree, all-in-one) and
`systems_summary.txt` for the figures that draw systems (`SYSTEM_FIGURES`).
A link is offered only when the file exists. The two tuples name FlaGs3's
shipped figures; a figure the web app does not know simply gets no
companion link.

## Secrets and paths

The NCBI API key reaches FlaGs3 in the environment, as `NCBI_API_KEY`
(`Command.environment`), never on the command line: FlaGs3 from 3.6.0 reads
it there when `-api` is absent, and an older FlaGs3 simply runs without a
key. A key on the command line is visible in the server's process list and
is written by FlaGs3 into every place it records the command.

The submitter's email still travels as `-u`, and FlaGs3 records its command
line in `run/run.tsv`, its options in `run/config.tsv`, and the command
again in `report/run_summary.txt` and `report/digest.md` — the last two are
shown on the results page and are in the archive. After the run (success or
failure) `Scrubber` replaces the email, and the key should it ever appear,
with `***` in all five files plus `console.log`; the archive is built
afterwards. The first version scrubbed only the three files in the run's
root and so published the key in every summary; `SCRUBBED_FILES` is the
list to extend when FlaGs3 starts recording the command somewhere new, and
a test reads every file of a job's archive for the key and the address.
`LogSink` does the same to the live log and also shortens the job
directory's absolute path to `<job>`, so the page shows nothing about the
server's layout.

## Expiry

There is no scheduler process. `run_job` first calls `Sweeper.sweep`, which
removes every job directory whose mtime is older than `results_ttl_hours`.
Results therefore live at least `results_ttl_hours` and at most until the next
job starts after that; RQ's own TTL hides the page in the meantime, and a
directory without a job (or a job without a directory) renders the expired
page.

## Prefix safety

Every link goes through `url_for`, so the app can be mounted under a path
prefix (`uwsgi_param SCRIPT_NAME /flags` in nginx) as well as at the root of
its own hostname. The vendored `styles.css` references `/static/fonts/…` and
`/static/img/…` absolutely because it is compiled from the lab's SCSS; under a
prefix those two directories would need a copy at the root or a sed over the
stylesheet.

## Look

`static/css/styles.css`, the fonts, `background_webflags.svg`, the favicon and
`bootstrap.bundle.min.js` are copied from `atkinsonlab_web` unchanged, so the
page is the lab's Bootstrap build with the lab's palette and navbar.
`static/css/flags3.css` holds the few additions (body background, log box,
spinner). Refresh the copies when the lab stylesheet changes.

The "Example output" block on the main page is `examples.py`: one
`Example` per figure (file name, tab title, caption) and the intro line,
rendered as Bootstrap pills with one pane each. The SVGs in
`static/img/examples/` are FlaGs3's own figures for the demo list, so the
captions describe exactly what the demo job returns; when the demo list or
FlaGs3's drawing changes, rerun the demo and replace the seven files and
whatever the captions say about them. Tabs rather than the lab pages'
carousel because a carousel's arrows lie over the left and right edge of a
wide figure, which is where the row labels and the system codes are.

## Not in v1

A prioritised queue, a job list page, and two FlaGs3 features left out
on purpose: DeepTMHMM and SignalP (BioLib login or licensed local
installs).

## A failed optional step

FlaGs3 exits with status 1 when any stage failed, including an optional one
it carried on without (a tree of two queries, a scanner that crashed): the run
is complete and has its report and figures, but the exit status alone would
make the job "failed" and hide them. `Runner.run` therefore raises only when
the status is non-zero and the run is not complete, and complete means what
FlaGs3 itself records: `figures/status.tsv`, the status file of the last
stage, says `ok` (`JobDir.completed`). A mandatory stage that fails stops the
run before figures, so it is still a failed job.

The results page then names the steps that failed, from the `status` and
`error` lines of every `<stage>/status.tsv` (`JobDir.failed_steps`), in a
warning box above the figures. Nothing is stored for this: the page reads the
run directory, as it does for the figures.

## geNomad's whole-sequence calls

geNomad gives two kinds of result. Proviruses have coordinates and are drawn
as bands whenever geNomad is on. A plasmid or virus call is a classification
of the whole sequence geNomad was given; FlaGs3 writes those to
`report/contig_verdicts.tsv` and leaves them out of the figures unless `-cv`
is given. The form's "Show geNomad's plasmid and virus calls" switch
(`Submission.verdicts`) adds `-cv`; it is off by default and is dropped by
the validator unless geNomad is among the chosen scanners. The warning under
the switch is the reason for opt-in: a job here hands geNomad the scan range
around the query, not the contig, so the call describes that stretch, and
FlaGs3 prints the same warning in the job log.

## The link to the old webFlaGs

`webflags.se` is to be redirected to this service, so a visitor who expects
the FlaGs2-based webFlaGs lands here. The submission page therefore says so
directly under its heading, above the example output, with the address
written out (`lab_url` + `/webflags`), and the navigation bar item reads
"Old webFlaGs (FlaGs2)". The sentence about the previous version lower in the
introduction was removed in favour of this one.

## Jobs start at once; stages take turns

Until FlaGs3 3.12.0 the queue was what kept jobs from fighting over the
server: two workers, four cores each, and every further job waited as
"queued" even if all it needed was a download. FlaGs3 now does this itself,
per stage (`FLAGS3_SLOTS`, see its Architecture notes), and the web app only
has to switch it on and get out of the way. The numbers are FlaGs3's
defaults since 3.15.0 and need no file on the server: one heavy slot of 4
cores for BlastP on the whole of RefSeq and for geNomad, two moderate slots
of 4 cores for BlastP on RefSeq Select and the other scanners, two light
slots of 4 cores, three network slots, and remote predictions outside all
of them. A `slots.tsv` in `slots_dir` overrides them.

The first day of this on the lab server (FlaGs3 3.13.0: one heavy slot for
all of the above, no order among the waiting) showed what the split is for.
Two users searched the whole of RefSeq with the standard task, one protein
each, for 13 and 25 minutes (450 and 1,041 residues; 1.4 to 1.7 s a residue
against 1.1 on an idle server), and the defence stage of a demo job, a
minute of work, waited 45 minutes behind them, overtaken four times by
stages that had come later. Since 3.14.0 the waiting are served in the
order they came; since 3.15.0 the long searches have a lane of their own,
so they delay only each other and geNomad; and since 3.16.0 the
`blastp-fast` searches waiting for a slot are answered by one pass of the
first to get it, which is what makes a class submitting together a matter
of a minute or two (`>> blast: answered by another run after … s` in the
log of the others). The standard task on the whole database stays on offer
and stays slow: that is the user's choice, and it costs only those who
make the same one.

- `Command.environment` sets `FLAGS3_SLOTS` to `slots_dir`, by default
  `<flags3_home>/slots`; `slots_dir=off` leaves it unset, and a job then
  uses `cpu_per_job` cores on its own, as before.
- `cpu_per_job` is 8. With slots a stage uses the cores of its slot when that
  is fewer, so this is only the ceiling.
- The number of worker units is no longer a throughput setting but a ceiling
  on jobs in flight, most of which are waiting for a slot or for the network
  at any moment. Twelve are enabled on the lab server; "queued" is seen only
  beyond that.
- All worker units are in `flags3.slice`, which has `CPUQuota=1200%`. The
  kernel then holds the jobs to 12 of the server's 16 cores whatever the
  slot arithmetic or a tool that ignores its thread count does. The slots
  add up to 20 cores when every one is busy, so at such a moment all stages
  run slower in proportion; that is the price of giving a lone job four
  cores for its clustering instead of one (101 s against 26 s for the same
  50-query job). A quota on the unit template would give every worker its
  own 12 cores; the slice is what makes it one budget. It was 8 cores, half
  the server, for the first two days.

`job_timeout` now means run time. A job that waits an hour for the heavy
slot has not run for an hour, so `RunClock`, a thread beside the FlaGs3
process, subtracts the waiting FlaGs3 records in each stage's `status.tsv`
(`waited`, and `waiting_since` for a wait in progress, summed by
`JobDir.waited`) and kills the process when the rest exceeds the limit. RQ's
own `job_timeout` is that limit plus a day (`hard_timeout`), a backstop for
a job that waits or hangs without end.

The BlastP limit per address and per email is 10 by default (it was 3):
with a cache, a faster default database and slots, a submitter's searches no
longer hold up others the way they did, and a class behind one university
address submits together. `blast_limit=0` still switches it off.
