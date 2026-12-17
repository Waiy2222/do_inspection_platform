"""SQLAlchemy 声明式基类；Alembic 从这里取 metadata。"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""
