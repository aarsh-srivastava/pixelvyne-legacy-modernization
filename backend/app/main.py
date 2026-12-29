"""FastAPI entry point."""
from fastapi.openapi.utils import get_openapi
import redis
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.security.body_limit import BodyLimit
from app.api.auth import router as auth_router
from app.api.projects import router as projects_router
from app.api.fixes import router as fixes_router
from app.api.runs import router as runs_router
from app.config import settings
from app.database import revision
from app.database.session import engine
from app.orchestration.router import router as jobs_router
from app.observability import setup_logging
from app.security.auth import access
from app.upload_schema import upload_schema, warn_about_placeholder

upload_schema(settings)            # an ORACLE_USER no run could use stops the API here
setup_logging()
warn_about_placeholder(settings)

app = FastAPI(
    title="PixelVyne Modernize",
    version=__version__,
    description="Agentic Oracle -> PostgreSQL migration with verified functional equivalence.",
)

app.add_middleware(BodyLimit)      # added first, so it runs inside CORS: a 413 still carries CORS headers
app.add_middleware(revision.SchemaGuard, engine=lambda: engine)   # inside CORS too
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Every route but health and sign-in needs a session (when logins are on): reading needs the
# viewer role, anything that changes something the engineer role (app/security/auth.py).
_signed_in = [Depends(access)]
app.include_router(auth_router)
app.include_router(projects_router, dependencies=_signed_in)
app.include_router(runs_router, dependencies=_signed_in)
app.include_router(fixes_router, dependencies=_signed_in)
app.include_router(jobs_router, dependencies=_signed_in)


@app.get("/api/v1/health", tags=["health"])
def health() -> dict:
    """Liveness plus a quick check of what the API needs. Always 200 while the API
    answers ("status" says ok or degraded); readiness, for healthchecks, is /api/v1/health/ready."""
    return _health()


@app.get("/api/v1/health/ready", tags=["health"])
def ready() -> JSONResponse:
    """Readiness: the same checks, but 503 unless the app database and Redis both answer and the
    database is at this code's revision, so a container healthcheck (docker-compose) never calls the
    API healthy while its database is down or needs a migration (app/database/revision.py)."""
    body = _health()
    return JSONResponse(body, status_code=200 if body["status"] == "ok" else 503)


def _health() -> dict:
    checks: dict[str, str] = {}
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["app_db"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["app_db"] = f"error: {exc.__class__.__name__}"
        checks["schema"] = "not checked"      # a second try would double the wait for an answer
    else:
        checks["schema"] = revision.check(engine).message
    try:
        redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2).ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc.__class__.__name__}"
    overall = "ok" if all(v == "ok" for v in checks.values()) else "degraded"
    return {"status": overall, "version": __version__, "checks": checks}
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )

    # Use OpenAPI 3.0 file-upload representation for Swagger UI.
    schema["openapi"] = "3.0.3"

    upload_schema = schema.get("components", {}).get("schemas", {}).get(
        "Body_upload_files_api_v1_projects__project_id__files_post"
    )

    if upload_schema:
        files_schema = upload_schema["properties"]["files"]
        files_schema["items"]["format"] = "binary"
        files_schema["items"].pop("contentMediaType", None)

    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi
