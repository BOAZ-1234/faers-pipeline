"""Run the evidence workflow against the same app that serves the dashboard."""

import asyncio
import logging
import os
from functools import partial
from typing import Literal, Optional

import anthropic
import anyio
import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints, ValidationError
from typing_extensions import Annotated

from agent.draft_llm import make_llm_draft
from agent.graph.routing import Route
from agent.graph.workflow import build_graph, draft_from_evidence, invoke_dossier
from agent.schemas.report import SignalDossier
from agent.schemas.tool_output import Source, ToolOutput
from agent.tools.case_features import case_features
from agent.tools.check_combination import check_combination
from agent.tools.check_fda_label import check_fda_label
from agent.tools.comedication import comedication
from agent.tools.compare_context import compare_context
from agent.tools.drug_profile import drug_profile
from agent.tools.search_europepmc import search_europepmc
from agent.tools.signal_detail import signal_detail
from agent.tools.signal_timeline import SignalTimeline, signal_timeline

router = APIRouter()
logger = logging.getLogger(__name__)

SignalKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class DossierRequest(BaseModel):
    ingredient: SignalKey
    pt: SignalKey


class Evidence(BaseModel):
    status: Literal["success", "no_data", "error"]
    sources: list[Source]
    caveats: list[str]


class DossierResponse(BaseModel):
    report: SignalDossier
    route: Route
    writer: Literal["template", "llm", "template_fallback"]
    evidence: dict[str, Evidence]
    timeline: Optional[SignalTimeline] = None


def _run(body: DossierRequest, client: httpx.Client) -> DossierResponse:
    tools = {
        "signal_detail": partial(signal_detail, client=client),
        "case_features": partial(case_features, client=client),
        "compare_context": partial(compare_context, client=client),
        "signal_timeline": partial(signal_timeline, client=client),
        "drug_profile": lambda ingredient, pt: drug_profile(ingredient, client=client),
        "comedication": partial(comedication, client=client),
        "check_fda_label": check_fda_label,
        "search_europepmc": search_europepmc,
        "check_combination": check_combination,
    }
    model = os.getenv("FAERS_DOSSIER_MODEL")
    writer = "template"
    llm_failed = False

    def draft(ingredient, pt, outs, route, reason, feedback=None):
        nonlocal writer, llm_failed
        if model and route == "INVESTIGATE" and not llm_failed:
            try:
                result = make_llm_draft(model, timeout=60)(ingredient, pt, outs, route, reason, feedback)
                if (result.ingredient, result.pt) != (ingredient, pt):
                    raise ValueError("Dossier target mismatch")
                result.disclaimer = SignalDossier.model_fields["disclaimer"].default
                result.short_circuited = False
                writer = "llm"
                return result
            except (anthropic.APIError, TypeError, ValidationError, ValueError):
                logger.warning("Dossier model unavailable or returned invalid output")
                llm_failed = True
                writer = "template_fallback"
        return draft_from_evidence(ingredient, pt, outs, route, reason)

    state = invoke_dossier(build_graph(draft, tools), body.ingredient, body.pt)
    outs: dict[str, ToolOutput] = state["outs"]
    timeline = outs.get("signal_timeline")
    return DossierResponse(
        report=state["dossier"],
        route=state["route"],
        writer=writer,
        timeline=SignalTimeline.model_validate(timeline.data) if timeline and timeline.data else None,
        evidence={
            name: Evidence(status=out.status, sources=out.sources, caveats=out.caveats)
            for name, out in outs.items()
        },
    )


@router.post("/dossier", response_model=DossierResponse)
async def dossier(body: DossierRequest, request: Request) -> DossierResponse:
    """Investigate one signal using the existing serving and evidence tools."""
    loop = asyncio.get_running_loop()
    # Run blocking graph/model calls off the event loop. Reuse the serving routes
    # through ASGI so internal lookups work on any port and behind a proxy.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app, raise_app_exceptions=False),
        base_url="http://faers.internal",
    ) as local:
        def send(req: httpx.Request) -> httpx.Response:
            future = asyncio.run_coroutine_threadsafe(local.send(req), loop)
            response = future.result()
            return httpx.Response(response.status_code, headers=response.headers, content=response.content)

        with httpx.Client(transport=httpx.MockTransport(send), base_url=str(local.base_url)) as client:
            return await anyio.to_thread.run_sync(_run, body, client, limiter=request.app.state.dossier_workers)
