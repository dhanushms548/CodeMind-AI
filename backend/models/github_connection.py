"""Encrypted GitHub OAuth connection for the local single-user application."""

from sqlalchemy import Column, Integer, String

from database import Base


class GitHubConnection(Base):
    __tablename__ = "github_connections"

    id = Column(Integer, primary_key=True, default=1)
    username = Column(String(120), nullable=False)
    encrypted_access_token = Column(String(2048), nullable=False)
