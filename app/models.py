"""Своя база хранит немного: куда подключены и кто что менял. Кампании живут в Keitaro, копий не держим."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

Moment = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class Connection(Base):
    """Один трекер. Адрес и ключ меняются только вместе: старый ключ не уйдёт на новый адрес."""

    __tablename__ = "connections"
    __table_args__ = (CheckConstraint("id = 1", name="only_one"),)

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    url: Mapped[str] = mapped_column(String(300))
    key: Mapped[str] = mapped_column(Text)  # зашифрован, см. app/secret.py
    key_tail: Mapped[str] = mapped_column(String(8))
    training: Mapped[bool]


class Change(Base):
    """Что было и что стало. По этой записи изменение можно вернуть."""

    __tablename__ = "changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(Moment, server_default=func.now())
    tracker: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(10))  # save | undo | create
    campaign_id: Mapped[int] = mapped_column(index=True)
    flow_id: Mapped[int | None]
    flow_name: Mapped[str] = mapped_column(String(300), default="")
    before: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    after: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(String(64), unique=True)


class Training(Base):
    """Учебный Keitaro целиком: одна запись, чтобы после перезапуска он помнил ваши изменения."""

    __tablename__ = "training"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
