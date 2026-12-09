"""Prospect Copilot: Streamlit UI.

Tabs: ICP Setup | Run | Review | Export | AI Visibility
Nothing is ever sent automatically: drafts need human approval and export is a CSV download.
"""
from __future__ import annotations

import json
import logging

import pandas as pd
import streamlit as st
from pydantic import ValidationError

from prospect_copilot import settings
from prospect_copilot import ui_theme as ui
from prospect_copilot.aeo import run_aeo_check
from prospect_copilot.config import (
    ICPConfig,
    RubricItem,
    Segment,
    available_configs,
    dump_config,
    parse_config,
    save_config,
)
from prospect_copilot.discover import BLOCKED_MESSAGE, candidates_from_csv
from prospect_copilot.ledger import STATUSES, Ledger
from prospect_copilot.llm import LLMClient, LLMError
from prospect_copilot.logging_setup import CallbackHandler, setup_logging
from prospect_copilot.paths import DEFAULT_CONFIG
from prospect_copilot.pipeline import Pipeline

st.set_page_config(page_title="Prospect Copilot", page_icon="📍", layout="wide")
setup_logging()
st.markdown(ui.CSS, unsafe_allow_html=True)


@st.cache_resource
def get_ledger() -> Ledger:
    return Ledger()


ledger = get_ledger()

# ------------------------------------------------------------------ state
if "cfg_text" not in st.session_state:
    st.session_state.cfg_text = DEFAULT_CONFIG.read_text(encoding="utf-8")


def current_cfg() -> ICPConfig | None:
    try:
        return parse_config(st.session_state.cfg_text)
    except Exception as e:
        st.error(f"Config is invalid: {e}")
        return None


cfg = current_cfg()

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.title("Prospect Copilot")
    key_ok = bool(settings.api_key())
    if not key_ok:
        st.error("No API key found. Add OPENROUTER_API_KEY to .env, or to your host's environment variables.")
    if cfg:
        st.markdown("**Targeting**")
        st.caption(
            f"{len(cfg.segments)} segments, {len(cfg.countries)} countries. "
            f"Accounts scoring {cfg.min_score_for_outreach} or more get a draft email."
        )
    with st.expander("Clear all accounts"):
        st.caption("Deletes every account and draft from the ledger. Caches are kept, so a rerun stays free.")
        confirm = st.checkbox("Yes, delete all accounts")
        if st.button("Delete all accounts", disabled=not confirm):
            ledger.delete_all()
            st.rerun()

# ------------------------------------------------------------------ masthead + profile
m = ledger.metrics()
if cfg:
    st.markdown(ui.masthead(cfg.seller.name, len(cfg.segments), cfg.countries), unsafe_allow_html=True)
    if cfg.seller.is_sample:
        st.markdown(ui.sample_note(cfg.seller.name), unsafe_allow_html=True)
st.markdown(ui.profile(m), unsafe_allow_html=True)

tab_setup, tab_run, tab_review, tab_export, tab_aeo = st.tabs(
    ["Setup", "Run", "Review", "Export", "AI visibility"]
)

# ------------------------------------------------------------------ ICP Setup
with tab_setup:
    st.subheader("Who you sell to")
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    configs = available_configs()
    choice = c1.selectbox("Start from a saved profile", list(configs))
    if c2.button("Load profile", width="stretch"):
        st.session_state.cfg_text = configs[choice].read_text(encoding="utf-8")
        for k in [k for k in st.session_state if k.startswith("form_")]:
            del st.session_state[k]
        st.rerun()

    if cfg:
        with st.form("cfg_form"):
            st.markdown("#### What you sell")
            s_name = st.text_input("Name", cfg.seller.name)
            s_desc = st.text_area("What you sell (one paragraph)", cfg.seller.description, height=110)
            s_vp = st.text_area("Value proposition", cfg.seller.value_proposition, height=70)
            a, b = st.columns(2)
            s_site = a.text_input("Your website (used by the AI visibility check)", cfg.seller.website)
            s_comp = b.text_input("Competitors (comma-separated)", ", ".join(cfg.seller.competitors))

            st.markdown("#### Where to look")
            seg_df = st.data_editor(
                pd.DataFrame([{"segment": s.name, "search keywords (comma-separated)": ", ".join(s.keywords)} for s in cfg.segments]),
                num_rows="dynamic", width="stretch", key="form_segments",
            )
            a, b, c = st.columns(3)
            countries = a.text_input("Countries / regions (comma-separated)", ", ".join(cfg.countries))
            min_score = b.slider("Min score for outreach", 0, 100, cfg.min_score_for_outreach)
            per_seg = c.number_input("Target accounts per segment", 1, 200, cfg.targets_per_segment)
            strict_geo = st.checkbox(
                "Only companies headquartered in these countries",
                value=cfg.strict_geography,
                help="Companies based elsewhere are dropped right after search, before their website is "
                     "read, and never get a draft. Turn off to let them through and only lose geography points.",
            )

            st.markdown("#### How accounts are scored")
            rub_df = st.data_editor(
                pd.DataFrame([r.model_dump() for r in cfg.scoring_rubric]),
                num_rows="dynamic", width="stretch", key="form_rubric",
                column_config={"weight": st.column_config.NumberColumn(min_value=0, max_value=100, step=1)},
            )
            submitted = st.form_submit_button("Update profile", type="primary")
        if submitted:
            try:
                new = cfg.model_copy(deep=True)
                new.seller.name, new.seller.description, new.seller.value_proposition = s_name, s_desc, s_vp
                new.seller.website = s_site
                new.seller.competitors = [x.strip() for x in s_comp.split(",") if x.strip()]
                new.segments = [
                    Segment(name=str(r["segment"]).strip(),
                            keywords=[k.strip() for k in str(r.iloc[1] or "").split(",") if k.strip()])
                    for _, r in seg_df.iterrows() if str(r["segment"] or "").strip() and str(r["segment"]) != "None"
                ]
                new.countries = [x.strip() for x in countries.split(",") if x.strip()]
                new.scoring_rubric = [
                    RubricItem(criterion=str(r["criterion"]), weight=int(r["weight"] or 0), description=str(r["description"] or ""))
                    for _, r in rub_df.iterrows() if str(r["criterion"] or "").strip() and str(r["criterion"]) != "None"
                ]
                new.min_score_for_outreach, new.targets_per_segment = int(min_score), int(per_seg)
                new.strict_geography = bool(strict_geo)
                validated = ICPConfig.model_validate(new.model_dump())
                st.session_state.cfg_text = dump_config(validated)
                st.session_state.flash = "Profile updated for this session. Save it to keep it next time."
                st.rerun()
            except (ValidationError, ValueError) as e:
                st.error(f"Invalid config: {e}")

        if cfg.rubric_total != 100:
            st.info(f"Rubric weights sum to {cfg.rubric_total}; scores are scaled to 0-100.")

    with st.expander("Edit the YAML directly (search templates, blocked sites, result filtering)"):
        text = st.text_area("icp_config.yaml", st.session_state.cfg_text, height=420, label_visibility="collapsed")
        if st.button("Update from YAML"):
            try:
                st.session_state.cfg_text = dump_config(parse_config(text))
                st.session_state.flash = "Profile updated from YAML."
                st.rerun()
            except Exception as e:
                st.error(f"Invalid YAML/config: {e}")

    a, b = st.columns(2)
    if a.button("Save as my default profile", disabled=cfg is None):
        save_config(cfg, DEFAULT_CONFIG)
        st.success(f"Saved. This profile now loads by default ({DEFAULT_CONFIG.name}).")
    b.download_button("Download profile (YAML)", st.session_state.cfg_text, file_name="icp_config.yaml", mime="text/yaml")

# ------------------------------------------------------------------ Run
with tab_run:
    st.subheader("Find new accounts")
    if not cfg:
        st.stop()
    a, b, c = st.columns([2, 2, 1])
    segs = a.multiselect("Segments", [s.name for s in cfg.segments], default=[s.name for s in cfg.segments])
    ctrs = b.multiselect("Countries", cfg.countries, default=cfg.countries)
    limit = c.number_input("Accounts / segment", 1, 200, min(3, cfg.targets_per_segment))
    up = st.file_uploader("Optional: CSV of accounts (e.g. Apollo export with Company + Website columns)", type="csv")
    csv_only = st.checkbox("Only process the CSV (skip web discovery)", disabled=up is None)
    est = len(segs) * limit
    st.caption(
        f"~{est} accounts → up to {len(segs) + est * 2} LLM calls (cached calls are free). "
        "Free OpenRouter models allow ~20 requests/min and a daily cap."
    )
    run_col, resume_col = st.columns([1, 1])
    go = run_col.button("Find and score accounts", type="primary", disabled=not key_ok or not (segs or up))
    resume = resume_col.button("Finish scoring earlier accounts", disabled=not key_ok)

    if go or resume:
        bar = st.progress(0.0, text="Starting…")
        log_box = st.empty()
        lines: list[str] = []

        def on_log(line: str) -> None:
            lines.append(line)
            log_box.code("\n".join(lines[-30:]), language="log")

        handler = CallbackHandler(on_log)
        handler.setLevel(logging.INFO)
        logging.getLogger("prospect_copilot").addHandler(handler)
        try:
            with st.status("Running…", expanded=True) as status:
                pipe = Pipeline(cfg, ledger=ledger, progress=lambda f, msg: bar.progress(f, text=msg[:120]))
                if resume:
                    stats = pipe.resume()
                else:
                    csv_cands = candidates_from_csv(up.getvalue()) if up else None
                    stats = pipe.run(segments=segs, countries=ctrs, limit_per_segment=int(limit),
                                     csv_candidates=csv_cands, skip_discovery=csv_only)
                status.update(label="Finished: " + stats.summary(), state="complete")
            if stats.search_blocked:
                st.error(stats.search_message or BLOCKED_MESSAGE)
            if stats.quota_exhausted:
                st.warning("Today's free model requests are used up. The websites already read are saved; "
                           "press 'Finish scoring earlier accounts' tomorrow to score them.")
            if stats.accounts:
                st.dataframe(pd.DataFrame(stats.accounts), width="stretch", hide_index=True)
            st.button("Refresh counts")
        except Exception as e:
            st.error(f"Run failed: {e}")
        finally:
            logging.getLogger("prospect_copilot").removeHandler(handler)

# ------------------------------------------------------------------ Review
with tab_review:
    st.subheader("Review drafts before anything goes out")
    show = st.multiselect("Status", STATUSES, default=["drafted", "scored", "approved", "rejected"])
    rows = ledger.list_accounts(show)
    if not rows:
        st.info("No accounts here yet. Use the Run tab to find some.")
    else:
        table = pd.DataFrame(rows)[["icp_score", "name", "domain", "segment", "country", "status", "score_reason", "error"]]
        st.dataframe(
            table.rename(columns={"icp_score": "score"}), width="stretch", hide_index=True,
            column_config={"score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d")},
        )
        st.markdown("---")
        for r in rows:
            score = r["icp_score"] if r["icp_score"] is not None else "–"
            with st.expander(f"**{score}**  {r['name']}  ({r['domain']}), {r['status']}"):
                st.markdown(ui.chip(r["status"]), unsafe_allow_html=True)
                enr = json.loads(r["enrichment_json"]) if r["enrichment_json"] else {}
                left, right = st.columns([1, 1])
                with left:
                    st.markdown(f"**Why this score:** {r['score_reason'] or '–'}")
                    if enr:
                        st.markdown(
                            f"**Segment:** {enr.get('segment')} · **Country:** {enr.get('country')} · "
                            f"**Locations:** {enr.get('est_locations') or '?'} · **Multi-site:** {enr.get('multi_site')}"
                        )
                        for label, k in (("Pain points", "pain_points"), ("Tech signals", "tech_maturity_signals"),
                                         ("Recent initiatives", "recent_initiatives")):
                            if enr.get(k):
                                st.markdown(f"**{label}:** " + "; ".join(enr[k]))
                        if enr.get("score_breakdown"):
                            st.caption("Breakdown: " + ", ".join(f"{k} {v}" for k, v in enr["score_breakdown"].items()))
                    if r["pages_json"]:
                        st.caption("Pages read: " + ", ".join(p["url"] for p in json.loads(r["pages_json"])))
                    if r["error"]:
                        st.warning(r["error"])
                with right:
                    fl = st.text_area("First line", r["first_line"] or "", key=f"fl_{r['domain']}", height=90)
                    body = st.text_area("Email (3 sentences)", r["email_body"] or "", key=f"eb_{r['domain']}", height=150)
                    if r["fact_source_url"]:
                        st.caption(f"Based on: “{r['cited_fact']}” ([see the page]({r['fact_source_url']}))")
                    b1, b2, b3 = st.columns(3)
                    if b1.button("Save edits", key=f"save_{r['domain']}"):
                        ledger.update(r["domain"], first_line=fl, email_body=body)
                        st.toast("Saved")
                    if b2.button("Approve", key=f"ok_{r['domain']}", type="primary", disabled=not (fl and body)):
                        ledger.update(r["domain"], first_line=fl, email_body=body)
                        ledger.set_status(r["domain"], "approved")
                        st.rerun()
                    if b3.button("Reject", key=f"no_{r['domain']}"):
                        ledger.set_status(r["domain"], "rejected")
                        st.rerun()

# ------------------------------------------------------------------ Export
with tab_export:
    st.subheader("Take approved leads to your CRM")
    include_sent = st.checkbox("Include leads already marked as sent")
    approved = ledger.list_accounts(["approved", "sent"] if include_sent else ["approved"])
    if not approved:
        st.info("Nothing approved yet. Approve drafts in the Review tab and they will show up here.")
    else:
        out = []
        for r in approved:
            enr = json.loads(r["enrichment_json"]) if r["enrichment_json"] else {}
            out.append({
                "Company Name": r["name"],
                "Website": f"https://{r['domain']}",
                "Company Domain": r["domain"],
                "Industry": enr.get("segment") or r["segment"],
                "Country": enr.get("country") or r["country"],
                "ICP Score": r["icp_score"],
                "Score Reason": r["score_reason"],
                "Est. Locations": enr.get("est_locations"),
                "Multi-site": enr.get("multi_site"),
                "Pain Points": "; ".join(enr.get("pain_points", [])),
                "Personalized First Line": r["first_line"],
                "Email Body": r["email_body"],
                "Cited Fact": r["cited_fact"],
                "Fact Source URL": r["fact_source_url"],
                "Status": r["status"],
                "Approved At": r["status_changed_at"],
            })
        df = pd.DataFrame(out)
        st.dataframe(df, width="stretch", hide_index=True)
        st.download_button("Download approved leads (CSV)", df.to_csv(index=False).encode("utf-8"),
                           file_name="prospect_copilot_approved_leads.csv", mime="text/csv", type="primary")
        st.caption("After you send emails from your own tool, you can record it here:")
        if st.button("Mark exported approved leads as sent"):
            for r in approved:
                if r["status"] == "approved":
                    ledger.set_status(r["domain"], "sent", "marked sent manually after export")
            st.rerun()

# ------------------------------------------------------------------ AI Visibility
with tab_aeo:
    st.subheader("Do AI assistants recommend you?")
    st.caption(
        "Generates 5 buyer questions from your config, asks the LLM each one, and checks whether "
        f"**{cfg.seller.name}** or your competitors are mentioned. Uses 6 LLM calls (cached)."
    )
    if not cfg.seller.competitors:
        st.info("Add competitors in Setup to see how often they come up too.")
    if st.button("Ask the 5 buyer questions", type="primary", disabled=not key_ok):
        with st.spinner("Asking the model…"):
            try:
                st.session_state.aeo = run_aeo_check(LLMClient(), cfg)
            except LLMError as e:
                st.error(f"LLM error: {e}")
    res = st.session_state.get("aeo")
    if res:
        hits = sum(r["seller_mentioned"] for r in res)
        comp_counts: dict[str, int] = {}
        for r in res:
            for c_ in r["competitors_mentioned"]:
                comp_counts[c_] = comp_counts.get(c_, 0) + 1
        a, b = st.columns(2)
        a.metric(f"{cfg.seller.name} mentioned", f"{hits}/{len(res)} prompts")
        b.metric("Competitor mentions", sum(comp_counts.values()),
                 help=", ".join(f"{k}: {v}" for k, v in comp_counts.items()) or "none")
        st.dataframe(
            pd.DataFrame([{"Buyer prompt": r["prompt"], "Seller mentioned": "✅" if r["seller_mentioned"] else "—",
                           "Competitors mentioned": ", ".join(r["competitors_mentioned"]) or "—"} for r in res]),
            width="stretch", hide_index=True,
        )
        for r in res:
            with st.expander(r["prompt"]):
                st.markdown(r["answer"])
