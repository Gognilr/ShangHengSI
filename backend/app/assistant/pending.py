"""工作台、侧栏和筛选历史共用的本人待办口径（V395-A-04）。"""
from sqlalchemy import String, case, cast, exists, func, or_, select

from app.db.models import AssistantMessage, BidProject, ReviewRun, Task, TaskFile
from app.llm.gateway import MESSAGES


MODULES = ("workbench", "review", "bid", "meeting", "translate")


def visible_task():
    # 历史不列没有消息、没有材料的空会话；待办与历史遵守同一边界。
    return (Task.kind != "assistant") | (Task.title != "新会话") | exists().where(TaskFile.task_id == Task.id)


def _current_receipt():
    # 从普通会话首次发起审核，在提交阶段就被拦截时，尚无审核轮次或入口标记。
    return Task.outbound_block["material_version"].astext == cast(Task.material_version, String)


def _review_blocked():
    # 材料已变的回执或历史旧轮不能盖过当前确认。
    latest = select((ReviewRun.status == "blocked") & or_(
        ReviewRun.material_version.is_(None), ReviewRun.material_version == Task.material_version,
    )).where(ReviewRun.task_id == Task.id).order_by(ReviewRun.run_no.desc()).limit(1).scalar_subquery()
    return _current_receipt() | latest


def _reply_blocked():
    return select((AssistantMessage.status == "failed") & (AssistantMessage.error_code == "BLOCKED")).where(
        AssistantMessage.task_id == Task.id, AssistantMessage.role == "assistant",
    ).order_by(AssistantMessage.id.desc()).limit(1).scalar_subquery()


def projects(user_id, perms, reviewed, translation_replies):
    """每任务一行。权限与原件可用性仅限制可操作待办，不改变旧历史的查看范围。"""
    latest_engine = translation_replies.with_only_columns(AssistantMessage.params["engine"].astext).where(
        AssistantMessage.task_id == Task.id).order_by(AssistantMessage.id.desc()).limit(1).scalar_subquery()
    cloud = func.coalesce(Task.translation_engine, latest_engine) == "cloud"
    chat = (Task.kind == "assistant") & (Task.purpose == "chat")
    review = (Task.kind == "review") | reviewed | (chat & _current_receipt())
    bid = Task.kind == "bid"
    module = case((bid, "bid"), (review, "review"), (chat, "workbench"), else_=Task.purpose)
    allowed = [name for name in MODULES if ("use.assistant" if name == "workbench" else f"use.{name}") in perms]

    # 标书两步同属一个项目；只认明确的出口拦截，不把一般模型失败当成拦截。
    bid_blocked = ((BidProject.extract_state == "failed") & (BidProject.extract_error == MESSAGES["BLOCKED"])) | (
        (BidProject.model_state == "failed") & or_(
            BidProject.model_error == MESSAGES["BLOCKED"], BidProject.model_error.startswith("出口复检拦截：")))
    reason = case(
        (Task.status == "parse_failed", "parse_failed"),
        (Task.policy == "local_only", None),
        (bid & bid_blocked, "blocked"),
        (bid & (BidProject.extract_state == "awaiting"), "bid_extract"),
        (bid & (BidProject.model_state == "awaiting"), "bid_model"),
        (bid, None),
        (review & _review_blocked(), "blocked"),
        ((Task.kind == "assistant") & (Task.status == "active") & _reply_blocked(), "blocked"),
        (Task.status == "awaiting_confirm", "awaiting_confirm"),
    )
    # 保留原件临时副本过期后可重新关联的项目；按保留期已转只读的项目没有处理入口。
    # 一对一关联标书，其余以 EXISTS 或最新一行判断。物化一次，避免分项窗口重复计算同一组条件。
    tagged = select(Task.id.label("task_id"), module.label("module"), reason.label("reason")).select_from(
        Task).outerjoin(BidProject, BidProject.task_id == Task.id).where(
        Task.owner_id == user_id, visible_task(), module.in_(allowed),
        (Task.purpose != "translate") | cloud,
        ~exists().where(TaskFile.task_id == Task.id, TaskFile.original_deleted_at.is_not(None)),
    ).cte("classified").prefix_with("MATERIALIZED")
    bucket = case((tagged.c.reason.in_(("parse_failed", "blocked")), "exception"), else_="waiting")
    return select(tagged, bucket.label("queue")).where(tagged.c.reason.is_not(None)).subquery()


def counters(projects):
    """窗口在 LIMIT 之前计算，首页前五项和分项数来自同一条语句。"""
    return [func.count().filter(projects.c.queue == bucket, projects.c.module == module)
            .over().label(f"{bucket}_{module}")
            for bucket in ("waiting", "exception") for module in MODULES]
