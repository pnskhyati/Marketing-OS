"""Prompts, schemas and pure text helpers (faithful port of the generators in vertexAi.js).

Schemas use the Gemini type names ("OBJECT", "STRING", ...) exactly like @google/genai's `Type`.
"""
from __future__ import annotations

import json
import re

O, S, A, N = "OBJECT", "STRING", "ARRAY", "NUMBER"


def _str_list() -> dict:
    return {"type": A, "items": {"type": S}}


CONTENT_GENERATION_SCHEMA = {
    "type": O,
    "properties": {"captions": _str_list(), "imagePrompts": _str_list(), "videoScript": {"type": S}},
    "required": ["captions", "imagePrompts", "videoScript"],
}

PLATFORM_VIRAL_PLAYBOOK = """
Use the topic's industry/niche to pick formats that actually win reach there (not generic marketing fluff).

LinkedIn — pick ONE per post: document/PDF carousel slide copy (5–8 slides as numbered sections in content); contrarian hook + numbered insights + soft CTA; mini case study (problem → approach → outcome); "myth vs reality" list; poll-style opener + discussion question. B2B/regulated niches (health, fintech, gov): lead with trust, outcomes, compliance-aware wording — no reckless medical/financial claims.

Facebook (Page) — pick ONE: conversational story + question; short native video/Reels script (hook in first line); shareable listicle; community poll framing; link teaser with curiosity gap. Favor warmth and shareability over corporate jargon.

Instagram / Threads — pick ONE: Reels script (0–3s hook, beats, on-screen text cues); carousel (6 cards max); single-image caption with line breaks + save-worthy tips; before/after or myth-bust carousel. Specify square or 4:5 visual direction in imagePrompt.

X (Twitter) — pick ONE: 4–8 tweet thread; single punchy post under 280 chars; hot take + quote-tweet bait; list thread with emoji bullets sparingly. Optimize for replies and reposts.

Each post must be a DIFFERENT layout/format. Respect platform character norms. Hashtags: LinkedIn 3–5, Instagram 8–15, Facebook 2–5, X 1–3.

CONTENT SHAPE (mandatory — do not reuse the same slide deck on every platform):
- Instagram carousel: content MUST start with "Caption:" (2–4 lines for the feed — hook, value, CTA, location if relevant). Then a blank line, then "Cards:" and numbered lines "1. …" through "6. …" (short on-image text per card). Do NOT prefix lines with "Slide 1:" or "Slide 2:". Also fill carouselImagePrompts with the SAME number of entries as Cards — each prompt describes a 4:5 photoreal scene for that card (dental clinic, local context, etc.), consistent series style, NO readable text in the image.
- Instagram single-image / Reels: one flowing caption only — NO "Slide" labels, NO "Cards:" section.
- X (Twitter): NEVER use "Slide", "Card", or carousel labels. Use a thread: each paragraph starts with "1/6", "2/6", … and each block must be ≤280 characters (including the counter). Shorter, punchier lines than Instagram. Put hashtags only in the hashtags JSON field, not repeated in every tweet.
- LinkedIn / Facebook: use their native formats from the playbook above — not Instagram carousel slide scripts copied verbatim."""

TOPIC_SOCIAL_PACK_SCHEMA = {
    "type": O,
    "properties": {
        "topicSummary": {"type": S},
        "nicheAudience": {"type": S},
        "posts": {
            "type": A,
            "items": {
                "type": O,
                "properties": {
                    "platform": {"type": S},
                    "viralFormat": {"type": S},
                    "whyThisFormat": {"type": S},
                    "content": {"type": S},
                    "hashtags": _str_list(),
                    "imagePrompt": {"type": S},
                    "aspectRatio": {"type": S},
                    "carouselImagePrompts": {
                        "type": A,
                        "items": {"type": S},
                        "description": "Instagram carousel only: one image prompt per card (4:5), same visual series, scene matches card message, no text in image",
                    },
                },
                "required": ["platform", "viralFormat", "whyThisFormat", "content", "hashtags", "imagePrompt"],
            },
        },
    },
    "required": ["topicSummary", "nicheAudience", "posts"],
}

SOCIAL_REPLY_SCHEMA = {
    "type": O,
    "properties": {
        "suggestedReply": {"type": S},
        "productRecommendation": {
            "type": O,
            "properties": {
                "name": {"type": S},
                "reasoning": {"type": S},
                "productImagePrompt": {"type": S},
                "recipes": {
                    "type": A,
                    "items": {
                        "type": O,
                        "properties": {"name": {"type": S}, "ingredients": _str_list()},
                        "required": ["name", "ingredients"],
                    },
                },
            },
            "required": ["name", "reasoning", "productImagePrompt", "recipes"],
        },
        "leadTemperature": {"type": S, "enum": ["hot", "warm", "cold"]},
        "leadScore": {"type": N},
        "intentSummary": {"type": S},
    },
    "required": ["suggestedReply", "productRecommendation", "leadTemperature", "leadScore", "intentSummary"],
}

PRODUCT_SHOWCASE_SCHEMA = {
    "type": O,
    "properties": {"description": {"type": S}, "imagePrompt": {"type": S}},
    "required": ["description", "imagePrompt"],
}

CAMPAIGN_PLAN_SCHEMA = {
    "type": O,
    "properties": {
        "campaignTitle": {"type": S},
        "slogan": {"type": S},
        "personas": {
            "type": A,
            "items": {
                "type": O,
                "properties": {"name": {"type": S}, "description": {"type": S}, "motivations": _str_list()},
                "required": ["name", "description", "motivations"],
            },
        },
        "messagingPillars": {
            "type": A,
            "items": {
                "type": O,
                "properties": {"pillar": {"type": S}, "description": {"type": S}},
                "required": ["pillar", "description"],
            },
        },
        "rolloutPlan": {
            "type": A,
            "items": {
                "type": O,
                "properties": {
                    "phase": {"type": S},
                    "duration": {"type": S},
                    "objective": {"type": S},
                    "platforms": {
                        "type": A,
                        "items": {
                            "type": O,
                            "properties": {"platform": {"type": S}, "contentIdeas": _str_list()},
                            "required": ["platform", "contentIdeas"],
                        },
                    },
                },
                "required": ["phase", "duration", "objective", "platforms"],
            },
        },
        "kpis": _str_list(),
    },
    "required": ["campaignTitle", "slogan", "personas", "messagingPillars", "rolloutPlan", "kpis"],
}

LINKEDIN_POST_SCHEMA = {
    "type": A,
    "items": {
        "type": O,
        "properties": {
            "headline": {"type": S},
            "content": {"type": S},
            "hashtags": _str_list(),
            "imagePrompt": {"type": S},
        },
        "required": ["headline", "content", "hashtags", "imagePrompt"],
    },
}

INSIGHTS_SCHEMA = {
    "type": O,
    "properties": {"summary": {"type": S}, "tips": _str_list()},
    "required": ["summary", "tips"],
}

DISPLAY_CHART_DECLARATION = {
    "name": "displayChart",
    "description": "Displays a chart for visualizing comparison data.",
    "parameters": {
        "type": O,
        "properties": {
            "title": {"type": S},
            "data": {
                "type": A,
                "items": {
                    "type": O,
                    "properties": {"name": {"type": S}, "value": {"type": N}},
                    "required": ["name", "value"],
                },
            },
        },
        "required": ["title", "data"],
    },
}

OCR_PROMPT = (
    "Transcribe ALL text in this document exactly as written, in reading order. Keep headings on their own lines, "
    'render tables as plain rows with columns separated by " | ", and keep prices, phone numbers and dates exactly. '
    "Do not summarize, translate, explain or add anything. If there is no readable text, reply with exactly: NO_TEXT"
)

GEO_SYSTEM = (
    "You are an AI search assistant. Answer the question helpfully, the way you would for a customer choosing a provider. "
    "Name specific companies where relevant and do not favour any particular one. Use Google Search for current information."
)


def copilot_system(voice: str) -> str:
    return (
        'You are "Catalyst AI," an elite marketing intelligence assistant.\n'
        f"{voice}\n\n"
        "Give precise, structured answers that match the company voice above.\n"
        "For comparisons, include clear Markdown analysis.\n"
        "If useful, call displayChart with title + data [{name, value}]."
    )


# ---------------------------------------------------------------- pure helpers
_HASHTAG_BLOCK = re.compile(r"\n\n(?:#[A-Za-z0-9_À-ɏ]+(?:\s+#[A-Za-z0-9_À-ɏ]+)*)\s*$")
_SLIDE_SPLIT = re.compile(r"\n(?=Slide\s+\d+\s*[:：])", re.IGNORECASE)
_SLIDE_LEAD = re.compile(r"^Slide\s+\d+\s*[:：]\s*", re.IGNORECASE)


def strip_trailing_hashtag_block(text: object) -> str:
    return _HASHTAG_BLOCK.sub("", str(text or "")).strip()


def normalize_topic_social_post_content(platform: object, raw_content: object) -> str:
    """Fix the common model mistake: the same "Slide N:" carousel pasted on IG and X."""
    content = str(raw_content or "").strip()
    if not content:
        return content

    pl = str(platform or "").lower()
    is_x = "twitter" in pl or pl == "x" or pl.startswith("x ")
    is_ig = "instagram" in pl or "threads" in pl

    slide_blocks = [s for s in _SLIDE_SPLIT.split(content) if s.strip()]
    has_slide_labels = len(slide_blocks) > 1 or bool(_SLIDE_LEAD.match(content))

    def bodies() -> list[str]:
        out = [strip_trailing_hashtag_block(_SLIDE_LEAD.sub("", b, count=1).strip()) for b in slide_blocks]
        return [b for b in out if b]

    if is_x and has_slide_labels:
        items = bodies()
        total = len(items)
        parts = []
        for i, body in enumerate(items):
            prefix = f"{i + 1}/{total} "
            limit = 280
            line = re.sub(r"\s+", " ", body).strip()
            if len(prefix) + len(line) > limit:
                line = f"{line[: limit - len(prefix) - 1].strip()}…"
            parts.append(f"{i + 1}/{total}\n{line}")
        return "\n\n".join(parts)

    if is_ig and has_slide_labels:
        items = bodies()
        hook = items[0] if items else ""
        lines = [
            "Caption:",
            f"{hook}\n\nSwipe for more — save if useful." if len(items) > 1 else hook,
            "",
            "Cards:",
            *[f"{i + 1}. {t}" for i, t in enumerate(items)],
        ]
        return "\n".join(lines)

    return content


DEFAULT_PLATFORMS = ["LinkedIn", "Facebook", "Instagram", "X (Twitter)"]


def build_topic_pack_prompt(topic: str, product: str, audience: str, format_hint: str, platforms: list[str], count: int) -> str:
    if len(platforms) > 1:
        task = f"Create exactly ONE distinct post per platform in this list (do not duplicate formats across platforms): {', '.join(platforms)}."
    else:
        task = f"Create {count} distinct posts for {platforms[0]} only — each must use a DIFFERENT viral format/layout from the playbook."
    hint = f"- Preferred format angle: {format_hint}" if format_hint else ""
    return (
        "TOPIC / BRIEF (this drives niche, angle, and format choice):\n"
        f'"""{str(topic or "").strip()}"""\n\n'
        "Brand context:\n"
        f"- Company / product: {product or 'the brand'}\n"
        f"- Target audience: {audience or 'target buyers'}\n"
        f"{hint}\n\n"
        f"{task}\n\n"
        f"{PLATFORM_VIRAL_PLAYBOOK}\n\n"
        "Return JSON with topicSummary, nicheAudience, and posts[]. Each content field must be ready to paste and MUST follow "
        "CONTENT SHAPE rules for that post's platform. imagePrompt must describe visuals optimized for that platform "
        "(infographic, carousel cover, reel thumbnail, etc.). Do not invent fake statistics or regulated claims; "
        "use illustrative framing when data is not provided."
    )


def topic_pack_system(voice: str) -> str:
    return (
        "You are a multi-platform growth strategist who adapts viral organic formats to each niche.\n"
        f"{voice}\n"
        "CRITICAL: Every post must match the brand voice block and fit the topic niche "
        "(e.g. healthcare + AI → credible, educational, trust-first)."
    )


def build_content_ideas_prompt(d: dict, voice: str) -> str:
    platform = d.get("platform")
    if platform == "LinkedIn Post":
        instruction = "For the 'captions' field, generate 3 complete, professional LinkedIn posts."
    else:
        instruction = f"For the 'captions' field, generate 3 concise captions for {platform}."
    return (
        "You are an expert marketing content creator.\n"
        f"{voice}\n\n"
        "Campaign Details:\n"
        f"- Product: {d.get('product')}\n"
        f"- Goal: {d.get('goal')}\n"
        f"- Target Audience: {d.get('audience')}\n"
        f"- Platform: {platform}\n"
        f"{instruction}\n\n"
        "CRITICAL: Every caption must follow the WRITING / COMPANY BRAND VOICE block above.\n"
        "Also provide 2 imagePrompts and a short videoScript."
    )


def build_social_reply_prompt(platform: object, comment: object, voice: str) -> str:
    return (
        "You are a Social Media + Lead Gen Manager.\n"
        f"{voice}\n\n"
        f"Customer comment / DM on {platform}:\n"
        f'"""{comment}"""\n\n'
        "1) Craft a helpful brand reply that STRICTLY matches the voice block above.\n"
        "2) Recommend a product, image prompt, and 3 cocktail recipes (or relevant serves).\n"
        "3) Score this as a sales lead for lead generation:\n"
        '   - leadTemperature: "hot" = clear buy/try intent, asking where to buy, price, availability, ready to purchase soon;\n'
        '     "warm" = interested / comparing / asking for suggestions but not ready yet;\n'
        '     "cold" = casual praise, meme, general chat, low purchase intent.\n'
        "   - leadScore: integer 0–100 (hot usually 75–100, warm 40–74, cold 0–39).\n"
        "   - intentSummary: one short sentence explaining the score."
    )


def build_product_showcase_prompt(name: str) -> str:
    return f'For Nexora product "{name}", return a short premium description and a luxury studio imagePrompt.'


def build_campaign_plan_prompt(brief: str, voice: str) -> str:
    return (
        "You are a marketing strategist.\n"
        f"{voice}\n\n"
        f'Brief: "{brief}".\n'
        "Build a full digital campaign plan (title, slogan, personas, messaging pillars, 3-phase rollout, KPIs) in the company brand voice."
    )


def linkedin_system(voice: str) -> str:
    return (
        "You are a world-class LinkedIn growth strategist.\n"
        f"{voice}\n"
        "Write posts with strong hooks, clear sections, and hashtags.\n"
        "CRITICAL: Match the voice block above on every post.\n"
        "Always include a detailed imagePrompt for an infographic (flowchart, mindmap, or comparison)."
    )


def _compact_json(v: object) -> str:
    return json.dumps(v if v is not None else {}, separators=(",", ":"), ensure_ascii=False)


def build_linkedin_prompt(source_type: str, data: dict | None, preferences: dict | None, post_count: int) -> str:
    data = data or {}
    prefs = _compact_json(preferences or {})
    if source_type == "ai-guided":
        return (
            f'Generate {post_count} diverse LinkedIn posts for: "{data.get("brief") or ""}". '
            f'Preferences: {prefs}. {data.get("customInstructions") or ""}'
        )
    entries = "\n".join(
        f"- TOPIC: {m.get('title')}" + (f" | CONTENT: {m.get('content')}" if m.get("content") else "")
        for m in (data.get("manualEntries") or [])
    )
    return f"Rewrite these entries into polished LinkedIn posts:\n{entries}\nPreferences: {prefs}"


def linkedin_image_prompt(image_prompt: str) -> str:
    return (
        f"Professional LinkedIn infographic. TYPE: {image_prompt}. "
        "Clean corporate aesthetic, legible text, no LinkedIn logos or brand watermarks."
    )


def build_insights_prompt(posts: list[dict] | None) -> str:
    summaries = "\n".join(f"- {p.get('headline')}: {(p.get('content') or '')[:80]}..." for p in (posts or []))
    return f"Based on these LinkedIn posts, provide Brand Insights JSON with summary and exactly 3 tips.\nPosts:\n{summaries}"


def build_image_prompt(prompt: str, style: dict | None) -> str:
    styled = bool(style and style.get("text"))
    style_block = ""
    if styled:
        refs = (
            "Leave the lower third calm and uncluttered (a headline is added there later). Do not draw any logo or written text. "
            "The attached images are examples of their real posts. Match their look, colors, composition and finish, "
            "but make a NEW image for the brief. Do not copy or reuse any example.\n"
            if style.get("refs")
            else ""
        )
        style_block = f"\nBRAND STYLE (from this business's own previous posts; follow it closely):\n{style['text']}\n{refs}"
    kind = "social media post image" if styled else "ad hero image for a marketing campaign"
    req1 = (
        "Match the BRAND STYLE above for look, colors and composition; use the platform shape from the brief."
        if styled
        else "Photorealistic, campaign-ready, 16:9 composition unless the brief says otherwise."
    )
    return (
        f"You are generating ONE final {kind}. Obey the scene description literally (location, objects, industry, mood, camera).\n\n"
        f"{prompt}\n"
        f"{style_block}\n"
        "Requirements:\n"
        f"- {req1}\n"
        "- Show exactly the business context in the brief (if it says dental clinic, show a believable dental consultation space; if SaaS, show the described product scene).\n"
        "- Do not substitute a generic unrelated office or CRM dashboard unless the brief asks for that.\n"
        '- CRITICAL: Do not render any words, letters, slogans, or headline text in the image (no captions, no "PRECISION", no brand taglines). Headlines belong in the social post, not baked into the photo.\n'
        "- If a screen appears, show abstract charts/UI only — no readable logos or product names on the display.\n"
        "- No watermarks, no garbled typography, no split-screen collage."
    )
