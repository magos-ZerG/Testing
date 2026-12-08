import logging
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import bind_extra_context
from app.models.study import Attachment, FlashcardBestResult, Task, TaskSolution, Topic
from app.schemas.sync import InitialSyncRequest, PullResponse, PushRequest, PushResultItem
from app.utils.ids import new_id

ALLOWED_ATTACHMENT_OWNER_TYPES = {"TASK_DESCRIPTION", "TASK_SOLUTION"}
logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _normalize_delete_flag(operation: str, is_deleted: bool) -> bool:
    return operation == "DELETE" or is_deleted


def _incoming_should_win(
    incoming_updated_at: datetime,
    existing_updated_at: datetime,
    *,
    incoming_deleted: bool,
    existing_deleted: bool,
) -> bool:
    if incoming_updated_at > existing_updated_at:
        return True
    if incoming_updated_at < existing_updated_at:
        return False
    return incoming_deleted and not existing_deleted


def _mark_deleted(existing, incoming_updated_at: datetime) -> None:
    existing.is_deleted = True
    existing.updated_at = incoming_updated_at


def _validate_attachment_owner_type(owner_type: str) -> None:
    if owner_type not in ALLOWED_ATTACHMENT_OWNER_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid attachment ownerType. "
                f"Expected one of {sorted(ALLOWED_ATTACHMENT_OWNER_TYPES)}, got {owner_type!r}"
            ),
        )


def _resolve_parent_topic_id(
    db: Session,
    user_id: str,
    topic_remote_id: str | None,
    topic_client_id: str | None,
    *,
    allow_deleted: bool = False,
) -> str:
    topic = None
    if topic_remote_id:
        topic = db.get(Topic, topic_remote_id)
        if topic and topic.user_id != user_id:
            topic = None
    if topic is None and topic_client_id:
        topic = db.execute(
            select(Topic).where(Topic.user_id == user_id, Topic.client_id == topic_client_id)
        ).scalar_one_or_none()

    if topic is None:
        raise HTTPException(
            status_code=400,
            detail=f"Topic reference not found: remote={topic_remote_id}, client={topic_client_id}",
        )
    if topic.is_deleted and not allow_deleted:
        raise HTTPException(status_code=409, detail="Referenced topic is deleted")
    return topic.id


def _resolve_parent_task_id(
    db: Session,
    user_id: str,
    task_remote_id: str | None,
    task_client_id: str | None,
    *,
    allow_deleted: bool = False,
) -> str:
    task = None
    if task_remote_id:
        task = db.get(Task, task_remote_id)
        if task and task.user_id != user_id:
            task = None
    if task is None and task_client_id:
        task = db.execute(
            select(Task).where(Task.user_id == user_id, Task.client_id == task_client_id)
        ).scalar_one_or_none()

    if task is None:
        raise HTTPException(
            status_code=400,
            detail=f"Task reference not found: remote={task_remote_id}, client={task_client_id}",
        )
    if task.is_deleted and not allow_deleted:
        raise HTTPException(status_code=409, detail="Referenced task is deleted")
    return task.id


def _result(item, status: str) -> PushResultItem:
    return PushResultItem(
        clientId=item.client_id,
        remoteId=item.id,
        serverUpdatedAt=item.updated_at,
        status=status,
    )


def _result_for_client(item, client_id: str, status: str) -> PushResultItem:
    return PushResultItem(
        clientId=client_id,
        remoteId=item.id,
        serverUpdatedAt=item.updated_at,
        status=status,
    )


def _create_skip_result(client_id: str, updated_at: datetime) -> PushResultItem:
    return PushResultItem(
        clientId=client_id,
        remoteId="",
        serverUpdatedAt=updated_at,
        status="SKIPPED",
    )


def _cascade_delete_topic(db: Session, topic_id: str, deleted_at: datetime) -> None:
    tasks = db.execute(select(Task).where(Task.topic_id == topic_id)).scalars().all()
    for task in tasks:
        if task.updated_at <= deleted_at or not task.is_deleted:
            _cascade_delete_task(db, task, deleted_at)

    flashcard_results = (
        db.execute(select(FlashcardBestResult).where(FlashcardBestResult.topic_id == topic_id)).scalars().all()
    )
    for result in flashcard_results:
        if result.updated_at <= deleted_at or not result.is_deleted:
            result.is_deleted = True
            result.updated_at = deleted_at


def _cascade_delete_task(db: Session, task: Task, deleted_at: datetime) -> None:
    task.is_deleted = True
    task.updated_at = deleted_at

    solutions = db.execute(select(TaskSolution).where(TaskSolution.task_id == task.id)).scalars().all()
    for solution in solutions:
        if solution.updated_at <= deleted_at or not solution.is_deleted:
            solution.is_deleted = True
            solution.updated_at = deleted_at

    attachments = db.execute(select(Attachment).where(Attachment.owner_task_id == task.id)).scalars().all()
    for attachment in attachments:
        if attachment.updated_at <= deleted_at or not attachment.is_deleted:
            attachment.is_deleted = True
            attachment.updated_at = deleted_at


def _apply_topic_update(existing: Topic, item) -> None:
    existing.title = item.title
    existing.updated_at = item.updatedAt
    existing.is_deleted = False


def _apply_task_update(db: Session, user_id: str, existing: Task, item, incoming_deleted: bool) -> None:
    if incoming_deleted:
        _cascade_delete_task(db, existing, item.updatedAt)
        return

    topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
    existing.topic_id = topic_id
    existing.title = item.title
    existing.description = item.description
    existing.status = item.status
    existing.deadline_at = item.deadlineAt
    existing.updated_at = item.updatedAt
    existing.is_deleted = False


def _apply_solution_update(db: Session, user_id: str, existing: TaskSolution, item, incoming_deleted: bool) -> None:
    if incoming_deleted:
        _mark_deleted(existing, item.updatedAt)
        return

    task_id = _resolve_parent_task_id(db, user_id, item.taskRemoteId, item.taskClientId)
    existing.task_id = task_id
    existing.content = item.content
    existing.updated_at = item.updatedAt
    existing.is_deleted = False


def _apply_attachment_update(db: Session, user_id: str, existing: Attachment, item, incoming_deleted: bool) -> None:
    if incoming_deleted:
        _mark_deleted(existing, item.updatedAt)
        return

    if item.ownerType is not None:
        _validate_attachment_owner_type(item.ownerType)
        existing.owner_type = item.ownerType

    owner_task_id = _resolve_parent_task_id(db, user_id, item.ownerTaskRemoteId, item.ownerTaskClientId)
    existing.owner_task_id = owner_task_id
    existing.file_name = item.fileName
    existing.mime_type = item.mimeType
    existing.size_bytes = item.sizeBytes
    existing.updated_at = item.updatedAt
    existing.is_deleted = False
    existing.remote_file_id = item.remoteFileId
    existing.upload_state = item.uploadState


def _flashcard_result_is_better(
    new_questions_count: int,
    new_duration_ms: int,
    existing_questions_count: int,
    existing_duration_ms: int,
) -> bool:
    if new_questions_count != existing_questions_count:
        return new_questions_count > existing_questions_count
    return new_duration_ms < existing_duration_ms


def _apply_flashcard_best_result_update(
    db: Session,
    user_id: str,
    existing: FlashcardBestResult,
    item,
    incoming_deleted: bool,
) -> None:
    if incoming_deleted:
        _mark_deleted(existing, item.updatedAt)
        return

    topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
    incoming_is_better = _flashcard_result_is_better(
        item.questionsCount,
        item.durationMs,
        existing.questions_count,
        existing.duration_ms,
    )

    if incoming_is_better or existing.is_deleted:
        existing.topic_id = topic_id
        existing.questions_count = item.questionsCount
        existing.duration_ms = item.durationMs
        existing.completed_at = item.completedAt
        existing.updated_at = item.updatedAt
        existing.is_deleted = False
    elif item.updatedAt > existing.updated_at:
        existing.updated_at = item.updatedAt


def _find_flashcard_best_result_by_topic(
    db: Session,
    user_id: str,
    topic_id: str,
) -> FlashcardBestResult | None:
    return db.execute(
        select(FlashcardBestResult).where(
            FlashcardBestResult.user_id == user_id,
            FlashcardBestResult.topic_id == topic_id,
        )
    ).scalar_one_or_none()


# --------------------------------------------------------------------------------------------
# Push: one handler per entity. Every handler returns the PushResultItem for one incoming item.
# Common shape: find by (user_id, client_id) -> create (or skip a tombstone without parent)
# -> or merge by "last write wins" (_incoming_should_win).
# --------------------------------------------------------------------------------------------
def _find_by_client_id(db: Session, model, user_id: str, client_id: str):
    return db.execute(select(model).where(model.user_id == user_id, model.client_id == client_id)).scalar_one_or_none()


def _insert(db: Session, obj) -> PushResultItem:
    db.add(obj)
    db.flush()
    return _result(obj, "APPLIED")


def _merge(existing, item, incoming_deleted: bool, apply_update: Callable[[], None]) -> PushResultItem:
    if _incoming_should_win(
        item.updatedAt,
        existing.updated_at,
        incoming_deleted=incoming_deleted,
        existing_deleted=existing.is_deleted,
    ):
        apply_update()
        return _result(existing, "APPLIED")
    return _result(existing, "SKIPPED")


def _push_topic(db: Session, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = _find_by_client_id(db, Topic, user_id, item.clientId)
    if existing is not None:

        def update() -> None:
            if incoming_deleted:
                _mark_deleted(existing, item.updatedAt)
                _cascade_delete_topic(db, existing.id, item.updatedAt)
            else:
                _apply_topic_update(existing, item)

        return _merge(existing, item, incoming_deleted, update)
    if incoming_deleted:
        return _create_skip_result(item.clientId, item.updatedAt)
    return _insert(
        db,
        Topic(
            id=new_id(),
            client_id=item.clientId,
            user_id=user_id,
            title=item.title,
            created_at=item.updatedAt,
            updated_at=item.updatedAt,
            is_deleted=False,
        ),
    )


def _push_task(db: Session, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = _find_by_client_id(db, Task, user_id, item.clientId)
    if existing is not None:
        return _merge(
            existing, item, incoming_deleted, lambda: _apply_task_update(db, user_id, existing, item, incoming_deleted)
        )
    if incoming_deleted and not (item.topicRemoteId or item.topicClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    topic_id = _resolve_parent_topic_id(
        db, user_id, item.topicRemoteId, item.topicClientId, allow_deleted=incoming_deleted
    )
    return _insert(
        db,
        Task(
            id=new_id(),
            client_id=item.clientId,
            user_id=user_id,
            topic_id=topic_id,
            # A tombstone may arrive without a title.
            title=(item.title or "") if incoming_deleted else item.title,
            description=item.description,
            status=item.status,
            deadline_at=item.deadlineAt,
            created_at=item.updatedAt,
            updated_at=item.updatedAt,
            is_deleted=incoming_deleted,
        ),
    )


def _push_solution(db: Session, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = _find_by_client_id(db, TaskSolution, user_id, item.clientId)
    if existing is not None:
        return _merge(
            existing,
            item,
            incoming_deleted,
            lambda: _apply_solution_update(db, user_id, existing, item, incoming_deleted),
        )
    if incoming_deleted and not (item.taskRemoteId or item.taskClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    task_id = _resolve_parent_task_id(db, user_id, item.taskRemoteId, item.taskClientId, allow_deleted=incoming_deleted)
    return _insert(
        db,
        TaskSolution(
            id=new_id(),
            client_id=item.clientId,
            user_id=user_id,
            task_id=task_id,
            content=item.content,
            updated_at=item.updatedAt,
            is_deleted=incoming_deleted,
        ),
    )


def _require_attachment_owner_type(owner_type: str | None, incoming_deleted: bool) -> str:
    if owner_type is None:
        # Messages kept exactly as before the LR7 refactoring (API contract).
        what = "an attachment" if incoming_deleted else "an attachment tombstone"
        raise HTTPException(status_code=400, detail=f"ownerType is required when creating {what}")
    _validate_attachment_owner_type(owner_type)
    return owner_type


def _push_attachment(db: Session, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = _find_by_client_id(db, Attachment, user_id, item.clientId)
    if existing is not None:
        return _merge(
            existing,
            item,
            incoming_deleted,
            lambda: _apply_attachment_update(db, user_id, existing, item, incoming_deleted),
        )
    if incoming_deleted and not (item.ownerTaskRemoteId or item.ownerTaskClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    owner_type = _require_attachment_owner_type(item.ownerType, incoming_deleted)
    owner_task_id = _resolve_parent_task_id(
        db, user_id, item.ownerTaskRemoteId, item.ownerTaskClientId, allow_deleted=incoming_deleted
    )
    return _insert(
        db,
        Attachment(
            id=new_id(),
            client_id=item.clientId,
            user_id=user_id,
            owner_type=owner_type,
            owner_task_id=owner_task_id,
            file_name=(item.fileName or "") if incoming_deleted else item.fileName,
            mime_type=item.mimeType,
            size_bytes=item.sizeBytes,
            created_at=item.updatedAt,
            updated_at=item.updatedAt,
            is_deleted=incoming_deleted,
            remote_file_id=item.remoteFileId,
            upload_state=item.uploadState,
        ),
    )


def _push_new_flashcard_result(db: Session, user_id: str, item) -> PushResultItem:
    topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
    # One best result per topic: a new client id for an existing topic merges into it.
    existing_by_topic = _find_flashcard_best_result_by_topic(db, user_id, topic_id)
    if existing_by_topic is not None:
        _apply_flashcard_best_result_update(db, user_id, existing_by_topic, item, incoming_deleted=False)
        return _result_for_client(existing_by_topic, item.clientId, "APPLIED")
    return _insert(
        db,
        FlashcardBestResult(
            id=new_id(),
            client_id=item.clientId,
            user_id=user_id,
            topic_id=topic_id,
            questions_count=item.questionsCount,
            duration_ms=item.durationMs,
            completed_at=item.completedAt,
            updated_at=item.updatedAt,
            is_deleted=False,
        ),
    )


def _push_flashcard_result(db: Session, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = _find_by_client_id(db, FlashcardBestResult, user_id, item.clientId)
    if existing is None:
        if incoming_deleted:
            return _create_skip_result(item.clientId, item.updatedAt)
        return _push_new_flashcard_result(db, user_id, item)
    if incoming_deleted:
        return _merge(existing, item, True, lambda: _mark_deleted(existing, item.updatedAt))
    # Not "last write wins": the better result (more questions, then faster) is kept.
    _apply_flashcard_best_result_update(db, user_id, existing, item, incoming_deleted=False)
    return _result(existing, "APPLIED")


# Order matters: parents (topics, tasks) are flushed before their children reference them.
_PUSH_STEPS = (
    ("topics", "topics", _push_topic),
    ("tasks", "tasks", _push_task),
    ("solutions", "solutions", _push_solution),
    ("attachmentsMetadata", "attachments", _push_attachment),
    ("flashcardBestResults", "flashcard_best_results", _push_flashcard_result),
)


def apply_push(db: Session, user_id: str, payload: PushRequest):
    counts = {log_name: len(getattr(payload, field)) for field, log_name, _ in _PUSH_STEPS}
    bind_extra_context(sync_operation="push", **{f"sync_{name}": n for name, n in counts.items()})
    logger.info(
        "Sync push started | user_id=%s | topics=%s | tasks=%s | solutions=%s | attachments=%s"
        " | flashcard_best_results=%s",
        user_id,
        *counts.values(),
    )
    results: dict[str, list[PushResultItem]] = {}
    for field, _, handler in _PUSH_STEPS:
        results[field] = [handler(db, user_id, item) for item in getattr(payload, field)]
        db.flush()

    db.commit()
    bind_extra_context(
        **{
            f"applied_{log_name}": sum(1 for x in results[field] if x.status == "APPLIED")
            for field, log_name, _ in _PUSH_STEPS
        }
    )
    logger.info("Sync push completed")
    return results


# --------------------------------------------------------------------------------------------
# Pull
# --------------------------------------------------------------------------------------------
def _changed(db: Session, model, user_id: str, since: datetime | None) -> list:
    stmt = select(model).where(model.user_id == user_id)
    if since is not None:
        stmt = stmt.where(model.updated_at > since)
    return list(db.execute(stmt.order_by(model.updated_at.asc())).scalars().all())


def _by_id(db: Session, model, ids: set[str]) -> dict:
    if not ids:
        return {}
    return {x.id: x for x in db.execute(select(model).where(model.id.in_(ids))).scalars().all()}


def _with_parent(items: list, parent_key: str, parents: dict, to_dto) -> list[dict]:
    """Serialises items whose parent row is known (the parent's client id is part of the DTO)."""
    return [to_dto(x, parents[getattr(x, parent_key)]) for x in items if getattr(x, parent_key) in parents]


def _topic_dto(x: Topic) -> dict:
    return {
        "remoteId": x.id,
        "clientId": x.client_id,
        "title": x.title,
        "createdAt": x.created_at,
        "updatedAt": x.updated_at,
        "isDeleted": x.is_deleted,
    }


def _task_dto(x: Task, topic: Topic) -> dict:
    return {
        "remoteId": x.id,
        "clientId": x.client_id,
        "topicRemoteId": x.topic_id,
        "topicClientId": topic.client_id,
        "title": x.title,
        "description": x.description,
        "status": x.status,
        "deadlineAt": x.deadline_at,
        "createdAt": x.created_at,
        "updatedAt": x.updated_at,
        "isDeleted": x.is_deleted,
    }


def _solution_dto(x: TaskSolution, task: Task) -> dict:
    return {
        "remoteId": x.id,
        "clientId": x.client_id,
        "taskRemoteId": x.task_id,
        "taskClientId": task.client_id,
        "content": x.content,
        "updatedAt": x.updated_at,
        "isDeleted": x.is_deleted,
    }


def _attachment_dto(x: Attachment, task: Task) -> dict:
    return {
        "remoteId": x.id,
        "clientId": x.client_id,
        "ownerType": x.owner_type,
        "ownerTaskRemoteId": x.owner_task_id,
        "ownerTaskClientId": task.client_id,
        "fileName": x.file_name,
        "mimeType": x.mime_type,
        "sizeBytes": x.size_bytes,
        "createdAt": x.created_at,
        "updatedAt": x.updated_at,
        "isDeleted": x.is_deleted,
        "remoteFileId": x.remote_file_id,
        "storageKey": x.storage_key,
        "uploadState": x.upload_state,
    }


def _flashcard_dto(x: FlashcardBestResult, topic: Topic) -> dict:
    return {
        "remoteId": x.id,
        "clientId": x.client_id,
        "topicRemoteId": x.topic_id,
        "topicClientId": topic.client_id,
        "questionsCount": x.questions_count,
        "durationMs": x.duration_ms,
        "completedAt": x.completed_at,
        "updatedAt": x.updated_at,
        "isDeleted": x.is_deleted,
    }


def pull_changes(db: Session, user_id: str, since: datetime | None):
    bind_extra_context(sync_operation="pull", sync_since=since.isoformat() if since is not None else "-")
    logger.info("Sync pull started | user_id=%s | since=%s", user_id, since)
    now = _now()

    topics = _changed(db, Topic, user_id, since)
    tasks = _changed(db, Task, user_id, since)
    solutions = _changed(db, TaskSolution, user_id, since)
    attachments = _changed(db, Attachment, user_id, since)
    flashcard_results = _changed(db, FlashcardBestResult, user_id, since)

    topic_map = _by_id(db, Topic, {x.topic_id for x in tasks} | {x.topic_id for x in flashcard_results})
    task_map = _by_id(db, Task, {x.owner_task_id for x in attachments} | {x.task_id for x in solutions})

    bind_extra_context(
        pulled_topics=len(topics),
        pulled_tasks=len(tasks),
        pulled_solutions=len(solutions),
        pulled_attachments=len(attachments),
        pulled_flashcard_best_results=len(flashcard_results),
    )
    logger.info("Sync pull completed")

    return {
        "serverTime": now,
        "topics": [_topic_dto(x) for x in topics],
        "tasks": _with_parent(tasks, "topic_id", topic_map, _task_dto),
        "solutions": _with_parent(solutions, "task_id", task_map, _solution_dto),
        "attachmentsMetadata": _with_parent(attachments, "owner_task_id", task_map, _attachment_dto),
        "flashcardBestResults": _with_parent(flashcard_results, "topic_id", topic_map, _flashcard_dto),
        "nextSince": now,
    }


def handle_initial_sync(db: Session, user_id: str, payload: InitialSyncRequest):
    bind_extra_context(sync_operation="initial", pull_since=payload.pullSince.isoformat() if payload.pullSince else "-")
    logger.info("Initial sync started")
    push_result = apply_push(db, user_id, payload.push)
    pull_result = pull_changes(db, user_id, payload.pullSince)
    logger.info("Initial sync completed")
    return {
        "push": push_result,
        "pull": PullResponse.model_validate(pull_result),
    }


class SqlSyncRepository:
    def __init__(self, db: Session):
        self.db = db

    def apply_push(self, user_id: str, payload: PushRequest):
        return apply_push(self.db, user_id, payload)

    def pull_changes(self, user_id: str, since: datetime | None):
        return pull_changes(self.db, user_id, since)

    def handle_initial_sync(self, user_id: str, payload: InitialSyncRequest):
        return handle_initial_sync(self.db, user_id, payload)
