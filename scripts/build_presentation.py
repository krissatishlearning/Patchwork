"""
Generate Patchwork prototype presentation (PowerPoint).
Run: python scripts/build_presentation.py
Output: patchwork_presentation.pptx (in project root)
"""
from pathlib import Path

from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_FILE = PROJECT_ROOT / "patchwork_presentation.pptx"

# Theme
NAVY = RGBColor(0x1A, 0x36, 0x5D)
NAVY_LIGHT = RGBColor(0x2C, 0x52, 0x82)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GRAY_DARK = RGBColor(0x2D, 0x37, 0x48)
GRAY_LIGHT = RGBColor(0xF7, 0xFA, 0xFC)
GRAY_BORDER = RGBColor(0xE2, 0xE8, 0xF0)
SUBTITLE_GRAY = RGBColor(0xE2, 0xE8, 0xF0)


def set_slide_background(slide, color):
    background = slide.background
    fill = background.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_footer(slide, slide_num=None):
    """Footer: 'Patchwork — AI Dev Agent' and optional slide number."""
    y = 6.9
    if slide_num is not None:
        tx = slide.shapes.add_textbox(Inches(0.6), Inches(y), Inches(7), Inches(0.35))
        tf = tx.text_frame
        p = tf.paragraphs[0]
        p.text = "Patchwork — AI Dev Agent"
        p.font.size = Pt(9)
        p.font.color.rgb = GRAY_DARK
        tx2 = slide.shapes.add_textbox(Inches(8.8), Inches(y), Inches(0.5), Inches(0.35))
        tf2 = tx2.text_frame
        p2 = tf2.paragraphs[0]
        p2.text = str(slide_num)
        p2.font.size = Pt(9)
        p2.font.color.rgb = GRAY_DARK
        p2.alignment = PP_ALIGN.RIGHT
    else:
        tx = slide.shapes.add_textbox(Inches(0.6), Inches(y), Inches(8.8), Inches(0.35))
        tf = tx.text_frame
        p = tf.paragraphs[0]
        p.text = "Patchwork — AI Dev Agent"
        p.font.size = Pt(9)
        p.font.color.rgb = GRAY_DARK


def add_title_slide(prs, title, subtitle=""):
    layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(layout)
    set_slide_background(slide, NAVY)

    tx = slide.shapes.add_textbox(Inches(0.6), Inches(2.4), Inches(8.8), Inches(1.0))
    tf = tx.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = title
    p.font.size = Pt(44)
    p.font.bold = True
    p.font.color.rgb = WHITE
    p.alignment = PP_ALIGN.CENTER

    if subtitle:
        tx2 = slide.shapes.add_textbox(Inches(0.6), Inches(3.5), Inches(8.8), Inches(0.9))
        tf2 = tx2.text_frame
        p2 = tf2.paragraphs[0]
        p2.text = subtitle
        p2.font.size = Pt(20)
        p2.font.color.rgb = SUBTITLE_GRAY
        p2.alignment = PP_ALIGN.CENTER
    return slide


def add_agenda_slide(prs, items):
    """Agenda slide with numbered items."""
    layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(layout)
    set_slide_background(slide, GRAY_LIGHT)

    tx_title = slide.shapes.add_textbox(Inches(0.6), Inches(0.5), Inches(8.8), Inches(0.6))
    p_title = tx_title.text_frame.paragraphs[0]
    p_title.text = "Agenda"
    p_title.font.size = Pt(28)
    p_title.font.bold = True
    p_title.font.color.rgb = NAVY

    body = slide.shapes.add_textbox(Inches(1.0), Inches(1.4), Inches(8), Inches(5))
    tf = body.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.add_paragraph() if i else tf.paragraphs[0]
        p.text = item
        p.font.size = Pt(18)
        p.font.color.rgb = GRAY_DARK
        p.space_after = Pt(14)
        p.level = 0
    add_footer(slide)
    return slide


def add_section_slide(prs, title, slide_num=None):
    layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(layout)
    set_slide_background(slide, GRAY_LIGHT)

    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(10), Inches(1.05))
    bar.fill.solid()
    bar.fill.fore_color.rgb = NAVY
    bar.line.fill.background()

    tx = slide.shapes.add_textbox(Inches(0.6), Inches(1.35), Inches(8.8), Inches(0.9))
    p = tx.text_frame.paragraphs[0]
    p.text = title
    p.font.size = Pt(32)
    p.font.bold = True
    p.font.color.rgb = NAVY
    add_footer(slide, slide_num)
    return slide


def add_content_slide(prs, title, bullets, max_bullets=5, slide_num=None):
    layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(layout)
    set_slide_background(slide, GRAY_LIGHT)

    tx_title = slide.shapes.add_textbox(Inches(0.6), Inches(0.45), Inches(8.8), Inches(0.65))
    p_title = tx_title.text_frame.paragraphs[0]
    p_title.text = title
    p_title.font.size = Pt(26)
    p_title.font.bold = True
    p_title.font.color.rgb = NAVY

    body = slide.shapes.add_textbox(Inches(0.6), Inches(1.2), Inches(8.8), Inches(5.2))
    tf = body.text_frame
    tf.word_wrap = True
    for i, b in enumerate(bullets[:max_bullets]):
        p = tf.add_paragraph() if i else tf.paragraphs[0]
        p.text = b
        p.font.size = Pt(15)
        p.font.color.rgb = GRAY_DARK
        p.space_after = Pt(10)
        p.level = 0
    add_footer(slide, slide_num)
    return slide


def add_flow_diagram_slide(prs, slide_num=None):
    """Visual flow: Jira → Clone → LLM → PR → Jira."""
    layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(layout)
    set_slide_background(slide, GRAY_LIGHT)

    tx_title = slide.shapes.add_textbox(Inches(0.6), Inches(0.45), Inches(8.8), Inches(0.6))
    p_title = tx_title.text_frame.paragraphs[0]
    p_title.text = "High-level flow"
    p_title.font.size = Pt(26)
    p_title.font.bold = True
    p_title.font.color.rgb = NAVY

    # Rounded rectangles for each step (left to right)
    box_w, box_h = 1.5, 0.85
    centers = [(1.5, 3.8), (3.2, 3.8), (5.0, 3.8), (6.8, 3.8), (8.5, 3.8)]
    labels = ["Jira\nTicket", "Clone &\nBranch", "LLM\nFix", "Push &\nPR", "Jira\nUpdate"]

    for (cx, cy), label in zip(centers, labels):
        left = cx - box_w / 2
        top = cy - box_h / 2
        shape = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(left), Inches(top), Inches(box_w), Inches(box_h),
        )
        shape.fill.solid()
        shape.fill.fore_color.rgb = NAVY_LIGHT
        shape.line.color.rgb = NAVY
        shape.text_frame.paragraphs[0].text = label
        shape.text_frame.paragraphs[0].font.size = Pt(11)
        shape.text_frame.paragraphs[0].font.bold = True
        shape.text_frame.paragraphs[0].font.color.rgb = WHITE
        shape.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        shape.text_frame.word_wrap = True

    # Arrows between boxes (simple rectangles as arrows)
    arrow_y = 3.8 - 0.08
    arrow_h = 0.16
    for i in range(4):
        x1 = centers[i][0] + box_w / 2 + 0.05
        x2 = centers[i + 1][0] - box_w / 2 - 0.05
        arr = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(x1), Inches(arrow_y), Inches(x2 - x1), Inches(arrow_h),
        )
        arr.fill.solid()
        arr.fill.fore_color.rgb = GRAY_BORDER
        arr.line.fill.background()

    add_footer(slide, slide_num)
    return slide


def main():
    prs = Presentation()
    prs.slide_width = Inches(10)
    prs.slide_height = Inches(7.5)

    n = 0

    # Title
    add_title_slide(prs, "Patchwork", "AI Dev Agent — Jira → LLM → GitHub PR")
    n += 1

    # Agenda
    add_agenda_slide(prs, [
        "What Patchwork does",
        "High-level flow",
        "Happy path",
        "Negative paths",
        "Architecture & config",
        "Summary",
    ])
    n += 1

    # What it does
    add_section_slide(prs, "What Patchwork does", n + 1)
    n += 1

    add_content_slide(prs, "From ticket to PR", [
        "Polls Jira for tickets in status « AI Ready to Work »",
        "Reads repo from ticket description: Repository: [URL]",
        "Clones repo, creates branch patchwork/{TICKET-KEY}_fix",
        "Sends ticket + code to Claude (or Ollama) to generate the fix",
        "Commits, pushes, opens a GitHub PR with label patchwork-ai",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "After the PR", [
        "Posts PR link on Jira and moves ticket to « Ready for Review »",
        "Optional: wait for CI; optional: handle /ai-fix review comments",
        "When the PR is approved → moves ticket to « Ready to Accept »",
    ], slide_num=n + 1)
    n += 1

    # Flow
    add_section_slide(prs, "End-to-end flow", n + 1)
    n += 1

    add_flow_diagram_slide(prs, n + 1)
    n += 1

    add_content_slide(prs, "Happy path — Pickup & validate", [
        "Jira ticket in « AI Ready to Work » with Repository: [URL]",
        "Agent polls Jira and picks up the ticket",
        "Validates: description and repo URL present",
        "If missing → comment + transition to « Blocked »",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Happy path — Repo & branch", [
        "Clone repo (or pull if already cloned)",
        "Create branch patchwork/AVENGERS-5_fix (or checkout existing + merge default)",
        "Scope guard: allowed/blocked paths, max files/lines",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Happy path — Fix & ship", [
        "LLM analyzes ticket + code, returns patched files → applied to repo",
        "Commit, push, create PR with label patchwork-ai",
        "Optional: wait for CI (can be disabled in config)",
        "Jira comment with PR link; transition to « Ready for Review »",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Negative paths — Validation & repo", [
        "No description or no repo URL → Comment + « Blocked »",
        "Clone fails (repo not found) → Comment + « Blocked »",
        "Push denied (403) → Comment + « Blocked »",
        "Branch already exists → Checkout, merge default, then apply fix",
        "PR already exists for branch → Use existing PR URL",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Negative paths — Commit, PR, Jira", [
        "Nothing to commit (fix already there) → Skip commit, still push/open PR",
        "PR creation 403 → Fix token (repo + Pull requests scope)",
        "Jira set_field 400 (no custom field) → Log warning; PR link in comment",
        "LLM returns no fix / scope violation → Comment + « Blocked »",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Optional: CI and revisions", [
        "CI off (ci.wait_for_checks: false) → Skip wait and CI fix loop",
        "CI on: wait for checks; on failure → LLM retry up to max_retries",
        "/ai-fix on PR → Poller finds PR, LLM revises; after max rounds → escalate",
    ], slide_num=n + 1)
    n += 1

    # Architecture
    add_section_slide(prs, "Architecture", n + 1)
    n += 1

    add_content_slide(prs, "Components", [
        "AgentOrchestrator — polls Jira, pipeline, CI loop, PR approval",
        "JiraClient — search, comments, transitions, optional PR URL field",
        "GitHubClient — clone/push, branch, commit, PR, CI wait",
        "ClaudeFixer — context + LLM, parse patches, apply to repo",
        "PRReviewPoller — PRs from « Ready for Review », /ai-fix comments",
    ], slide_num=n + 1)
    n += 1

    add_content_slide(prs, "Config at a glance", [
        "jira: base_url, project_key, email, api_token",
        "github: token, workspace_dir",
        "llm: provider, api_key, model",
        "ci: wait_for_checks, timeout_seconds, max_retries",
        "trust: dry_run, audit, scope (paths, max_files, max_lines)",
    ], slide_num=n + 1)
    n += 1

    # Summary
    add_section_slide(prs, "Summary", n + 1)
    n += 1

    add_content_slide(prs, "Key takeaways", [
        "Patchwork turns Jira tickets (AI Ready to Work) into GitHub PRs via an LLM.",
        "Repo URL comes from ticket description; branch name: patchwork/{KEY}_fix.",
        "Happy path: validate → clone → branch → LLM fix → commit → push → PR → Jira.",
        "Negative paths are handled: Blocked + comment, or recover (existing branch/PR).",
        "Optional: CI wait, /ai-fix revisions; config: jira, github, llm, ci, trust.",
    ], slide_num=n + 1)
    n += 1

    # Thank you
    add_title_slide(prs, "Thank you", "Patchwork — from ticket to PR.")
    n += 1

    prs.save(OUTPUT_FILE)
    print(f"Saved: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
