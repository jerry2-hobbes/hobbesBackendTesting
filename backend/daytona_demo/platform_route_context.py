"""Core Hobbes platform route context for interactive sandbox demos."""

from __future__ import annotations

from urllib.parse import urlparse


CORE_PLATFORM_ROUTE_CONTEXT: tuple[dict[str, str], ...] = (
    {
        "key": "home",
        "route": "/",
        "page": "Home",
        "context": (
            "Command center for demo performance. Shows natural-language Ask Hobbes, total sessions, "
            "qualification rate, avg session length, high-intent leads, traffic sources, device mix, "
            "trends, and recent sessions."
        ),
        "talk_track": (
            "This is the GTM command center: teams can see whether the demo agent is creating real "
            "buyer engagement, not just traffic."
        ),
    },
    {
        "key": "ask_hobbes",
        "route": "/ask-hobbes",
        "page": "Ask Hobbes",
        "context": "Analytical copilot over sessions, prospects, objections, intents, outcomes, and evidence-backed session details.",
        "talk_track": "Ask Hobbes lets GTM teams query buyer behavior directly instead of digging through transcripts.",
    },
    {
        "key": "sessions",
        "route": "/analytics/sessions",
        "page": "Sessions",
        "context": "Master-detail audit trail of every buyer interaction. Filters by search, qualification, booking, session status, and date.",
        "talk_track": "Every conversation becomes reviewable sales intelligence, with transcript, playback, summary, and qualification data.",
    },
    {
        "key": "session_detail",
        "route": "/analytics/sessions?sessionId=...",
        "page": "Session Detail",
        "context": (
            "Shows playback, transcript, visible demo content, profile metadata, summary, buying intent, "
            "sentiment, objections, opportunities, next steps, qualification, booking state, and moments."
        ),
        "talk_track": "This is where a rep sees what happened, what the buyer cared about, and what to do next.",
    },
    {
        "key": "people",
        "route": "/people",
        "page": "People",
        "context": (
            "Buyer-level rollup across sessions. Shows total persons, avg sessions/person, high-intent leads, "
            "qualified leads, source, location, time spent, intent, and qualification."
        ),
        "talk_track": "People turns anonymous demo sessions into buyer profiles and repeat-engagement signals.",
    },
    {
        "key": "person_detail",
        "route": "/people/:email",
        "page": "Person Detail",
        "context": "Full history for one visitor, including metadata, all sessions, transcripts, playback, and snapshot insights.",
        "talk_track": "This is the buyer dossier a rep can use before following up.",
    },
    {
        "key": "accounts",
        "route": "/accounts",
        "page": "Accounts",
        "context": (
            "Company/domain-level rollup. Aggregates users, sessions, account health, high-intent users, "
            "qualified users, and engagement."
        ),
        "talk_track": "Accounts turns individual activity into account-level buying intent for ABM and sales prioritization.",
    },
    {
        "key": "account_detail",
        "route": "/accounts/:account_domain",
        "page": "Account Detail",
        "context": (
            "Company summary, enrichment status, account health, users from that domain, sessions, total time, "
            "high-intent users, and user-level summaries."
        ),
        "talk_track": "This shows whether a company is meaningfully engaging across multiple people, not just one visitor.",
    },
    {
        "key": "knowledge_gaps",
        "route": "/knowledge-gaps",
        "page": "Knowledge Gaps",
        "context": (
            "Self-improvement loop. Surfaces topics the agent struggled with, evidence from sessions, suggested "
            "actions, resolution state, run history, and prompt-update flows."
        ),
        "talk_track": "Hobbes learns from what buyers ask. Gaps become actionable prompt and knowledge improvements.",
    },
    {
        "key": "agents",
        "route": "/agents",
        "page": "Agent Versions",
        "context": (
            "Release management for agent behavior. Shows live, staging, latest draft, version history, preview "
            "options, compare, deploy to staging, and publish live."
        ),
        "talk_track": "Teams can safely improve the agent without pushing unreviewed behavior straight to production.",
    },
    {
        "key": "coach_new_version",
        "route": "/agents/create-version",
        "page": "Coach New Version",
        "context": (
            "Guided prompt improvement flow. Can analyze insights or accept user feedback, generate prompt changes, "
            "evaluate, and save a new staging version."
        ),
        "talk_track": "This is how teams turn observations into a better sales agent, with review and staging before launch.",
    },
    {
        "key": "agent_configure",
        "route": "/agents/configure",
        "page": "Agent Configure",
        "context": (
            "Configuration for status, contact email, voice, speaking style, conversation control, content access, "
            "calendar link, entry modal, launcher trigger, and launch state."
        ),
        "talk_track": "This controls how the visitor-facing agent sounds, behaves, captures leads, launches, and books follow-up.",
    },
    {
        "key": "training",
        "route": "/training",
        "page": "Agent Training",
        "context": (
            "Training workspace for product knowledge and simulations. Training tab manages knowledge sources; "
            "Simulations tab evaluates agent behavior with generated personas."
        ),
        "talk_track": "This is where teams teach Hobbes the product and test whether it handles realistic buyer conversations.",
    },
    {
        "key": "training_detail",
        "route": "/training/:interviewerId",
        "page": "Training Detail",
        "context": (
            "Shows attached sources, canonical knowledge, open questions, ingestion batches, prompt impact, "
            "sessions, and apply-latest-knowledge state."
        ),
        "talk_track": "This page shows what Hobbes has actually learned and whether that knowledge has been applied to the live agent.",
    },
    {
        "key": "knowledge_base",
        "route": "/background",
        "page": "Knowledge Base",
        "context": (
            "Source library for documents, URLs, docs sites, and videos. Shows extraction status, summaries, product "
            "facets, features, value props, use cases, pricing, objections, integrations, crawl status, refresh, and full recrawl."
        ),
        "talk_track": "The Knowledge Base is the factual grounding layer behind the agent.",
    },
    {
        "key": "asset_library",
        "route": "/content-library",
        "page": "Asset Library",
        "context": (
            "Library for decks and videos. Decks can be activated; videos are processed and segmented into reusable "
            "demo content. Also launches new recordings."
        ),
        "talk_track": "This is where sales assets become agent-usable proof: decks, demos, and segmented walkthroughs.",
    },
    {
        "key": "presentation_viewer",
        "route": "/content-library/presentation/:presentationId",
        "page": "Presentation Viewer",
        "context": "Detailed viewer for uploaded decks and slide assets.",
        "talk_track": "Deck content can support concise commercial or conceptual explanations.",
    },
    {
        "key": "video_viewer",
        "route": "/content-library/video/:videoId",
        "page": "Video Viewer",
        "context": "Detailed viewer for uploaded demo videos and segment processing.",
        "talk_track": "Video assets become searchable product proof the agent can use during conversations.",
    },
    {
        "key": "product_studio",
        "route": "/demo-studio",
        "page": "Product Studio",
        "context": (
            "Managed browser recording workspace. Launches recording sessions, accepts attachments, reviews generated "
            "segments, handles duplicates/replacements, and adds approved segments to the catalog."
        ),
        "talk_track": "Product Studio is how teams create polished demo content from real product walkthroughs.",
    },
    {
        "key": "studio_session",
        "route": "/demo-studio/sessions/:sessionId",
        "page": "Studio Session",
        "context": "Live recording environment with managed browser, mic controls, pause/resume, stop, uploaded files, and processing into content.",
        "talk_track": "This is the capture surface for creating new product walkthroughs.",
    },
    {
        "key": "performance",
        "route": "/performance",
        "page": "Performance",
        "context": "Evaluation surface for rubric and baseline score trends across live or eval data. Includes rubric creation and detail inspection.",
        "talk_track": "Performance gives teams a measurable quality layer for the agent, not just anecdotal feedback.",
    },
    {
        "key": "integrations",
        "route": "/integrations",
        "page": "Integrations",
        "context": "Connects Slack, HubSpot, Attio, Salesforce-coming-soon, and custom webhooks.",
        "talk_track": "This is how buyer intent and session context flow into the team's GTM systems.",
    },
    {
        "key": "webhooks",
        "route": "/integrations/webhooks",
        "page": "Webhooks",
        "context": "Configures outbound event delivery for qualified, booked, and active-session events; supports test payloads and filters.",
        "talk_track": "Webhooks let teams route Hobbes signals into their own workflows.",
    },
    {
        "key": "crm_setup",
        "route": "/integrations/:crmId",
        "page": "CRM Setup",
        "context": "Setup guide for sending lead/session events and sales summaries into HubSpot or Attio workflows.",
        "talk_track": "CRM setup makes the demo intelligence operational for sales follow-up.",
    },
    {
        "key": "settings",
        "route": "/organization-settings",
        "page": "Settings",
        "context": "Organization branding, logo, members, roles, custom domain, install guide, and danger-zone admin controls.",
        "talk_track": "Settings covers the operational pieces: brand, team access, domain, and deployment.",
    },
    {
        "key": "installation",
        "route": "/installation",
        "page": "Installation",
        "context": "Deployment checklist for domain, widget script, and lead notifications.",
        "talk_track": "Installation is the path from configured agent to live website experience.",
    },
)


def core_platform_route_context_for_prompt() -> str:
    lines: list[str] = []
    for route_context in CORE_PLATFORM_ROUTE_CONTEXT:
        lines.append(
            f"- {route_context['route']} ({route_context['page']}): "
            f"{route_context['context']} Talk track: {route_context['talk_track']}"
        )
    return "\n".join(lines)


def platform_route_context_by_path(path_or_url: str) -> dict[str, str] | None:
    parsed = urlparse(path_or_url)
    path = parsed.path or path_or_url or "/"
    query = parsed.query
    if not path.startswith("/"):
        path = f"/{path}"

    if path == "/analytics/sessions" and "sessionId=" in query:
        return _route_context_by_route("/analytics/sessions?sessionId=...")

    for route_context in CORE_PLATFORM_ROUTE_CONTEXT:
        route = route_context["route"]
        if route.endswith("?sessionId=..."):
            continue
        if ":" in route:
            prefix = route.split(":", 1)[0]
            if path.startswith(prefix) and len(path) > len(prefix.rstrip("/")):
                return route_context
            continue
        if path == route:
            return route_context
    return None


def _route_context_by_route(route: str) -> dict[str, str] | None:
    return next(
        (
            route_context
            for route_context in CORE_PLATFORM_ROUTE_CONTEXT
            if route_context["route"] == route
        ),
        None,
    )
