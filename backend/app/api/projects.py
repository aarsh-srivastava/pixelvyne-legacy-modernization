"""Projects and legacy source upload."""

import uuid
from collections import Counter

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, undefer

from app.api.schemas import ProjectCreate, ProjectOut, SchemaMapOut, SchemaMapUpdate, SourceFileDetail, SourceFileOut
from app.config import settings
from app.database.models import Project, SourceFile
from app.database.session import get_db
from app.ingestion.upload import MAX_FILES, UploadError, extract_files
from app.schema.schema_map import SchemaMapError, upload_schema, validate_schema_map
from app.security.auth import Actor, audit, current_actor

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


def _project_or_404(db: Session, project_id: uuid.UUID) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


def _with_count(db: Session, project: Project) -> ProjectOut:
    count = db.scalar(select(func.count()).where(SourceFile.project_id == project.id))
    out = ProjectOut.model_validate(project)
    out.file_count = count or 0
    return out


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(body: ProjectCreate, request: Request, db: Session = Depends(get_db),
                   actor: Actor = Depends(current_actor)) -> ProjectOut:
    project = Project(**body.model_dump())
    db.add(project)
    db.commit()
    db.refresh(project)
    audit(db, actor, "project_created", target_type="project", target_id=project.id,
          detail={"name": project.name}, request=request)
    return _with_count(db, project)


@router.get("", response_model=list[ProjectOut])
def list_projects(db: Session = Depends(get_db)) -> list[ProjectOut]:
    projects = db.scalars(select(Project).order_by(Project.created_at.desc())).all()
    return [_with_count(db, p) for p in projects]


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: uuid.UUID, db: Session = Depends(get_db)) -> ProjectOut:
    return _with_count(db, _project_or_404(db, project_id))


def _schema_map_out(project: Project) -> SchemaMapOut:
    return SchemaMapOut(schema_map=project.schema_map, version=project.schema_map_version,
                        upload_schema=upload_schema())


@router.get("/{project_id}/schema-map", response_model=SchemaMapOut)
def get_schema_map(project_id: uuid.UUID, db: Session = Depends(get_db)) -> SchemaMapOut:
    """The project's schema map: which PostgreSQL schema each Oracle schema becomes. Viewers may read it."""
    return _schema_map_out(_project_or_404(db, project_id))


@router.put("/{project_id}/schema-map", response_model=SchemaMapOut)
def put_schema_map(project_id: uuid.UUID, body: SchemaMapUpdate, request: Request, db: Session = Depends(get_db),
                   actor: Actor = Depends(current_actor)) -> SchemaMapOut:
    """Replace the map (engineers; the router's rule). 422 lists every problem; 409 if the map changed
    since ``version`` was read. Runs already created keep their snapshot; the next run uses this map."""
    project = _project_or_404(db, project_id)
    try:
        new_map = validate_schema_map(body.schema_map)
    except SchemaMapError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"problems": exc.problems}) from None
    before = dict(project.schema_map)
    changed = db.execute(
        update(Project)
        .where(Project.id == project_id, Project.schema_map_version == body.version)
        .values(schema_map=new_map, schema_map_version=Project.schema_map_version + 1)
        .execution_options(synchronize_session=False)
    ).rowcount
    if not changed:                       # one conditional UPDATE: of two concurrent changes, one wins
        db.rollback()
        db.refresh(project)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"The schema map changed since version {body.version} was read (it is now version "
                            f"{project.schema_map_version}). Reload it and apply your change again.")
    db.commit()
    db.refresh(project)
    audit(db, actor, "schema_map_changed", target_type="project", target_id=project.id,
          detail={"before": before, "after": new_map, "version": project.schema_map_version}, request=request)
    return _schema_map_out(project)


@router.post(
    "/{project_id}/files",
    response_model=list[SourceFileOut],
    status_code=status.HTTP_201_CREATED,
)
def upload_files(
    project_id: uuid.UUID,
    request: Request,
    files: list[UploadFile] = File(..., description="SQL scripts or a ZIP of them"),
    db: Session = Depends(get_db),
    actor: Actor = Depends(current_actor),
) -> list[SourceFile]:
    """Upload legacy scripts. Re-uploading a path replaces that file's content."""
    project = _project_or_404(db, project_id)
    limit = settings.MAX_UPLOAD_MB * 1_048_576

    # MAX_UPLOAD_MB bounds the whole request, not just each file (audit of 10 Dec, M2): what is
    # read is capped by what is left of the budget, so one request cannot pull more than the limit
    # into memory, and the unpacked total of all its files is capped too.
    extracted = []
    received = unpacked = 0
    for upload in files:
        data = upload.file.read(limit - received + 1)
        if len(data) > limit:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"{upload.filename} is larger than {settings.MAX_UPLOAD_MB} MB",
            )
        received += len(data)
        if received > limit:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"This upload is larger than {settings.MAX_UPLOAD_MB} MB in total. "
                "Upload the files in smaller batches. Nothing was saved.",
            )
        try:
            files_here = extract_files(upload.filename or "", data, limit)
        except UploadError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        unpacked += sum(item.size_bytes for item in files_here)
        if unpacked > limit:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"The files in this upload add up to more than {settings.MAX_UPLOAD_MB} MB once unpacked. "
                "Upload them in smaller batches. Nothing was saved.",
            )
        extracted.extend(files_here)
        if len(extracted) > MAX_FILES:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"This upload has more than {MAX_FILES:,} SQL files. Upload them in smaller batches. Nothing was saved.",
            )

    # Two files of one upload with the same path (a.sql and ./a.sql in a ZIP, or one file chosen
    # twice) would be saved one over the other, and the first one's objects silently lost.
    repeated = sorted(path for path, count in Counter(item.path for item in extracted).items() if count > 1)
    if repeated:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"These paths appear more than once in this upload: {', '.join(repeated)}. Nothing was saved.",
        )

    existing = {
        f.path: f
        for f in db.scalars(select(SourceFile).where(SourceFile.project_id == project.id))
    }
    saved: list[SourceFile] = []
    for item in extracted:
        row = existing.get(item.path)
        if row is None:
            row = SourceFile(project_id=project.id, path=item.path)
            db.add(row)
            existing[item.path] = row
        row.content = item.content
        row.size_bytes = item.size_bytes
        row.sha256 = item.sha256
        saved.append(row)

    project.status = "uploaded"
    db.commit()
    for row in saved:
        db.refresh(row)
    audit(db, actor, "files_uploaded", target_type="project", target_id=project.id,
          detail={"files": [{"path": r.path, "sha256": r.sha256} for r in saved]}, request=request)
    return saved


@router.get("/{project_id}/files", response_model=list[SourceFileOut])
def list_files(project_id: uuid.UUID, db: Session = Depends(get_db)) -> list[SourceFile]:
    _project_or_404(db, project_id)
    return list(
        db.scalars(
            select(SourceFile).where(SourceFile.project_id == project_id).order_by(SourceFile.path)
        )
    )


@router.get("/{project_id}/files/{file_id}", response_model=SourceFileDetail)
def get_file(
    project_id: uuid.UUID, file_id: uuid.UUID, db: Session = Depends(get_db)
) -> SourceFileDetail:
    # content is deferred on the model; load it explicitly and serialise while the
    # session is still open.
    row = db.get(SourceFile, file_id, options=[undefer(SourceFile.content)])
    if row is None or row.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    return SourceFileDetail.model_validate(row)
