"""The Wednesday demo flow, end to end over HTTP: the safety net if the screens fail.

Does exactly what a user does in the web app, against the running API and worker:
create a project, upload the sample's Oracle files, start a migration, follow it until it ends,
print the outcome per object, and download the report (HTML and JSON).

    docker compose run --rm api alembic upgrade head    # the first time, and after a new revision
    docker compose up -d            # app-db, target-db, redis, api, worker (and oracle, which the
                                    # worker waits for; the demo itself uses recorded answers)
    python scripts/demo_e2e.py                      # API at http://localhost:8000
    python scripts/demo_e2e.py --api http://localhost:8000 --out reports/demo

With logins on (any PV_ENV but development), set PV_EMAIL and PV_PASSWORD first: the script
signs in with them (the password is read from the environment, never from the command line).

Exit codes: 0 the run completed; 1 the run failed (its error is printed); 2 the API refused a
step or is not reachable; 3 the run did not finish within --timeout seconds.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8000", help="the API's base URL")
    parser.add_argument("--folder", type=Path, default=ROOT / "samples" / "oracle", help="the .sql files to upload")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "demo", help="where to save the reports")
    parser.add_argument("--timeout", type=float, default=300, help="seconds to wait for the run to finish")
    args = parser.parse_args(argv)

    files = sorted(args.folder.glob("*.sql"))
    if not files:
        print(f"No .sql files in {args.folder}.")
        return 2
    with httpx.Client(base_url=args.api.rstrip("/"), timeout=30) as api:
        try:
            health = api.get("/api/v1/health").json()
        except httpx.HTTPError as exc:
            print(f"The API is not reachable at {args.api} ({type(exc).__name__}). Is the stack running?")
            return 2
        print(f"API {health.get('status')}: {health.get('checks')}")
        if os.getenv("PV_EMAIL"):
            signed = api.post("/api/v1/auth/login", json={"email": os.environ["PV_EMAIL"],
                                                          "password": os.getenv("PV_PASSWORD", "")})
            if signed.status_code != 200:
                return _refused("sign in", signed)
            print(f"Signed in as {signed.json()['email']} ({signed.json()['role']})")

        project = api.post("/api/v1/projects", json={"name": f"Demo {time.strftime('%d %b %H:%M')}"})
        if project.status_code != 201:
            return _refused("create the project", project)
        project_id = project.json()["id"]
        print(f"1. Project {project_id}")

        upload = api.post(f"/api/v1/projects/{project_id}/files",
                          files=[("files", (p.name, p.read_bytes(), "text/plain")) for p in files])
        if upload.status_code not in (200, 201):
            return _refused("upload the files", upload)
        print(f"2. Uploaded {len(files)} files: {', '.join(p.name for p in files)}")

        started = api.post(f"/api/v1/projects/{project_id}/runs")
        if started.status_code != 202:
            return _refused("start the migration", started)
        run_id = started.json()["run_id"]
        print(f"3. Migration started: run {run_id}")

        deadline, last = time.monotonic() + args.timeout, None
        while True:
            run = api.get(f"/api/v1/runs/{run_id}").json()
            line = f"   {run['status']:9} {run['progress']:3}%  {run.get('stage') or ''}"
            if line != last:
                print(line, flush=True)
                last = line
            if run["status"] in ("completed", "failed", "cancelled"):
                break
            if time.monotonic() > deadline:
                print(f"The run did not finish within {args.timeout:.0f} s (still {run['status']}).")
                return 3
            time.sleep(1)

        if run["status"] != "completed":
            print(f"4. The run {run['status']}: {run['error']}")
            return 1
        result = run["result"]
        counts = result["metrics"]["objects"]
        print(f"4. Completed ({result['status']}, Oracle answers {result['oracle_answers']}): "
              + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in counts.items() if n))
        for outcome in result["objects"]:
            why = f"  ({outcome['reason']})" if outcome.get("reason") else ""
            print(f"   {outcome['status']:20} {outcome['object_id']}{why[:110]}")
        for ticket in result["tickets"]:
            print(f"   ticket: {ticket['object_id']}")

        args.out.mkdir(parents=True, exist_ok=True)
        for fmt in ("html", "json"):
            report = api.get(f"/api/v1/runs/{run_id}/report", params={"format": fmt})
            if report.status_code == 200:
                path = args.out / f"pixelvyne-run-{run_id}.{fmt}"
                path.write_bytes(report.content)
                print(f"5. Report saved: {path}")
            else:
                print(f"5. No {fmt} report: {report.json().get('detail')}")
    return 0


def _refused(step: str, response: httpx.Response) -> int:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = response.text[:200]
    print(f"Could not {step}: HTTP {response.status_code}: {detail}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
