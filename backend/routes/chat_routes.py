"""AI Programming Assistant chat route with automatic code context."""

from __future__ import annotations

from fastapi import APIRouter

from schemas.api_schemas import ChatRequest, ChatResponse
from services import ai_service

router = APIRouter(prefix="/api", tags=["AI Chat"])


@router.post("/chat", response_model=ChatResponse)
def chat_endpoint(payload: ChatRequest):
    """Send a question to Gemini AI with active editor code, diagnostics, and output context."""
    history_dicts = [
        {"role": msg.role, "content": msg.content} for msg in payload.history
    ]
    context_dict = payload.context.model_dump()
    return ai_service.chat_with_context(
        message=payload.message,
        history=history_dicts,
        context=context_dict,
        detail_level=payload.detail_level,
    )
