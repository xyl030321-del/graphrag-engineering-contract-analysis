from sqlalchemy import (
    Column,
    Integer,
    String,
    DateTime,
    Text,
    func,
    ForeignKey,
)
from sqlalchemy.orm import relationship

from .db import Base


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    qa_history = relationship(
        "QAHistory",
        back_populates="project",
        cascade="all, delete-orphan",
    )


class QAHistory(Base):
    __tablename__ = "qa_history"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)

    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    mode = Column(String(20), nullable=False)   # local / global
    elapsed = Column(Integer, nullable=True)    # 秒數
    logs = Column(Text, nullable=True)          # GraphRAG 日誌（可為空）

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    project = relationship("Project", back_populates="qa_history")
