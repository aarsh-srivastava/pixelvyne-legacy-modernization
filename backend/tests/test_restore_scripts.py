"""deploy/restore.sh, upgrade.sh and backup.sh, run for real against a throwaway PostgreSQL server.

No Docker: a small stand-in for the docker command runs what the scripts would run in a container.
PostgreSQL, the backups, the migrations, pg_hba.conf, the refused connections and the temporary
account are real, and so is Celery's side of the job cleanup. Containers starting and stopping, their
health, the worker and Redis are only acted, so these tests say nothing about them. The server is the
tests' own, in a temporary folder: neither PV_TEST_ADMIN_URL nor any existing database is used.
"""
import fcntl
import json
import os
import secrets
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

if sys.platform != "linux":
    pytest.skip("the scripts run on a Linux server", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ("backup.sh", "maintenance-lock.sh", "restore.sh", "upgrade.sh")
if not (ROOT / "deploy" / "restore.sh").exists():
    pytest.skip("deploy/ is not in this checkout (the api image)", allow_module_level=True)

BIN = next((p for p in (Path("/usr/lib/postgresql/16/bin"), Path(shutil.which("initdb") or "/none").parent)
            if (p / "initdb").exists()), None)
AS_SERVER = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []      # initdb refuses to run as root

DOCKER = r"""#!/usr/bin/env bash
# docker, as far as the scripts use it. Every call is written to $STATE/calls.
echo "$*" | head -n 1 >> "$STATE/calls"
if [ -e "$STATE/fail-call" ] && [[ $* == *"$(cat "$STATE/fail-what")"* ]]; then       # the nth call of a kind fails
  n=$(cat "$STATE/fail-call"); echo $((n - 1)) > "$STATE/fail-call"
  [ "$n" != 1 ] || { echo "the server does not answer" >&2; exit 1; }
fi
app() { cd "$BACKEND" && exec "$@"; }
if [ "$1" != compose ]; then
  case "$1 ${2:-}" in
    "context inspect") echo "$ENDPOINT" ;;
    "exec "*-api) export APP_DATABASE_URL=$(cat "$STATE/checker"); shift 2; app "$@" ;;
    "inspect "*) if [ -e "$STATE/unhealthy" ]; then echo "exited unhealthy"; else echo "running healthy"; fi ;;
  esac
  exit 0
fi
shift 5; verb=$1; shift                      # compose -f FILE --env-file FILE
case $verb in exec|run) ;; *) exit 0 ;; esac
name=""; entry=()
while [[ $1 == -* ]]; do
  case $1 in
    --name) name=$2; shift ;;
    --entrypoint) entry=("$2"); shift ;;
    -u) shift ;;
    -e) case $2 in *=*) export "${2?}" ;; esac; shift ;;
  esac
  shift
done
service=$1; shift
case $name in
  *-api) echo "$APP_DATABASE_URL" | sed "s/@app-db:5432/@127.0.0.1:$PGPORT/" > "$STATE/checker"
         [ ! -e "$STATE/crash" ] || { rm "$STATE/crash"; kill -9 "$PPID"; } ;;
esac
[ -z "$name" ] || exit 0
case "$service $*" in
  "app-db df "*) exec df -Pk "$PGDATA" ;;
  "app-db pg_dump "*) [ ! -e "$STATE/dump-fails" ] || { echo half; exit 1; }
                      [ ! -e "$STATE/slow-dump" ] || sleep 2; exec "$@" ;;
  "app-db "*) exec "${entry[@]}" "$@" ;;
  *"inspect ping"*) exit 0 ;;
  *celery_app*) [ -e "$STATE/redis" ] || exit 0; export REDIS_URL=$(cat "$STATE/redis"); app "$@" ;;
  *) export APP_DATABASE_URL=$SITE_URL; app "$@" ;;
esac
"""


class Server:
    """One hosted stack: the scripts, their stand-in for Docker, and a PostgreSQL server of its own."""

    def __init__(self, folder: Path):
        self.folder, self.data, self.state = folder, folder / "data", folder / "state"
        self.state.mkdir()
        (folder / "deploy").mkdir()
        for script in SCRIPTS:
            if (ROOT / "deploy" / script).exists():
                shutil.copy(ROOT / "deploy" / script, folder / "deploy" / script)
        (folder / "bin").mkdir()
        (folder / "bin" / "docker").write_text(DOCKER, encoding="utf-8")
        (folder / "bin" / "docker").chmod(0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = str(s.getsockname()[1])
        password = secrets.token_hex(8)
        self.url = f"postgresql+psycopg://pixelvyne:{password}@127.0.0.1:{port}/pixelvyne"
        self.project = f"pvtest-{secrets.token_hex(4)}"
        self.env = {**os.environ, "PATH": f"{folder / 'bin'}:{Path(sys.executable).parent}:{BIN}:{os.environ['PATH']}",
                    "PGHOST": str(folder), "PGPORT": port, "PGDATA": str(self.data), "STATE": str(self.state),
                    "BACKEND": str(ROOT / "backend"), "SITE_URL": self.url, "COMPOSE_PROJECT_NAME": self.project,
                    "ENDPOINT": "unix:///var/run/docker.sock", "PYTHONDONTWRITEBYTECODE": "1"}
        (folder / "password").write_text(password, encoding="utf-8")
        if AS_SERVER:
            shutil.chown(folder, "postgres")
        self._server("initdb", "-D", self.data, "-U", "pixelvyne", f"--pwfile={folder / 'password'}",
                     "--auth-local=trust", "--auth-host=scram-sha-256", "--encoding=UTF8", "--locale=C", "-N")
        self._server("pg_ctl", "-D", self.data, "-w", "-l", folder / "log", "-o",
                     f"-k {folder} -p {port} -c listen_addresses=127.0.0.1 -c fsync=off", "start")
        self.hba = (self.data / "pg_hba.conf").read_text(encoding="utf-8")
        for name, revision in (("model_old", "0003"), ("model_new", "head")):
            self.sql(f"CREATE DATABASE {name}")
            subprocess.run([Path(sys.executable).parent / "alembic", "upgrade", revision], cwd=ROOT / "backend", check=True,
                           capture_output=True, env={**self.env, "APP_DATABASE_URL": self.url.rpartition("/")[0] + f"/{name}"})
            self.sql("INSERT INTO projects (id, name, source_dialect, target_dialect, status) "
                     f"VALUES (gen_random_uuid(), 'from {name}', 'oracle', 'postgresql', 'new')", name)
        self.backup = folder / "old.dump"
        subprocess.run([BIN / "pg_dump", "-U", "pixelvyne", "-Fc", "-f", self.backup, "model_old"], env=self.env, check=True)

    def _server(self, program, *args):
        subprocess.run([*AS_SERVER, BIN / program, *args], check=True, stdout=subprocess.DEVNULL)

    def stop(self):
        self._server("pg_ctl", "-D", self.data, "-m", "immediate", "stop")

    def reset(self):
        for name in self.databases():
            self.sql(f"DROP DATABASE {name} WITH (FORCE)")
        self.sql("DROP TABLE IF EXISTS pv_restore")
        self.sql("DROP ROLE IF EXISTS pv_restore_check")
        for left in self.data.glob("pg_hba.conf.*"):
            left.unlink()
        (self.data / "pg_hba.conf").write_text(self.hba, encoding="utf-8")
        self.sql("SELECT pg_reload_conf()")
        self.sql("CREATE DATABASE pixelvyne TEMPLATE model_new")
        for left in self.state.iterdir():
            left.unlink()
        shutil.rmtree(self.folder / "deploy" / "backups", ignore_errors=True)

    def sql(self, statement, database="postgres"):
        done = subprocess.run([BIN / "psql", "-U", "pixelvyne", "-d", database, "-XAtqc", statement],
                              env=self.env, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def databases(self):
        return self.sql("SELECT datname FROM pg_database WHERE datname LIKE 'pixelvyne%' ORDER BY datname").split()

    def projects(self, database="pixelvyne"):
        return self.sql("SELECT string_agg(name, ',' ORDER BY name) FROM projects", database)

    def grant(self, statement, database="pixelvyne"):
        self.sql(f"DO $$ BEGIN CREATE ROLE pv_reporting; EXCEPTION WHEN duplicate_object THEN END $$; {statement}", database)

    def run(self, script, *args, answer="", **env):
        done = subprocess.run(["bash", self.folder / "deploy" / script, *map(str, args)], input=answer, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300, env={**self.env, **env})
        return done.returncode, done.stdout

    def restore(self, file=None):
        return self.run("restore.sh", file or self.backup, answer="RESTORE\n")

    def calls(self):
        calls = self.state / "calls"
        return calls.read_text(encoding="utf-8") if calls.exists() else ""

    def connect(self):
        """What the application gets when it connects over the network: "accepted" or the refusal."""
        import psycopg
        try:
            psycopg.connect(self.url.replace("+psycopg", ""), connect_timeout=10).close()
            return "accepted"
        except psycopg.OperationalError as refused:
            return str(refused)

    def assert_open_and_clean(self):
        """Nothing of a restore is left: the file is as it was, and so are the accounts and the record."""
        assert (self.data / "pg_hba.conf").read_text(encoding="utf-8") == self.hba
        assert not (self.data / "pg_hba.conf.pv-fenced").exists()
        assert self.sql("SELECT to_regclass('pv_restore') IS NULL AND to_regrole('pv_restore_check') IS NULL") == "t"
        assert self.connect() == "accepted"


@pytest.fixture(scope="module")
def server():
    if BIN is None:
        reason = "the server programs of version 16 (initdb, postgres) are not installed"
        if os.getenv("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    folder = Path(tempfile.mkdtemp(prefix="pv-restore-"))
    folder.chmod(0o755)
    stack = None
    try:
        stack = Server(folder)
        yield stack
    finally:
        if (folder / "data" / "postmaster.pid").exists():
            subprocess.run([*AS_SERVER, BIN / "pg_ctl", "-D", folder / "data", "-m", "immediate", "stop"],
                           stdout=subprocess.DEVNULL, check=False)
        if stack:
            Path(f"/run/lock/{stack.project}-maintenance.lock").unlink(missing_ok=True)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def stack(server):
    server.reset()
    return server


# ------------------------------------------------------------------ the defect

def test_a_backup_older_than_the_users_table_is_restored_and_can_be_undone(stack):
    """The old script restored over the live tables, which left "users" there, so the migration to 0004 failed."""
    head = stack.sql("SELECT version_num FROM alembic_version", "pixelvyne")
    code, out = stack.restore()
    assert code == 0, out
    assert stack.projects() == "from model_old"
    assert stack.sql("SELECT version_num FROM alembic_version", "pixelvyne") == head
    assert "PUBLIC does not have" not in out
    stack.assert_open_and_clean()
    (previous,) = [d for d in stack.databases() if d.startswith("pixelvyne_before_restore_")]

    code, out = stack.run("restore.sh", "--undo", answer="UNDO\n")
    assert code == 0, out
    assert stack.projects() == "from model_new"
    assert previous not in stack.databases()
    stack.assert_open_and_clean()


def test_a_damaged_backup_changes_nothing(stack):
    damaged = stack.folder / "damaged.dump"
    whole = stack.backup.read_bytes()
    damaged.write_bytes(whole[: len(whole) // 2])
    code, out = stack.restore(damaged)
    assert code != 0 and "the platform database was not changed" in out
    assert stack.databases() == ["pixelvyne"] and stack.projects() == "from model_new"
    assert " stop " not in stack.calls()                  # the site was never closed
    stack.assert_open_and_clean()


# ------------------------------------------------------------------ failed checks and interruptions

def test_failed_checks_go_back_to_the_untouched_database_and_keep_the_jobs(stack):
    (stack.state / "unhealthy").touch()
    code, out = stack.restore()
    assert code == 1 and "the site runs on the previous database again, unchanged" in out
    assert stack.projects() == "from model_new"
    (failed,) = [d for d in stack.databases() if d != "pixelvyne"]
    assert failed.startswith("pixelvyne_failed_")
    assert "jobs" not in out and "import json, sys" not in stack.calls()
    stack.assert_open_and_clean()


def _interrupted(stack):
    (stack.state / "crash").touch()
    code, out = stack.restore()
    assert code == -signal.SIGKILL, out
    (stack.state / "calls").unlink()


def test_a_killed_restore_stays_closed_until_resume_finishes_it(stack):
    _interrupted(stack)
    refusal = stack.connect()
    assert "pg_hba.conf rejects connection" in refusal and 'database "pixelvyne"' in refusal
    for script, args in (("backup.sh", ()), ("upgrade.sh", ()), ("restore.sh", (stack.backup,))):
        code, out = stack.run(script, *args, answer="RESTORE\n")
        assert code != 0 and "deploy/restore.sh --resume" in out, script
    assert not list((stack.folder / "deploy").glob("backups/*"))

    code, out = stack.run("restore.sh", "--resume")
    assert code == 0, out
    assert stack.projects() == "from model_old"
    stack.assert_open_and_clean()


def test_records_that_disagree_keep_the_site_closed(stack):
    _interrupted(stack)
    stack.sql("DROP TABLE pv_restore")
    fenced, databases = (stack.data / "pg_hba.conf").read_text(encoding="utf-8"), stack.databases()
    code, out = stack.run("restore.sh", "--resume")
    assert code == 1 and "the records of the unfinished restore disagree" in out
    assert (stack.data / "pg_hba.conf").read_text(encoding="utf-8") == fenced and stack.databases() == databases
    assert "pg_hba.conf rejects connection" in stack.connect()
    assert not [c for c in stack.calls().splitlines() if " up " in c and c.endswith((" api", " worker", " web"))]


def test_an_administrators_restrictions_survive_a_restore(stack):
    """A backup does not hold the rights of the database itself. A new database would let everyone connect."""
    stack.sql("REVOKE CONNECT, TEMPORARY ON DATABASE pixelvyne FROM PUBLIC")
    code, out = stack.restore()
    assert code == 0, out
    assert stack.projects() == "from model_old"
    assert stack.sql("SELECT count(*) FROM pg_database, aclexplode(datacl) WHERE datname = 'pixelvyne' AND grantee = 0") == "0"
    assert "TEMPORARY on the database" in out             # and the report says so, in case nobody meant it


def test_rights_that_a_backup_brings_back_need_a_yes(stack):
    """An administrator took a right away after the backup was made. Rights of tables come from the backup."""
    stack.grant("GRANT SELECT ON users TO pv_reporting")
    assert stack.run("backup.sh")[0] == 0
    (backup,) = (stack.folder / "deploy" / "backups").iterdir()
    stack.sql("REVOKE SELECT ON users FROM pv_reporting; REVOKE EXECUTE ON FUNCTION lo_create(oid) FROM PUBLIC", "pixelvyne")
    allowed = "SELECT has_table_privilege('pv_reporting', 'users', 'SELECT')"
    for answer in ("RESTORE\n", "RESTORE\nyes\n"):
        code, out = stack.run("restore.sh", backup, answer=answer)
        assert code == 1 and "the platform database was not changed" in out
        listed = [line for line in out.splitlines() if " on " in line and " to " in line and line.split()[0].isupper()]
        assert listed == ["EXECUTE on function lo_create(oid) to PUBLIC", "SELECT on users to pv_reporting"]
        assert stack.sql(allowed, "pixelvyne") == "f" and stack.databases() == ["pixelvyne"]
        assert " stop " not in stack.calls()
    code, out = stack.run("restore.sh", backup, answer="RESTORE\nRIGHTS\n")
    assert code == 0 and stack.sql(allowed, "pixelvyne") == "t", out

    stack.sql("REVOKE SELECT ON users FROM pv_reporting", "pixelvyne")       # the same on the way back
    stack.grant("GRANT SELECT ON projects TO pv_reporting", "pixelvyne")
    code, out = stack.run("restore.sh", "--undo", answer="UNDO\n")
    assert code == 0, out                                                     # fewer rights need no yes
    assert stack.sql(allowed, "pixelvyne") == "f"


def test_an_undo_that_gives_rights_back_needs_a_yes(stack):
    stack.grant("GRANT SELECT ON users TO pv_reporting")
    code, out = stack.restore()
    assert code == 0, out
    code, out = stack.run("restore.sh", "--undo", answer="UNDO\n")
    assert code == 1 and "SELECT on users to pv_reporting" in out and "nothing was swapped" in out
    assert stack.projects() == "from model_old" and stack.connect() == "accepted"
    code, out = stack.run("restore.sh", "--undo", answer="UNDO\nRIGHTS\n")
    assert code == 0 and stack.projects() == "from model_new", out


def test_a_question_nobody_answers_does_not_hold_the_lock_for_ever(stack):
    waiting = subprocess.Popen(["bash", stack.folder / "deploy" / "restore.sh", stack.backup], stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**stack.env, "RESTORE_ANSWER_SECONDS": "1"})
    assert waiting.wait(30) == 1
    assert stack.databases() == ["pixelvyne"]


# ------------------------------------------------------------------ an answer that fails is not a "no"

READS = '-v block='                 # every reading of the records
MARKED = 'pg_hba.conf.pv-exposed"; then'      # the look at the kept file


@pytest.mark.parametrize("known", ["exposed", "accepted"])
def test_no_failed_reading_sends_a_restored_database_back(stack, known):
    """The checks fail, and one reading of the records does too, each in turn. Work may be in the restored database."""
    turn, asked = 0, True
    while asked:
        turn += 1
        stack.reset()
        _interrupted(stack)
        if known == "exposed":
            (stack.data / "pg_hba.conf").write_text(stack.hba, encoding="utf-8")
            stack.sql("SELECT pg_reload_conf()")
        else:
            stack.sql("UPDATE pv_restore SET record = record || ' accepted=yes'")
        stack.sql("UPDATE projects SET name = 'new work'", "pixelvyne")
        (stack.state / "unhealthy").touch()
        (stack.state / "fail-what").write_text(READS, encoding="utf-8")
        (stack.state / "fail-call").write_text(str(turn), encoding="utf-8")
        code, out = stack.run("restore.sh", "--resume")
        asked = int((stack.state / "fail-call").read_text(encoding="utf-8")) < 1
        assert stack.projects() == "new work", f"reading {turn}: {out}"
        assert "going back to" not in out and not [d for d in stack.databases() if "failed" in d], f"reading {turn}: {out}"
        assert code != 0 or known == "accepted", f"reading {turn}: {out}"
    assert turn > 4


def test_a_failed_look_at_the_kept_file_is_not_a_no(stack):
    """pg_hba.conf.pv-exposed says that the fence was damaged for a while, and that writes were possible."""
    _interrupted(stack)
    (stack.data / "pg_hba.conf.pv-exposed").touch()
    (stack.state / "unhealthy").touch()
    (stack.state / "fail-what").write_text(MARKED, encoding="utf-8")
    (stack.state / "fail-call").write_text("1", encoding="utf-8")
    code, out = stack.run("restore.sh", "--resume")
    assert code == 1 and "does not answer" in out and stack.projects() == "from model_old"
    code, out = stack.run("restore.sh", "--resume")
    assert code == 1 and "Nothing is undone automatically" in out and stack.projects() == "from model_old"


# ------------------------------------------------------------------ one at a time, and backups

@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "upgrade.sh"])
def test_nothing_starts_while_another_one_runs(stack, script):
    with open(f"/run/lock/{stack.project}-maintenance.lock", "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = stack.run(script, stack.backup, answer="RESTORE\n", BACKUP_LOCK_SECONDS="1")
    assert code == 75 and "Nothing was done" in out
    assert "compose" not in stack.calls()


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "upgrade.sh"])
def test_a_remote_docker_is_refused(stack, script):
    code, out = stack.run(script, stack.backup, answer="RESTORE\n", ENDPOINT="ssh://elsewhere")
    assert code == 1 and "Run this on the server itself" in out
    assert "compose" not in stack.calls()


def test_upgrade_takes_a_private_backup_under_its_own_lock(stack):
    code, out = stack.run("upgrade.sh")
    assert code == 0, out
    (backup,) = (stack.folder / "deploy" / "backups").iterdir()
    assert backup.suffix == ".dump" and backup.stat().st_mode & 0o777 == 0o600
    code, out = stack.restore(backup)
    assert code == 0, out


def test_a_failed_backup_leaves_no_file(stack):
    (stack.state / "dump-fails").touch()
    code, _ = stack.run("backup.sh")
    assert code != 0 and not list((stack.folder / "deploy" / "backups").iterdir())


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "upgrade.sh"])
def test_a_replaced_lock_file_does_not_let_a_second_one_in(stack, script):
    """Whoever deletes the lock file leaves the running script holding a file nobody else can find."""
    path = Path(f"/run/lock/{stack.project}-maintenance.lock")
    with open(path, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path.unlink()
        code, out = stack.run(script, stack.backup, answer="RESTORE\n", BACKUP_LOCK_SECONDS="1")
    assert code == 75 and "Nothing was done" in out
    assert "compose" not in stack.calls()


def test_of_scripts_started_together_only_one_runs(stack):
    command = ["bash", stack.folder / "deploy" / "backup.sh"]
    (stack.state / "slow-dump").touch()
    started = [subprocess.Popen(command, env={**stack.env, "BACKUP_LOCK_SECONDS": "0"}, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL) for _ in range(6)]
    assert sorted(p.wait(60) for p in started) == [0, 75, 75, 75, 75, 75]


# ------------------------------------------------------------------ the jobs in Redis

SEP = "\x06\x16"                  # how kombu joins the parts of a binding and the priorities of a queue


class Redis(socketserver.ThreadingTCPServer):
    """As much of Redis as the job cleanup uses, so that Celery's own code decides what belongs to whom."""
    daemon_threads = True

    def __init__(self, data):
        self.data = data
        super().__init__(("127.0.0.1", 0), Redis.Client)

    def answer(self, command, key=None, *args):
        have, name = self.data, command.decode().upper()
        if name == "PING":
            return "PONG"
        if name == "HGETALL":
            return [part for item in have.get(key, {}).items() for part in item]
        if name == "SMEMBERS":
            return list(have.get(key, ()))
        if name in ("HLEN", "LLEN"):
            return len(have.get(key, ()))
        if name == "DEL":
            return int(have.pop(key, None) is not None)
        if name in ("HDEL", "ZREM"):
            return sum(have.get(key, {}).pop(a, None) is not None for a in args)
        return "OK" if name in ("CLIENT", "SELECT") else ValueError(f"unknown command '{name}'")

    class Client(socketserver.StreamRequestHandler):
        def handle(self):
            queued = None
            while line := self.rfile.readline():
                command = []
                for _ in range(int(line[1:])):
                    size = int(self.rfile.readline()[1:])
                    command.append(self.rfile.read(size + 2)[:-2])
                if command[0].upper() == b"MULTI":
                    queued = []
                    self.reply("OK")
                elif command[0].upper() == b"EXEC":
                    self.reply([self.server.answer(*c) for c in queued])
                    queued = None
                elif queued is not None:
                    queued.append(command)
                    self.reply("QUEUED")
                else:
                    self.reply(self.server.answer(*command))

        def reply(self, value):
            self.wfile.write(self.encoded(value))

        def encoded(self, value):
            if isinstance(value, list):
                return b"*%d\r\n" % len(value) + b"".join(map(self.encoded, value))
            if isinstance(value, bytes):
                return b"$%d\r\n%s\r\n" % (len(value), value)
            return (f":{value}" if isinstance(value, int) else f"-ERR {value}" if isinstance(value, ValueError)
                    else f"+{value}").encode() + b"\r\n"


def test_only_the_platforms_own_jobs_are_discarded(stack):
    """Every Celery application on one Redis database keeps its interrupted jobs under the same key."""
    message = {"body": "", "headers": {}, "properties": {}}
    ours = {"direct": [message, "", "celery"], "by exchange": [message, "celery", "celery"],
            "unreadable task": ["garbage", "", "celery"]}
    others = {"longer name": [message, "", "celery2"], "with a dash": [message, "", "celery-other"],
              "other case": [message, "", "Celery"], "shorter name": [message, "", "celer"], "no name": [message, "", None],
              "same key, other exchange": [message, "other", "celery"], "same key, topic exchange": [message, "events", "celery"],
              "same key, exchange without queues": [message, "gone", "celery"], "unreadable task elsewhere": ["garbage", "", "other"]}
    broken = {"nested": b"[" * 100_000, "not JSON": b"celery", "not text": b"\xff\xfe", "empty": b"", "null": b"null", "number": b"1",
              "too short": b'["", "celery"]', "too long": b'[{}, "", "celery", ""]', "a list as key": b'[{}, "", ["celery"]]',
              "broken binding": b'[{}, "damaged", "celery"]'}
    entries = {k.encode(): json.dumps(v).encode() for k, v in {**ours, **others}.items()} | {k.encode(): v for k, v in broken.items()}
    waiting = ["celery2", "celery-other", "Celery", "celer", "celery:3", f"celery2{SEP}3", "other"]
    data = {b"unacked": entries, b"unacked_index": dict.fromkeys(entries, b"1"), b"unacked_mutex": [b"1"],
            b"celery": [b"1", b"2"], f"celery{SEP}3".encode(): [b"3"], **{name.encode(): [b"x"] for name in waiting}}
    for exchange, binding in {"celery": ("celery", "", "celery"), "other": ("celery", "", "other"),
                              "events": ("#", "^.*?$", "events"), "damaged": ("celery",)}.items():
        data[f"_kombu.binding.{exchange}".encode()] = {SEP.join(binding).encode()}
    with Redis(data) as redis:
        threading.Thread(target=redis.serve_forever, daemon=True).start()
        (stack.state / "redis").write_text(f"redis://127.0.0.1:{redis.server_address[1]}/0", encoding="utf-8")
        # an unreadable entry stops the worker once it is due again, so the restore does not begin with one there
        code, out = stack.restore()
        assert code == 1 and "that no worker can read" in out and "Unreadable job entries" in out
        assert " stop " not in stack.calls() and stack.databases() == ["pixelvyne"]
        assert set(data[b"unacked"]) == set(entries) and data[b"celery"] == [b"1", b"2"]
        # one that turns up later is left alone, like the jobs of others
        for name in broken:
            del entries[name.encode()]
        (stack.state / "crash").touch()
        assert stack.restore()[0] == -signal.SIGKILL
        entries |= {k.encode(): v for k, v in broken.items()}
        data[b"unacked"] = entries
        code, out = stack.run("restore.sh", "--resume")
        redis.shutdown()
    assert code == 0, out
    kept = {k.encode() for k in {**others, **broken}}
    assert set(data[b"unacked"]) == kept and set(data[b"unacked_index"]) == kept
    assert not [k for k in data if k in (b"celery", f"celery{SEP}3".encode())]
    assert all(data[name.encode()] == [b"x"] for name in waiting) and b"unacked_mutex" in data
    assert "3 waiting and 3 interrupted jobs of the replaced database were discarded" in out
    assert f"{len(others)} jobs in progress of other applications" in out and f"{len(broken)} unreadable entries" in out
