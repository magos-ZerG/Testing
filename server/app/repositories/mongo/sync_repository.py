import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from pymongo import ASCENDING
from pymongo.database import Database

from app.core.logging import bind_extra_context
from app.schemas.sync import InitialSyncRequest, PullResponse, PushRequest, PushResultItem
from app.utils.ids import new_id

ALLOWED_ATTACHMENT_OWNER_TYPES = {"TASK_DESCRIPTION", "TASK_SOLUTION"}
logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _normalize_delete_flag(operation: str, is_deleted: bool) -> bool:
    return operation == "DELETE" or is_deleted


def _incoming_should_win(
    incoming_updated_at: datetime, existing_updated_at: datetime, *, incoming_deleted: bool, existing_deleted: bool
) -> bool:
    if incoming_updated_at > existing_updated_at:
        return True
    if incoming_updated_at < existing_updated_at:
        return False
    return incoming_deleted and not existing_deleted


def _result(item: dict[str, Any], status: str) -> PushResultItem:
    return PushResultItem(
        clientId=item["client_id"], remoteId=item["id"], serverUpdatedAt=item["updated_at"], status=status
    )


def _result_for_client(item: dict[str, Any], client_id: str, status: str) -> PushResultItem:
    return PushResultItem(clientId=client_id, remoteId=item["id"], serverUpdatedAt=item["updated_at"], status=status)


def _create_skip_result(client_id: str, updated_at: datetime) -> PushResultItem:
    return PushResultItem(clientId=client_id, remoteId="", serverUpdatedAt=updated_at, status="SKIPPED")


def _set(db: Database, collection: str, doc_id: str, fields: dict[str, Any]) -> None:
    db[collection].update_one({"id": doc_id}, {"$set": fields})


def _mark_deleted(
    db: Database, collection: str, existing: dict[str, Any], incoming_updated_at: datetime
) -> dict[str, Any]:
    existing = dict(existing)
    existing["is_deleted"] = True
    existing["updated_at"] = incoming_updated_at
    _set(db, collection, existing["id"], {"is_deleted": True, "updated_at": incoming_updated_at})
    return existing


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
    db: Database, user_id: str, topic_remote_id: str | None, topic_client_id: str | None, *, allow_deleted: bool = False
) -> str:
    topic = None
    if topic_remote_id:
        topic = db.topics.find_one({"id": topic_remote_id, "user_id": user_id})
    if topic is None and topic_client_id:
        topic = db.topics.find_one({"user_id": user_id, "client_id": topic_client_id})
    if topic is None:
        raise HTTPException(
            status_code=400, detail=f"Topic reference not found: remote={topic_remote_id}, client={topic_client_id}"
        )
    if topic.get("is_deleted") and not allow_deleted:
        raise HTTPException(status_code=409, detail="Referenced topic is deleted")
    return topic["id"]


def _resolve_parent_task_id(
    db: Database, user_id: str, task_remote_id: str | None, task_client_id: str | None, *, allow_deleted: bool = False
) -> str:
    task = None
    if task_remote_id:
        task = db.tasks.find_one({"id": task_remote_id, "user_id": user_id})
    if task is None and task_client_id:
        task = db.tasks.find_one({"user_id": user_id, "client_id": task_client_id})
    if task is None:
        raise HTTPException(
            status_code=400, detail=f"Task reference not found: remote={task_remote_id}, client={task_client_id}"
        )
    if task.get("is_deleted") and not allow_deleted:
        raise HTTPException(status_code=409, detail="Referenced task is deleted")
    return task["id"]


def _cascade_delete_task(db: Database, task: dict[str, Any], deleted_at: datetime) -> None:
    _set(db, "tasks", task["id"], {"is_deleted": True, "updated_at": deleted_at})
    for solution in db.task_solutions.find({"task_id": task["id"]}):
        if solution["updated_at"] <= deleted_at or not solution.get("is_deleted", False):
            _set(db, "task_solutions", solution["id"], {"is_deleted": True, "updated_at": deleted_at})
    for attachment in db.attachments.find({"owner_task_id": task["id"]}):
        if attachment["updated_at"] <= deleted_at or not attachment.get("is_deleted", False):
            _set(db, "attachments", attachment["id"], {"is_deleted": True, "updated_at": deleted_at})


def _cascade_delete_topic(db: Database, topic_id: str, deleted_at: datetime) -> None:
    for task in db.tasks.find({"topic_id": topic_id}):
        if task["updated_at"] <= deleted_at or not task.get("is_deleted", False):
            _cascade_delete_task(db, task, deleted_at)
    for result in db.flashcard_best_results.find({"topic_id": topic_id}):
        if result["updated_at"] <= deleted_at or not result.get("is_deleted", False):
            _set(db, "flashcard_best_results", result["id"], {"is_deleted": True, "updated_at": deleted_at})


def _flashcard_result_is_better(
    new_questions_count: int, new_duration_ms: int, existing_questions_count: int, existing_duration_ms: int
) -> bool:
    if new_questions_count != existing_questions_count:
        return new_questions_count > existing_questions_count
    return new_duration_ms < existing_duration_ms


def _apply_flashcard_best_result_update(
    db: Database, user_id: str, existing: dict[str, Any], item, incoming_deleted: bool
) -> dict[str, Any]:
    if incoming_deleted:
        return _mark_deleted(db, "flashcard_best_results", existing, item.updatedAt)
    topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
    incoming_is_better = _flashcard_result_is_better(
        item.questionsCount, item.durationMs, existing["questions_count"], existing["duration_ms"]
    )
    existing = dict(existing)
    if incoming_is_better or existing.get("is_deleted", False):
        fields = {
            "topic_id": topic_id,
            "questions_count": item.questionsCount,
            "duration_ms": item.durationMs,
            "completed_at": item.completedAt,
            "updated_at": item.updatedAt,
            "is_deleted": False,
        }
        existing.update(fields)
        _set(db, "flashcard_best_results", existing["id"], fields)
    elif item.updatedAt > existing["updated_at"]:
        existing["updated_at"] = item.updatedAt
        _set(db, "flashcard_best_results", existing["id"], {"updated_at": item.updatedAt})
    return existing


# --------------------------------------------------------------------------------------------
# Push: one handler per entity (same shape as the SQL repository).
# Update functions return the resulting document: it is what the client gets in the result.
# --------------------------------------------------------------------------------------------
def _insert(db: Database, collection: str, doc: dict[str, Any]) -> PushResultItem:
    db[collection].insert_one(doc)
    return _result(doc, "APPLIED")


def _merge(
    existing: dict[str, Any], item, incoming_deleted: bool, apply_update: Callable[[], dict[str, Any]]
) -> PushResultItem:
    if _incoming_should_win(
        item.updatedAt,
        existing["updated_at"],
        incoming_deleted=incoming_deleted,
        existing_deleted=existing.get("is_deleted", False),
    ):
        return _result(apply_update(), "APPLIED")
    return _result(existing, "SKIPPED")


def _update_fields(db: Database, collection: str, existing: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    existing.update(fields)
    _set(db, collection, existing["id"], fields)
    return existing


def _push_topic(db: Database, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = db.topics.find_one({"user_id": user_id, "client_id": item.clientId})
    if existing is not None:

        def update() -> dict[str, Any]:
            if incoming_deleted:
                deleted = _mark_deleted(db, "topics", existing, item.updatedAt)
                _cascade_delete_topic(db, deleted["id"], item.updatedAt)
                return deleted
            return _update_fields(
                db, "topics", existing, {"title": item.title, "updated_at": item.updatedAt, "is_deleted": False}
            )

        return _merge(existing, item, incoming_deleted, update)
    if incoming_deleted:
        return _create_skip_result(item.clientId, item.updatedAt)
    return _insert(
        db,
        "topics",
        {
            "id": new_id(),
            "client_id": item.clientId,
            "user_id": user_id,
            "title": item.title,
            "created_at": item.updatedAt,
            "updated_at": item.updatedAt,
            "is_deleted": False,
        },
    )


def _push_task(db: Database, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = db.tasks.find_one({"user_id": user_id, "client_id": item.clientId})
    if existing is not None:

        def update() -> dict[str, Any]:
            if incoming_deleted:
                _cascade_delete_task(db, existing, item.updatedAt)
                existing.update({"is_deleted": True, "updated_at": item.updatedAt})
                return existing
            topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
            return _update_fields(
                db,
                "tasks",
                existing,
                {
                    "topic_id": topic_id,
                    "title": item.title,
                    "description": item.description,
                    "status": item.status,
                    "deadline_at": item.deadlineAt,
                    "updated_at": item.updatedAt,
                    "is_deleted": False,
                },
            )

        return _merge(existing, item, incoming_deleted, update)
    if incoming_deleted and not (item.topicRemoteId or item.topicClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    topic_id = _resolve_parent_topic_id(
        db, user_id, item.topicRemoteId, item.topicClientId, allow_deleted=incoming_deleted
    )
    return _insert(
        db,
        "tasks",
        {
            "id": new_id(),
            "client_id": item.clientId,
            "user_id": user_id,
            "topic_id": topic_id,
            "title": item.title or "",
            "description": item.description,
            "status": item.status,
            "deadline_at": item.deadlineAt,
            "created_at": item.updatedAt,
            "updated_at": item.updatedAt,
            "is_deleted": incoming_deleted,
        },
    )


def _push_solution(db: Database, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = db.task_solutions.find_one({"user_id": user_id, "client_id": item.clientId})
    if existing is not None:

        def update() -> dict[str, Any]:
            if incoming_deleted:
                return _mark_deleted(db, "task_solutions", existing, item.updatedAt)
            task_id = _resolve_parent_task_id(db, user_id, item.taskRemoteId, item.taskClientId)
            return _update_fields(
                db,
                "task_solutions",
                existing,
                {
                    "task_id": task_id,
                    "content": item.content,
                    "updated_at": item.updatedAt,
                    "is_deleted": False,
                },
            )

        return _merge(existing, item, incoming_deleted, update)
    if incoming_deleted and not (item.taskRemoteId or item.taskClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    task_id = _resolve_parent_task_id(db, user_id, item.taskRemoteId, item.taskClientId, allow_deleted=incoming_deleted)
    return _insert(
        db,
        "task_solutions",
        {
            "id": new_id(),
            "client_id": item.clientId,
            "user_id": user_id,
            "task_id": task_id,
            "content": item.content,
            "updated_at": item.updatedAt,
            "is_deleted": incoming_deleted,
        },
    )


def _update_attachment(db: Database, user_id: str, existing: dict[str, Any], item) -> dict[str, Any]:
    if item.ownerType is not None:
        _validate_attachment_owner_type(item.ownerType)
    owner_task_id = _resolve_parent_task_id(db, user_id, item.ownerTaskRemoteId, item.ownerTaskClientId)
    return _update_fields(
        db,
        "attachments",
        existing,
        {
            "owner_type": item.ownerType or existing.get("owner_type"),
            "owner_task_id": owner_task_id,
            "file_name": item.fileName,
            "mime_type": item.mimeType,
            "size_bytes": item.sizeBytes,
            "updated_at": item.updatedAt,
            "is_deleted": False,
            "remote_file_id": item.remoteFileId,
            "upload_state": item.uploadState,
        },
    )


def _push_attachment(db: Database, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = db.attachments.find_one({"user_id": user_id, "client_id": item.clientId})
    if existing is not None:
        return _merge(
            existing,
            item,
            incoming_deleted,
            lambda: (
                _mark_deleted(db, "attachments", existing, item.updatedAt)
                if incoming_deleted
                else _update_attachment(db, user_id, existing, item)
            ),
        )
    if incoming_deleted and not (item.ownerTaskRemoteId or item.ownerTaskClientId):
        return _create_skip_result(item.clientId, item.updatedAt)
    if item.ownerType is None:
        raise HTTPException(status_code=400, detail="ownerType is required when creating an attachment")
    _validate_attachment_owner_type(item.ownerType)
    owner_task_id = _resolve_parent_task_id(
        db, user_id, item.ownerTaskRemoteId, item.ownerTaskClientId, allow_deleted=incoming_deleted
    )
    return _insert(
        db,
        "attachments",
        {
            "id": new_id(),
            "client_id": item.clientId,
            "user_id": user_id,
            "owner_type": item.ownerType,
            "owner_task_id": owner_task_id,
            "file_name": item.fileName or "",
            "mime_type": item.mimeType,
            "size_bytes": item.sizeBytes,
            "created_at": item.updatedAt,
            "updated_at": item.updatedAt,
            "is_deleted": incoming_deleted,
            "remote_file_id": item.remoteFileId,
            "storage_key": None,
            "upload_state": item.uploadState,
        },
    )


def _push_new_flashcard_result(db: Database, user_id: str, item) -> PushResultItem:
    topic_id = _resolve_parent_topic_id(db, user_id, item.topicRemoteId, item.topicClientId)
    existing_by_topic = db.flashcard_best_results.find_one({"user_id": user_id, "topic_id": topic_id})
    if existing_by_topic is not None:
        merged = _apply_flashcard_best_result_update(db, user_id, existing_by_topic, item, False)
        return _result_for_client(merged, item.clientId, "APPLIED")
    return _insert(
        db,
        "flashcard_best_results",
        {
            "id": new_id(),
            "client_id": item.clientId,
            "user_id": user_id,
            "topic_id": topic_id,
            "questions_count": item.questionsCount,
            "duration_ms": item.durationMs,
            "completed_at": item.completedAt,
            "updated_at": item.updatedAt,
            "is_deleted": False,
        },
    )


def _push_flashcard_result(db: Database, user_id: str, item) -> PushResultItem:
    incoming_deleted = _normalize_delete_flag(item.operation, item.isDeleted)
    existing = db.flashcard_best_results.find_one({"user_id": user_id, "client_id": item.clientId})
    if existing is None:
        if incoming_deleted:
            return _create_skip_result(item.clientId, item.updatedAt)
        return _push_new_flashcard_result(db, user_id, item)
    if incoming_deleted:
        return _merge(
            existing, item, True, lambda: _mark_deleted(db, "flashcard_best_results", existing, item.updatedAt)
        )
    return _result(_apply_flashcard_best_result_update(db, user_id, existing, item, False), "APPLIED")


_PUSH_STEPS = (
    ("topics", _push_topic),
    ("tasks", _push_task),
    ("solutions", _push_solution),
    ("attachmentsMetadata", _push_attachment),
    ("flashcardBestResults", _push_flashcard_result),
)


def apply_push(db: Database, user_id: str, payload: PushRequest):
    bind_extra_context(
        sync_operation="push",
        sync_topics=len(payload.topics),
        sync_tasks=len(payload.tasks),
        sync_solutions=len(payload.solutions),
        sync_attachments=len(payload.attachmentsMetadata),
        sync_flashcard_best_results=len(payload.flashcardBestResults),
    )
    logger.info("Mongo sync push started | user_id=%s", user_id)
    results = {
        field: [handler(db, user_id, item) for item in getattr(payload, field)] for field, handler in _PUSH_STEPS
    }
    logger.info("Mongo sync push completed")
    return results


# --------------------------------------------------------------------------------------------
# Pull
# --------------------------------------------------------------------------------------------
def _changed_query(user_id: str, since: datetime | None) -> dict[str, Any]:
    query: dict[str, Any] = {"user_id": user_id}
    if since is not None:
        query["updated_at"] = {"$gt": since}
    return query


def _by_id_map(db: Database, collection: str, ids: set[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    return {x["id"]: x for x in db[collection].find({"id": {"$in": list(ids)}})}


def _with_parent(items: list[dict[str, Any]], parent_key: str, parents: dict, to_dto) -> list[dict[str, Any]]:
    return [to_dto(x, parents[x[parent_key]]) for x in items if x[parent_key] in parents]


def _topic_dto(x: dict[str, Any]) -> dict[str, Any]:
    return {
        "remoteId": x["id"],
        "clientId": x["client_id"],
        "title": x["title"],
        "createdAt": x["created_at"],
        "updatedAt": x["updated_at"],
        "isDeleted": x["is_deleted"],
    }


def _task_dto(x: dict[str, Any], topic: dict[str, Any]) -> dict[str, Any]:
    return {
        "remoteId": x["id"],
        "clientId": x["client_id"],
        "topicRemoteId": x["topic_id"],
        "topicClientId": topic["client_id"],
        "title": x["title"],
        "description": x.get("description"),
        "status": x["status"],
        "deadlineAt": x.get("deadline_at"),
        "createdAt": x["created_at"],
        "updatedAt": x["updated_at"],
        "isDeleted": x["is_deleted"],
    }


def _solution_dto(x: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    return {
        "remoteId": x["id"],
        "clientId": x["client_id"],
        "taskRemoteId": x["task_id"],
        "taskClientId": task["client_id"],
        "content": x.get("content"),
        "updatedAt": x["updated_at"],
        "isDeleted": x["is_deleted"],
    }


def _attachment_dto(x: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    return {
        "remoteId": x["id"],
        "clientId": x["client_id"],
        "ownerType": x["owner_type"],
        "ownerTaskRemoteId": x["owner_task_id"],
        "ownerTaskClientId": task["client_id"],
        "fileName": x["file_name"],
        "mimeType": x.get("mime_type"),
        "sizeBytes": x.get("size_bytes"),
        "createdAt": x["created_at"],
        "updatedAt": x["updated_at"],
        "isDeleted": x["is_deleted"],
        "remoteFileId": x.get("remote_file_id"),
        "storageKey": x.get("storage_key"),
        "uploadState": x.get("upload_state"),
    }


def _flashcard_dto(x: dict[str, Any], topic: dict[str, Any]) -> dict[str, Any]:
    return {
        "remoteId": x["id"],
        "clientId": x["client_id"],
        "topicRemoteId": x["topic_id"],
        "topicClientId": topic["client_id"],
        "questionsCount": x["questions_count"],
        "durationMs": x["duration_ms"],
        "completedAt": x["completed_at"],
        "updatedAt": x["updated_at"],
        "isDeleted": x["is_deleted"],
    }


def pull_changes(db: Database, user_id: str, since: datetime | None):
    bind_extra_context(sync_operation="pull", sync_since=since.isoformat() if since is not None else "-")
    now = _now()

    def changed(collection: str) -> list[dict[str, Any]]:
        return list(db[collection].find(_changed_query(user_id, since)).sort([("updated_at", ASCENDING)]))

    topics, tasks, solutions = changed("topics"), changed("tasks"), changed("task_solutions")
    attachments, flashcard_results = changed("attachments"), changed("flashcard_best_results")
    topic_map = _by_id_map(db, "topics", {x["topic_id"] for x in tasks} | {x["topic_id"] for x in flashcard_results})
    task_map = _by_id_map(db, "tasks", {x["owner_task_id"] for x in attachments} | {x["task_id"] for x in solutions})
    logger.info("Mongo sync pull completed")
    return {
        "serverTime": now,
        "topics": [_topic_dto(x) for x in topics],
        "tasks": _with_parent(tasks, "topic_id", topic_map, _task_dto),
        "solutions": _with_parent(solutions, "task_id", task_map, _solution_dto),
        "attachmentsMetadata": _with_parent(attachments, "owner_task_id", task_map, _attachment_dto),
        "flashcardBestResults": _with_parent(flashcard_results, "topic_id", topic_map, _flashcard_dto),
        "nextSince": now,
    }


def handle_initial_sync(db: Database, user_id: str, payload: InitialSyncRequest):
    bind_extra_context(sync_operation="initial", pull_since=payload.pullSince.isoformat() if payload.pullSince else "-")
    push_result = apply_push(db, user_id, payload.push)
    pull_result = pull_changes(db, user_id, payload.pullSince)
    return {"push": push_result, "pull": PullResponse.model_validate(pull_result)}


class MongoSyncRepository:
    def __init__(self, db):
        self.db = db

    def apply_push(self, user_id: str, payload):
        return apply_push(self.db, user_id, payload)

    def pull_changes(self, user_id: str, since):
        return pull_changes(self.db, user_id, since)

    def handle_initial_sync(self, user_id: str, payload):
        return handle_initial_sync(self.db, user_id, payload)
