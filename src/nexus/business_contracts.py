"""Deployment grants and scoped replies for operational questions."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts import Contract, Digest, Name, Note


class SourceConversationGrant(Contract):
    actor: Note
    source: Name
    purpose: Name
    fields: tuple[Name, ...] = Field(min_length=1, max_length=96)
    authority: Literal["contributor", "steward"] = "contributor"
    original_file: bool = False


class BusinessReviewConfig(Contract):
    grants: tuple[SourceConversationGrant, ...] = Field(default=(), max_length=512)
    max_model_calls: int = Field(default=6, ge=2, le=12)

    @model_validator(mode="after")
    def unique_grants(self):
        keys = {(grant.actor, grant.source, grant.purpose) for grant in self.grants}
        if len(keys) != len(self.grants):
            raise ValueError("Provide one source conversation grant per actor, source and purpose.")
        return self


class OperationalReply(Contract):
    question: Digest
    snapshot: Digest
    disposition: Literal["answer", "none", "unknown", "varies", "refer"]
    text: Note | None = None
    choice: int | None = Field(default=None, ge=0, lt=5)
    applicability: Literal["this_task", "this_source", "limited"] = "this_task"
    scope: Note | None = None
    exceptions: Note | None = None
    record: Note | None = None
    related_fields: tuple[Name, ...] = Field(default=(), max_length=12)
    for_model: bool = False

    @model_validator(mode="after")
    def substantive_reply(self):
        if self.disposition == "answer" and self.text is None and self.choice is None:
            raise ValueError("请说明现场情况或选择一个选项。")
        if self.choice is not None and self.disposition != "answer":
            raise ValueError("当前答复类型不能同时选择业务选项。")
        if self.applicability == "limited" and not self.scope:
            raise ValueError("请说明适用部门、系统、地点或时期。")
        return self


class BusinessReplies(Contract):
    revision: int = Field(ge=0)
    answers: tuple[OperationalReply, ...] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def distinct_questions(self):
        if len({item.question for item in self.answers}) != len(self.answers):
            raise ValueError("每个问题每次只能提交一条答复。")
        return self


class ResumeBusiness(Contract):
    revision: int = Field(ge=0)
    interpret_existing: bool = False
