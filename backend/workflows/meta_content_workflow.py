"""Core workflow logic for a multi-business Meta content system (Version 1)."""

from __future__ import annotations

import copy
import json
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional


SUPPORTED_BUSINESSES = {
    "HammerHub",
    "Cortex",
    "Eighteen91",
    "Mister Chips",
    "Funland Amusements",
}

APPROVAL_STATUSES = {"Draft", "Approved", "Rejected", "Generated"}


class WorkflowError(Exception):
    """Raised when a workflow stage fails."""


# Stage stores (simple in-memory storage for V1)
_MONTHLY_PLANS: Dict[str, Dict[str, Any]] = {}
_IDEA_QUEUE: Dict[str, Dict[str, Any]] = {}
_GENERATED_CREATIVES: List[Dict[str, Any]] = []


def _repo_root() -> Path:
    # backend/workflows/meta_content_workflow.py -> repo root
    return Path(__file__).resolve().parents[2]


def _brand_profiles_path() -> Path:
    return _repo_root() / "data" / "brand-profiles.json"


def _safe_agent_call(module_name: str, func_name: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Try to call an external agent function if available; return None if missing."""
    try:
        module = __import__(module_name, fromlist=[func_name])
        fn = getattr(module, func_name)
        return fn(payload)
    except Exception:
        return None


def _read_brand_profiles() -> List[Dict[str, Any]]:
    path = _brand_profiles_path()
    if not path.exists():
        raise WorkflowError(f"Brand profile file not found: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"Invalid JSON in brand profiles: {exc}") from exc

    if not isinstance(data, list):
        raise WorkflowError("Brand profiles must be a JSON array.")
    return data


def _find_business_profile(business_id: str) -> Dict[str, Any]:
    if business_id not in SUPPORTED_BUSINESSES:
        raise WorkflowError(f"Unsupported business '{business_id}'.")

    profiles = _read_brand_profiles()
    for profile in profiles:
        if profile.get("business_name") == business_id or profile.get("business_id") == business_id:
            return profile
    raise WorkflowError(f"Business profile not found for '{business_id}'.")


def load_business_context(business_id: str) -> Dict[str, Any]:
    """Stage 1-2: select business, then load business context from /data/brand-profiles.json."""
    profile = _find_business_profile(business_id)

    # Agent coordination: attempt to enrich with dedicated context agent, fallback to raw profile.
    enriched = _safe_agent_call("backend.agents.business_context", "build_business_context", {"profile": profile})
    return {
        "stage": "business_context_loaded",
        "business_id": business_id,
        "business_name": profile.get("business_name", business_id),
        "context": enriched if enriched is not None else profile,
    }


def _next_month_yyyy_mm() -> str:
    today = date.today()
    year = today.year + (1 if today.month == 12 else 0)
    month = 1 if today.month == 12 else today.month + 1
    return f"{year:04d}-{month:02d}"


def generate_monthly_plan(business_id: str, month: str, posts_per_week: int) -> Dict[str, Any]:
    """Stage 3-4: create monthly plan and split into weekly Meta campaign ideas."""
    if posts_per_week <= 0:
        raise WorkflowError("posts_per_week must be greater than zero.")

    ctx_payload = load_business_context(business_id)
    context = ctx_payload["context"]
    business_name = ctx_payload["business_name"]

    plan_id = f"plan_{uuid.uuid4().hex[:10]}"
    content_pillars = context.get("content_pillars") or ["Awareness", "Engagement", "Conversion"]

    weekly_plan: List[Dict[str, Any]] = []
    for week_number in range(1, 5):
        week_theme = f"Week {week_number}: {context.get('monthly_theme', 'Local engagement')}"
        week_objective = f"Drive Meta engagement for week {week_number}."

        ideas: List[Dict[str, Any]] = []
        for slot in range(posts_per_week):
            pillar = content_pillars[slot % len(content_pillars)]
            idea_id = f"idea_{uuid.uuid4().hex[:10]}"
            idea = {
                "idea_id": idea_id,
                "business_id": business_id,
                "plan_id": plan_id,
                "title": f"{business_name} Meta idea W{week_number}-{slot + 1}",
                "platform": "Meta",
                "objective": week_objective,
                "content_pillar": pillar,
                "copy_hook": f"Discover {business_name} this week in Whitby.",
                "visual_hook": f"Authentic scenes linked to {pillar.lower()}.",
                "image_prompt": f"Meta ad creative for {business_name}, {pillar}, 4:5, bright, engaging.",
                "headline_direction": f"Showcase {business_name} value for local families.",
                "CTA_direction": "Plan your visit today",
                "aspect_ratio": "4:5",
                "priority_score": max(1, 100 - (week_number * 10 + slot)),
                "status": "Draft",
            }
            ideas.append(idea)
            _IDEA_QUEUE[idea_id] = copy.deepcopy(idea)

        weekly_plan.append(
            {
                "week_number": week_number,
                "weekly_theme": week_theme,
                "weekly_objective": week_objective,
                "meta_ideas": ideas,
            }
        )

    plan = {
        "plan_id": plan_id,
        "business_id": business_id,
        "business_name": business_name,
        "month": month,
        "monthly_objective": context.get("monthly_objective", "Grow awareness and footfall via Meta content."),
        "monthly_theme": context.get("monthly_theme", "Community and seasonal experiences"),
        "key_message": context.get("key_message", f"{business_name} offers memorable social experiences."),
        "target_audience": context.get("target_audience", "Local residents and visitors"),
        "content_pillars": content_pillars,
        "weekly_plan": weekly_plan,
    }

    # Agent coordination: optional planner agent can refine plan structure.
    refined = _safe_agent_call("backend.agents.monthly_planner", "refine_monthly_plan", {"plan": plan, "context": context})
    if refined and isinstance(refined, dict):
        plan = refined

    _MONTHLY_PLANS[plan_id] = copy.deepcopy(plan)
    return {"stage": "monthly_plan_generated", "plan": plan}


def approve_idea(idea_id: str) -> Dict[str, Any]:
    """Stage 5-6: move an idea from Draft to Approved."""
    idea = _IDEA_QUEUE.get(idea_id)
    if not idea:
        raise WorkflowError(f"Idea '{idea_id}' not found.")
    if idea["status"] == "Rejected":
        raise WorkflowError("Rejected ideas cannot be approved without re-drafting.")

    idea["status"] = "Approved"
    return {"stage": "idea_approved", "idea": copy.deepcopy(idea)}


def reject_idea(idea_id: str) -> Dict[str, Any]:
    """Stage 5-6: mark an idea as Rejected."""
    idea = _IDEA_QUEUE.get(idea_id)
    if not idea:
        raise WorkflowError(f"Idea '{idea_id}' not found.")

    idea["status"] = "Rejected"
    return {"stage": "idea_rejected", "idea": copy.deepcopy(idea)}


def get_approved_ideas() -> Dict[str, Any]:
    """Return only ideas that are approved and can proceed to creative generation."""
    approved = [copy.deepcopy(i) for i in _IDEA_QUEUE.values() if i.get("status") == "Approved"]
    return {"stage": "approved_ideas_list", "ideas": approved}


def generate_creative_from_idea(idea_id: str) -> Dict[str, Any]:
    """Stage 7-11: text + image generation, combination, storage, and final preview."""
    idea = _IDEA_QUEUE.get(idea_id)
    if not idea:
        raise WorkflowError(f"Idea '{idea_id}' not found.")
    if idea.get("status") != "Approved":
        raise WorkflowError("Only approved ideas can generate creatives.")

    context = load_business_context(idea["business_id"])
    business_name = context["business_name"]

    # Stage 7: generate Meta text through text creator agent when available.
    text_output = _safe_agent_call("backend.agents.meta_text_creator", "generate_meta_text", {"idea": idea, "context": context}) or {
        "primary_text": f"Family-friendly fun awaits at {business_name}. Enjoy games, laughter, and shared moments.",
        "headline": f"Make memories at {business_name}",
        "description": "Perfect for families, friends, and visitors exploring Whitby.",
        "cta": "Plan your visit",
        "hook_variations": [
            "Rainy day in Whitby? We've got your fun sorted.",
            "Bring everyone together for classic and modern arcade fun.",
        ],
    }

    # Stage 8: generate AI image through image generator agent when available.
    image_output = _safe_agent_call("backend.agents.image_generator", "generate_image", {"idea": idea, "context": context}) or {
        "generated_image_path": f"/generated/{idea_id}.png",
        "image_prompt": idea["image_prompt"],
    }

    # Stage 9-11: combine into one creative object, store, return preview.
    creative = {
        "creative_id": f"creative_{uuid.uuid4().hex[:10]}",
        "business_id": idea["business_id"],
        "business_name": business_name,
        "campaign_title": idea["title"],
        "platform": "Meta",
        "primary_text": text_output["primary_text"],
        "headline": text_output["headline"],
        "description": text_output["description"],
        "cta": text_output["cta"],
        "generated_image_path": image_output["generated_image_path"],
        "image_prompt": image_output.get("image_prompt", idea["image_prompt"]),
        "status": "Generated",
    }

    idea["status"] = "Generated"
    _GENERATED_CREATIVES.append(copy.deepcopy(creative))
    return {"stage": "creative_generated", "creative": creative, "text": text_output, "image": image_output}


def list_generated_creatives() -> Dict[str, Any]:
    """Return all generated creatives kept by the workflow."""
    return {"stage": "generated_creatives_list", "creatives": copy.deepcopy(_GENERATED_CREATIVES)}


def run_full_workflow_test() -> Dict[str, Any]:
    """Run a simple end-to-end test flow focused on Funland Amusements."""
    business_id = "Funland Amusements"
    month = _next_month_yyyy_mm()

    context_payload = load_business_context(business_id)
    context_text = json.dumps(context_payload["context"]).lower()
    if "casino" in context_text and "family" in context_text:
        raise WorkflowError("Funland context must keep adult gaming separate from family-focused campaigns.")

    plan_payload = generate_monthly_plan(business_id=business_id, month=month, posts_per_week=2)
    ideas: List[Dict[str, Any]] = []
    for week in plan_payload["plan"]["weekly_plan"]:
        ideas.extend(week["meta_ideas"])

    if not ideas:
        raise WorkflowError("No campaign ideas generated from monthly plan.")

    strongest = sorted(ideas, key=lambda i: i.get("priority_score", 0), reverse=True)[0]
    approve_idea(strongest["idea_id"])

    generated = generate_creative_from_idea(strongest["idea_id"])
    return generated["creative"]
