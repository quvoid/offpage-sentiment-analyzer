# streamlit_app.py

from typing import List, Dict
import streamlit as st
import pandas as pd
import io
from datetime import datetime
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

from data_connectors import (
    fetch_reddit_mentions_for_brand,
    fetch_quora_mentions_for_brand,
    find_sentiment_fn,
)
from analytics_visuals import render_share_of_voice, render_sentiment_cards

st.set_page_config(page_title="Offpage Sentiment Analyzer", layout="wide")
st.title("Offpage Sentiment Analyzer")

# Sidebar diagnostics and controls
if "logs" not in st.session_state:
    st.session_state["logs"] = []

def log(msg: str):
    st.session_state["logs"].append(msg)
    st.session_state["logs"] = st.session_state["logs"][-300:]

with st.sidebar:
    st.header("Diagnostics")
    if st.button("Clear logs"):
        st.session_state["logs"] = []
    for line in st.session_state["logs"][-200:]:
        st.text(line)
    st.markdown("---")
    st.markdown("Notes:")
    st.markdown("- Make sure reddit_client.py (and optional quora_client.py / sentiment.py) are next to this file.")
    st.markdown("- If you want better sentiment, add a sentiment.py with a `predict(text|list)` function.")

# Form input
# ── Fetch mode toggle (OUTSIDE form so clicking re-renders immediately) ──
st.markdown("**Fetch Mode** — choose one:")
fetch_mode = st.radio(
    "fetch_mode_radio",
    options=["Max Mentions", "Duration"],
    horizontal=True,
    label_visibility="collapsed",
)

# ── Main form ────────────────────────────────────────────────────────────
with st.form("analyze"):
    brand = st.text_input("Your Brand (required)", placeholder="e.g., Pond's")
    competitors = st.text_input("Competitors (comma-separated, optional)", placeholder="Nivea, Garnier")

    if fetch_mode == "Max Mentions":
        limit = st.number_input(
            "Max mentions per brand/platform",
            value=200, min_value=10, max_value=1000,
            help="Maximum number of Reddit mentions to fetch per brand.",
        )
        duration_months = None
    else:
        duration_months = st.selectbox(
            "Duration (look back)",
            options=[1, 2, 3, 4, 6, 12],
            index=2,  # default: 3 months
            format_func=lambda m: f"{m} month{'s' if m > 1 else ''}",
            help="Fetch all mentions from the last N months.",
        )
        limit = None

    submitted = st.form_submit_button("Analyze")

if not submitted:
    st.info("Enter brand + (optional) competitors and press Analyze.")
else:
    if not brand.strip():
        st.warning("Please enter a brand.")
    else:
        brands = [brand.strip()] + [c.strip() for c in competitors.split(",") if c.strip()]

        # Resolve effective fetch parameters based on mode
        if fetch_mode == "Duration":
            effective_days  = duration_months * 30
            effective_limit = 2000  # generous cap when filtering by time
            st.info(f"📅 Duration mode: fetching up to **{duration_months} month(s)** of data (≈{effective_days} days).")
        else:
            effective_days  = 90   # default look-back window for Max Mentions mode
            effective_limit = int(limit)
            st.info(f"🔢 Max Mentions mode: fetching up to **{effective_limit}** mentions per brand/platform.")

        st.write("Analyzing:", ", ".join(brands))
        
        # Check for mock warning
        if st.session_state.get("mock_warning_shown"):
             st.warning("⚠️ **DEMO MODE**: Reddit credentials are missing and public fetch is blocked. Displaying **MOCK DATA** for Reddit. Quora data may still be real if key is valid.")
        # try to find sentiment function (if provided)
        sentiment_fn = find_sentiment_fn()
        if sentiment_fn:
            log(f"Using sentiment function: {getattr(sentiment_fn, '__name__', str(sentiment_fn))}")
        else:
            log("No sentiment module found — using simple lexicon fallback (built-in).")

        # fetch mentions and compute sentiment
        sov_results: List[Dict] = []
        sentiment_results: List[Dict] = []

        # ---- Flat raw-data collector (mirrors Python scraper output) ----
        all_raw_rows: List[Dict] = []

        # Keep sample mentions for debugging
        sample_mentions = {}

        for b in brands:
            st.write(f"Fetching for {b} ...")
            # Ensure brand passed as str
            b_str = str(b).strip()

            # Fetch per-brand (fresh lists)
            reddit_mentions = fetch_reddit_mentions_for_brand(b_str, effective_limit, days=effective_days)
            quora_mentions = fetch_quora_mentions_for_brand(b_str, effective_limit)

            # Defensive: coerce to lists
            if not isinstance(reddit_mentions, list):
                log(f"[WARN] reddit fetch for '{b_str}' returned non-list; coerced to empty.")
                reddit_mentions = []
            if not isinstance(quora_mentions, list):
                log(f"[WARN] quora fetch for '{b_str}' returned non-list; coerced to empty.")
                quora_mentions = []

            log(f"{b_str}: reddit={len(reddit_mentions)}, quora={len(quora_mentions)}")

            # store sample for debugging
            sample_mentions[b_str] = {
                "reddit_sample": reddit_mentions[:3],
                "quora_sample": quora_mentions[:3],
            }

            # ---- Collect raw rows for CSV export ----
            for m in reddit_mentions:
                row_type  = m.get("type", "post")
                item_url  = m.get("url", "")
                post_id_m = m.get("post_id") or (m.get("id", "") if row_type == "post" else "")
                sub_m     = m.get("subreddit", "")

                if row_type == "comment":
                    comment_id_m = m.get("id", "")
                    # Use URL from reddit_client (already constructed there)
                    comment_url  = item_url

                    # Last-resort fallback: construct via /_/ shortcut
                    # Format: https://reddit.com/comments/{post_id}/_/{comment_id}/
                    if not comment_url and post_id_m and comment_id_m:
                        comment_url = f"https://reddit.com/comments/{post_id_m}/_/{comment_id_m}/"

                    post_url = (
                        f"https://reddit.com/r/{sub_m}/comments/{post_id_m}/"
                        if post_id_m else ""
                    )
                else:
                    comment_id_m = ""
                    comment_url  = ""
                    post_url     = item_url   # submission permalink


                all_raw_rows.append({
                    "type":          row_type,
                    "brand":         b_str,
                    "platform":      "reddit",
                    "post_id":       post_id_m,
                    "post_title":    m.get("title", ""),
                    "subreddit":     sub_m,
                    "author":        m.get("author", ""),
                    "content":       m.get("text", ""),
                    "score":         m.get("score", 0),
                    "num_comments":  m.get("comments", ""),
                    "created_utc":   pd.to_datetime(m["created_utc"], unit="s") if m.get("created_utc") else "",
                    # unified url: direct comment link for comments, post link for posts
                    "url":           comment_url if row_type == "comment" else post_url,
                    "post_url":      post_url,
                    "comment_url":   comment_url,
                    "comment_id":    comment_id_m,
                    "parent_id":     m.get("parent_id", ""),
                    "matched_terms": ", ".join(m.get("matched_terms", [])),
                })
            for m in quora_mentions:
                all_raw_rows.append({
                    "type":        "post",
                    "brand":       b_str,
                    "platform":    "quora",
                    "post_id":     m.get("id", ""),
                    "post_title":  m.get("title", ""),
                    "subreddit":   "",
                    "author":      m.get("author", ""),
                    "content":     m.get("text", ""),
                    "score":       m.get("score", 0),
                    "num_comments": m.get("comments", ""),
                    "created_utc": pd.to_datetime(m["created_utc"], unit="s") if m.get("created_utc") else "",
                    "url":         m.get("url", ""),
                    "comment_id":  "",
                    "parent_id":   "",
                    "matched_terms": ", ".join(m.get("matched_terms", [])),
                })

            # build text list for sentiment prediction (prefer sentiment_fn)
            texts: List[str] = []
            text_meta: List[tuple] = []  # (platform, raw_mention)
            for m in reddit_mentions:
                texts.append((m.get("text") or m.get("title") or "").strip())
                text_meta.append(("reddit", m))
            for m in quora_mentions:
                texts.append((m.get("text") or m.get("title") or "").strip())
                text_meta.append(("quora", m))

            # compute labels
            labels: List[str] = []
            if sentiment_fn and texts:
                try:
                    # attempt batch call first
                    res = sentiment_fn(texts) if callable(sentiment_fn) else None
                    if isinstance(res, list) and len(res) == len(texts):
                        labels = [str(x).lower() for x in res]
                    else:
                        # fallback to per-text calls
                        labels = [str(sentiment_fn(t)).lower() for t in texts]
                except Exception as e:
                    log(f"Sentiment function error: {e}")
                    labels = []

            if not labels and texts:
                # lexicon fallback (simple)
                POS = {
                    "good",
                    "great",
                    "love",
                    "excellent",
                    "best",
                    "amazing",
                    "happy",
                    "like",
                    "awesome",
                    "positive",
                    "win",
                    "improve",
                    "liked",
                    "recommend",
                }
                NEG = {
                    "bad",
                    "terrible",
                    "hate",
                    "awful",
                    "worst",
                    "angry",
                    "disappointed",
                    "poor",
                    "negative",
                    "problem",
                    "issue",
                    "complain",
                    "complaint",
                    "risk",
                    "scam",
                }
                for t in texts:
                    lower = (t or "").lower()
                    p = sum(1 for w in POS if w in lower)
                    n = sum(1 for w in NEG if w in lower)
                    if p > n:
                        labels.append("positive")
                    elif n > p:
                        labels.append("negative")
                    else:
                        labels.append("neutral")

            # aggregate counts
            reddit_counts = {"positive": 0, "neutral": 0, "negative": 0}
            quora_counts = {"positive": 0, "neutral": 0, "negative": 0}
            for (plat, _m), lbl in zip(text_meta, labels):
                l = lbl.lower() if isinstance(lbl, str) else "neutral"
                if "pos" in l:
                    lab = "positive"
                elif "neg" in l:
                    lab = "negative"
                else:
                    lab = "neutral"
                if plat == "reddit":
                    reddit_counts[lab] += 1
                else:
                    quora_counts[lab] += 1

            sov_results.append({"brand": b_str, "reddit": len(reddit_mentions), "quora": len(quora_mentions)})
            sentiment_results.append({"brand": b_str, "reddit": reddit_counts, "quora": quora_counts})

        # --- DEBUG: show raw SOV structure to sidebar and validate ---
        st.sidebar.markdown("### SOV raw data (debug)")
        st.sidebar.json(sov_results)

        # Convert to DataFrame and coerce numeric types before plotting
        df_sov = pd.DataFrame(sov_results).fillna(0)
        # Defensive column checks
        if not {"brand", "reddit", "quora"}.issubset(set(df_sov.columns)):
            st.error("SOV data missing expected columns (brand, reddit, quora). See sidebar debug JSON.")
            log("SOV data missing expected columns; aborting render.")
        else:
            # ensure numeric
            df_sov["reddit"] = pd.to_numeric(df_sov["reddit"], errors="coerce").fillna(0).astype(int)
            df_sov["quora"] = pd.to_numeric(df_sov["quora"], errors="coerce").fillna(0).astype(int)

            # Show DataFrame in-app for quick inspection (helps pinpoint identical distributions)
            st.write("SOV DataFrame (debug):")
            st.dataframe(df_sov)

            # Detect identical distributions (every brand has same counts) and warn
            reddit_unique = df_sov["reddit"].nunique()
            quora_unique = df_sov["quora"].nunique()
            if reddit_unique == 1 and quora_unique == 1:
                st.warning(
                    "All brands currently have identical Reddit & Quora counts. "
                    "This usually means the fetch function returned identical results for each brand or the query wasn't applied per-brand.\n"
                    "Check the sidebar 'SOV raw data' and the sample mentions below."
                )
                # show sample mentions per brand to help debug
                st.sidebar.markdown("### Sample mentions (first 3 per brand)")
                for br, samp in sample_mentions.items():
                    st.sidebar.markdown(f"**{br}**")
                    st.sidebar.markdown("Reddit sample:")
                    st.sidebar.json(samp["reddit_sample"])
                    st.sidebar.markdown("Quora sample:")
                    st.sidebar.json(samp["quora_sample"])

            # show visuals using cleaned sov_results
            cleaned_sov = df_sov.to_dict(orient="records")
            render_share_of_voice(cleaned_sov)

            st.markdown("---")
            render_sentiment_cards(sentiment_results)

            # ================================================================
            # 📥 CSV EXPORT SECTION
            # ================================================================
            st.markdown("---")
            st.subheader("📥 Export Data as CSV")

            if all_raw_rows:
                df_all_export = pd.DataFrame(all_raw_rows)

                df_posts_export    = df_all_export[df_all_export["type"] == "post"].copy()
                df_comments_export = df_all_export[df_all_export["type"] == "comment"].copy()

                # Build SOV export
                sov_rows = []
                for entry in sov_results:
                    b_name   = entry.get("brand", "")
                    r_count  = int(entry.get("reddit", 0))
                    q_count  = int(entry.get("quora", 0))
                    total    = r_count + q_count
                    sov_rows.append({
                        "brand":           b_name,
                        "reddit_mentions": r_count,
                        "quora_mentions":  q_count,
                        "total":           total,
                    })
                df_sov_export = pd.DataFrame(sov_rows)
                grand_total   = df_sov_export["total"].sum()
                df_sov_export["SOV_%"] = (
                    (df_sov_export["total"] / grand_total * 100).round(1)
                    if grand_total > 0 else 0
                )
                df_sov_export = df_sov_export.sort_values("SOV_%", ascending=False)

                # ---- helper: df → in-memory CSV bytes ----
                def _to_csv_bytes(df: pd.DataFrame) -> bytes:
                    buf = io.StringIO()
                    df.to_csv(buf, index=False, encoding="utf-8-sig")
                    return buf.getvalue().encode("utf-8-sig")

                ts = datetime.now().strftime("%Y%m%d_%H%M%S")

                col_a, col_b, col_c, col_d = st.columns(4)

                with col_a:
                    st.download_button(
                        label=f"⬇ all_data.csv  ({len(df_all_export)} rows)",
                        data=_to_csv_bytes(df_all_export),
                        file_name=f"all_data_{ts}.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )

                with col_b:
                    st.download_button(
                        label=f"⬇ posts.csv  ({len(df_posts_export)} rows)",
                        data=_to_csv_bytes(df_posts_export),
                        file_name=f"posts_{ts}.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )

                with col_c:
                    st.download_button(
                        label=f"⬇ comments.csv  ({len(df_comments_export)} rows)",
                        data=_to_csv_bytes(df_comments_export),
                        file_name=f"comments_{ts}.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )

                with col_d:
                    st.download_button(
                        label=f"⬇ sov.csv  ({len(df_sov_export)} rows)",
                        data=_to_csv_bytes(df_sov_export),
                        file_name=f"sov_{ts}.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )

                # Preview tables
                with st.expander("📋 Preview: All Data", expanded=False):
                    st.dataframe(df_all_export, use_container_width=True)

                with st.expander("📋 Preview: SOV Summary", expanded=True):
                    st.dataframe(df_sov_export, use_container_width=True)

            else:
                st.info("No raw data collected — run analysis first.")