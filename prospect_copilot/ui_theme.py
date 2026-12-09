"""Custom CSS and small HTML pieces for the Streamlit app ("survey map" look).

Colours and fonts live in .streamlit/config.toml; this file adds what the theme can't:
the contour-line background, the funnel "elevation profile" and the sample-seller notice.
"""
from __future__ import annotations

from html import escape

CSS = """
<style>
:root {
  --paper: #E8EDEE;
  --ink: #1C2B33;
  --contour: #9DB2BB;
  --ochre: #E3A21A;
  --verdigris: #2E6B5E;
  --brick: #B04A3A;
  --display: "Big Shoulders Display", "Arial Narrow", sans-serif;
}

/* Contour lines: two offset sets of rings, very faint, fixed behind the content */
[data-testid="stAppViewContainer"] {
  background-color: var(--paper);
  background-image:
    repeating-radial-gradient(ellipse 120% 90% at 88% 6%, transparent 0 34px, rgba(157,178,187,.16) 34px 35px),
    repeating-radial-gradient(ellipse 90% 120% at 4% 96%, transparent 0 44px, rgba(157,178,187,.12) 44px 45px);
  background-attachment: fixed;
}
[data-testid="stHeader"] { background: transparent; }
.block-container { padding-top: 2.2rem; max-width: 1180px; }

/* Masthead */
.pc-mast h1 {
  font-family: var(--display); font-weight: 800; font-size: clamp(2.6rem, 6vw, 4.4rem);
  line-height: .9; letter-spacing: -.01em; margin: 0; color: var(--ink); padding: 0;
}
.pc-mast p { margin: .5rem 0 0; max-width: 62ch; color: #3E525C; font-size: 1.02rem; }
.pc-mast b { color: var(--ink); }

/* Funnel as an elevation profile: each stage is a bar whose height is its share of "discovered" */
.pc-profile {
  display: grid; grid-template-columns: repeat(4, 1fr) 1.1fr; gap: 10px;
  align-items: end; margin: 1.6rem 0 .4rem; min-height: 150px;
}
.pc-stage { display: flex; flex-direction: column; justify-content: flex-end; height: 170px; }
.pc-bar {
  background: var(--ink); border-top: 4px solid var(--ochre);
  flex: 0 0 var(--h); min-height: 10px; transform-origin: bottom;
  animation: pc-rise .7s cubic-bezier(.2,.8,.2,1) both; animation-delay: var(--d);
}
.pc-stage.is-final .pc-bar { background: var(--verdigris); }
.pc-num { font-family: var(--display); font-weight: 800; font-size: 2.6rem; line-height: 1; color: var(--ink); margin-bottom: 4px; }
.pc-lbl { font-size: .86rem; color: #4A5F69; margin-top: 6px; }
.pc-score {
  height: 170px; display: flex; flex-direction: column; justify-content: flex-end;
  border-left: 2px dashed var(--contour); padding-left: 16px;
}
.pc-score .pc-num { font-size: 3.4rem; }
@keyframes pc-rise { from { transform: scaleY(0); } to { transform: scaleY(1); } }
@media (prefers-reduced-motion: reduce) { .pc-bar { animation: none; } }
@media (max-width: 640px) {
  .pc-profile { grid-template-columns: repeat(2, 1fr); }
  .pc-score { border-left: 0; padding-left: 0; }
}

/* Sample-seller notice: survey-marker stripe on the left edge */
.pc-note {
  border-left: 8px solid var(--ochre);
  background: repeating-linear-gradient(135deg, rgba(227,162,26,.10) 0 10px, rgba(227,162,26,.03) 10px 20px), #F4F0E2;
  padding: .75rem 1rem; margin: .4rem 0 1rem; color: var(--ink); font-size: .95rem;
}

/* Tabs: display face, ochre ground line under the active tab */
[data-testid="stTabs"] { margin-top: 1.4rem; }
[data-testid="stTab"] { padding-bottom: 6px; }
[data-testid="stTab"] p { font-family: var(--display); font-weight: 700; font-size: 1.35rem; letter-spacing: .01em; color: #4A5F69; }
[data-testid="stTab"][aria-selected="true"] p { color: var(--ink); }
[data-testid="stTab"][aria-selected="true"] { box-shadow: inset 0 -4px 0 var(--ochre); }

/* Status chips inside the review list */
.pc-chip { display: inline-block; padding: 1px 9px; border-radius: 3px; font-size: .8rem; font-weight: 700; color: #fff; background: #5B717B; }
.pc-chip.approved { background: var(--verdigris); }
.pc-chip.rejected { background: var(--brick); }
.pc-chip.drafted { background: var(--ink); }
.pc-chip.sent { background: #1F4A5A; }

/* Sidebar */
[data-testid="stSidebar"] h1 { font-family: var(--display); font-size: 2rem; line-height: 1; }
:focus-visible { outline: 3px solid var(--ochre) !important; outline-offset: 2px; }
</style>
"""


def masthead(seller: str, n_segments: int, countries: list[str]) -> str:
    where = ", ".join(countries[:-1]) + (" and " + countries[-1] if len(countries) > 1 else countries[0] if countries else "")
    return (
        '<div class="pc-mast"><h1>Prospect Copilot</h1>'
        f"<p>Finding and qualifying accounts for <b>{escape(seller)}</b> in {n_segments} "
        f"segment{'s' if n_segments != 1 else ''} across {escape(where)}. "
        "Every draft waits for your approval; nothing is sent from here.</p></div>"
    )


def profile(m: dict) -> str:
    stages = [
        ("Discovered", m["discovered"]),
        ("Scraped", m["scraped"]),
        ("Scored", m["scored"]),
        ("Approved", m["approved"]),
    ]
    top = max(1, m["discovered"])
    cells = []
    for i, (label, n) in enumerate(stages):
        h = 12 + 88 * n / top
        final = " is-final" if label == "Approved" else ""
        cells.append(
            f'<div class="pc-stage{final}"><div class="pc-num">{n}</div>'
            f'<div class="pc-bar" style="--h:{h:.0f}px;--d:{i * 110}ms"></div>'
            f'<div class="pc-lbl">{label}</div></div>'
        )
    avg = m["avg_score"] or 0
    cells.append(
        f'<div class="pc-score"><div class="pc-num">{avg:.0f}</div>'
        f'<div class="pc-lbl">Average ICP score of {m["scored"]} scored, {m["drafted"]} with drafts</div></div>'
    )
    return f'<div class="pc-profile" role="img" aria-label="Pipeline progress">{"".join(cells)}</div>'


def sample_note(seller: str) -> str:
    return (
        f'<div class="pc-note"><b>{escape(seller)}</b> is a sample seller that ships with the app so you can '
        "try it out. Drafts will pitch this made-up company until you describe your own offer in "
        "<b>Setup</b>.</div>"
    )


def chip(status: str) -> str:
    return f'<span class="pc-chip {escape(status)}">{escape(status)}</span>'
