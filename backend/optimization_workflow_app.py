"""
Optimization Workflow Dashboard — Streamlit Frontend

A standalone UI to trigger, monitor, and inspect optimization workflows
against the Hobbes backend API.

Run:
    cd backend
    streamlit run optimization_workflow_app.py
"""

import time
from datetime import datetime

import httpx
import streamlit as st

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Optimization Workflow",
    page_icon="⚡",
    layout="wide",
)

API_BASE = st.sidebar.text_input("API Base URL", value="http://localhost:8000")
ORG_ID = st.sidebar.text_input(
    "Organization ID",
    value="aaca0efd-d49a-4179-887e-89d2d7853096",
)

POLL_INTERVAL = 5  # seconds — internal default


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def api_get(path: str, timeout: int = 120):
    try:
        r = httpx.get(f"{API_BASE}{path}", timeout=timeout)
        return r.status_code, r.json() if r.status_code != 204 else {}
    except httpx.ConnectError:
        return 0, {"detail": "Cannot connect to server"}
    except Exception as e:
        return 0, {"detail": str(e)}


def api_post(path: str, body: dict, timeout: int = 60):
    try:
        r = httpx.post(f"{API_BASE}{path}", json=body, timeout=timeout)
        return r.status_code, r.json() if r.status_code != 204 else {}
    except httpx.ConnectError:
        return 0, {"detail": "Cannot connect to server"}
    except Exception as e:
        return 0, {"detail": str(e)}


def api_put(path: str, body: dict, timeout: int = 60):
    try:
        r = httpx.put(f"{API_BASE}{path}", json=body, timeout=timeout)
        return r.status_code, r.json() if r.status_code != 204 else {}
    except httpx.ConnectError:
        return 0, {"detail": "Cannot connect to server"}
    except Exception as e:
        return 0, {"detail": str(e)}


def api_delete(path: str, timeout: int = 60):
    try:
        r = httpx.delete(f"{API_BASE}{path}", timeout=timeout)
        return r.status_code, r.json() if r.status_code != 204 else {}
    except httpx.ConnectError:
        return 0, {"detail": "Cannot connect to server"}
    except Exception as e:
        return 0, {"detail": str(e)}


STATUS_COLORS = {
    "pending": "🟡",
    "generating_dataset": "🟡",
    "selecting_datasets": "🔵",
    "fetching_traces": "🔵",
    "running_experiments": "🔵",
    "running": "🔵",
    "polling_scores": "🔵",
    "scoring": "🔵",
    "optimizing": "🟠",
    "ab_testing": "🟠",
    "awaiting_review": "🟣",
    "completed": "🟢",
    "workflow_complete": "🟢",
    "workflow_complete_no_changes": "🟢",
    "workflow_complete_regression": "🟠",
    "workflow_complete_inconclusive": "🟡",
    "failed": "🔴",
}


def status_badge(s: str) -> str:
    icon = STATUS_COLORS.get(s, "⚪")
    return f"{icon} {s}"


def render_ab_test_results(ab_summary: dict):
    """Render A/B test comparison results in a structured layout."""
    result = ab_summary.get("result", "unknown")

    if result == "passed":
        st.success("### 🏆 A/B Test: PASSED — Staging prompt outperforms production")
    elif result == "failed":
        st.error("### ❌ A/B Test: FAILED — Production prompt is better")
    elif result == "inconclusive":
        st.warning("### ⚖️ A/B Test: INCONCLUSIVE — No significant difference")
    else:
        st.info(f"### 🔄 A/B Test: {result}")

    # Version info
    col_prod, col_stag = st.columns(2)
    with col_prod:
        st.metric(
            "Production Version",
            ab_summary.get("production_version", "—"),
        )
        prod_avg = ab_summary.get("production_overall_avg")
        if prod_avg is not None:
            st.metric("Production Overall Avg", f"{prod_avg:.2f}")

    with col_stag:
        st.metric(
            "Staging Version",
            ab_summary.get("staging_version", "—"),
        )
        stag_avg = ab_summary.get("staging_overall_avg")
        if stag_avg is not None:
            st.metric("Staging Overall Avg", f"{stag_avg:.2f}")

    # Per-evaluator comparison table
    per_eval = ab_summary.get("per_evaluator", [])
    if per_eval:
        st.markdown("#### Per-Evaluator Score Comparison")
        rows = []
        for ev in per_eval:
            delta = ev.get("delta", 0)
            delta_pct = ev.get("delta_pct", 0)
            indicator = "🟢" if delta > 0 else ("🔴" if delta < 0 else "⚪")
            rows.append({
                "Evaluator": ev.get("evaluator_name", "—"),
                "Production Avg": f"{ev.get('production_avg', 0):.2f}",
                "Staging Avg": f"{ev.get('staging_avg', 0):.2f}",
                "Delta": f"{indicator} {delta:+.2f}",
                "Change %": f"{delta_pct:+.1f}%",
            })
        st.table(rows)


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------

tab_start, tab_monitor, tab_list, tab_datasets, tab_scoring, tab_evals = st.tabs([
    "🚀 Start Workflow",
    "📊 Monitor Workflow",
    "📋 Workflow History",
    "🗂️ Datasets",
    "🎯 Batch Scoring",
    "🧪 Custom Evaluators",
])

# ======================== START WORKFLOW ============================
with tab_start:
    st.header("Start Optimization Workflow")

    # ── Mode selector ──
    workflow_mode = st.selectbox(
        "Workflow Mode",
        options=["batch_simulation", "live_traces"],
        format_func=lambda m: {
            "batch_simulation": "🧪 Batch Simulation — run experiments on datasets",
            "live_traces": "📈 Live Traces — optimize from production trace data",
        }[m],
    )

    # ── Mode-specific config ──
    selected_datasets: list[str] = []
    generate_dataset_config: dict | None = None

    if workflow_mode == "batch_simulation":
        st.subheader("Datasets")
        ds_code, ds_data = api_get(
            f"/api/evals/optimization-workflows/{ORG_ID}/datasets"
        )

        available_datasets: list[str] = []
        if ds_code == 200 and isinstance(ds_data, list):
            available_datasets = [d["name"] for d in ds_data]
            ds_labels = {d["name"]: f"{d['name']}  ({d['item_count']} items)" for d in ds_data}
        else:
            detail = ds_data.get("detail", ds_data) if isinstance(ds_data, dict) else ds_data
            st.warning(f"Could not load datasets (HTTP {ds_code}): {detail}")
            ds_labels = {}

        selected_datasets = st.multiselect(
            "Datasets to run against",
            options=available_datasets,
            format_func=lambda n: ds_labels.get(n, n),
            default=available_datasets[:1] if available_datasets else [],
        )

        # Inline dataset generation
        with st.expander("➕ Generate New Dataset"):
            gen_ds_name = st.text_input(
                "Dataset name",
                placeholder="e.g. demo-personas-v1",
                key="gen_ds_name",
            )
            gen_num_personas = st.slider("Number of personas", 1, 50, 10, key="gen_num_personas")
            if gen_ds_name:
                generate_dataset_config = {
                    "dataset_name": gen_ds_name,
                    "num_personas": gen_num_personas,
                }
                st.caption(f"Will generate **{gen_num_personas}** personas → dataset '{gen_ds_name}'")

    else:  # live_traces
        st.subheader("Live Trace Settings")
        st.info(
            "Uses CDC watermark from last optimization run as the start date. "
            "Falls back to a 7-day lookback on first run. Traces are automatically deduplicated."
        )

        lt_max_traces = st.slider("Max traces", 50, 5000, 500, key="lt_max_traces")
        lt_qualification = st.checkbox("Qualification filter", value=False, key="lt_qual")
        lt_quality_options = ["golden", "silver", "bronze"]
        lt_quality = st.multiselect(
            "Trace quality filter",
            options=lt_quality_options,
            key="lt_quality",
            help="Leave empty to include all quality levels.",
        )
        lt_extra_tags = st.text_input(
            "Additional Langfuse tags (comma-separated)",
            placeholder="e.g. team:sales, region:us",
            key="lt_tags",
            help="Raw Langfuse tags for server-side trace filtering. Combined with qualification/quality filters.",
        )

        with st.expander("⚙️ Advanced: Override date range"):
            st.caption("Leave blank to use the automatic CDC watermark.")
            lt_since = st.date_input("Override since date", value=None, key="lt_since")
            lt_until = st.date_input("Override until date", value=None, key="lt_until")

    # ── Shared options ──
    st.divider()
    st.subheader("Optimization Options")

    col1, col2 = st.columns(2)

    with col1:
        use_single_shot = st.checkbox("Use single-shot generation", value=False)
        run_custom_evaluators = st.checkbox("Run custom evaluators", value=True)
        enable_ab_test = st.checkbox(
            "Run A/B test after optimization",
            value=True,
            help="Compare new prompt against production before promoting.",
        )

    with col2:
        score_threshold = st.slider("Score threshold", 0.0, 1.0, 0.6, 0.05)
        max_changes = st.slider("Max prompt changes", 1, 20, 5)

    # Custom evaluator criteria filter
    selected_criteria_keys: list[str] = []
    if run_custom_evaluators:
        ac_code, ac_data = api_get(
            f"/api/evals/optimization-workflows/{ORG_ID}/custom-evals/active-criteria"
        )
        available_criteria_keys: list[str] = []
        criteria_labels: dict[str, str] = {}
        if ac_code == 200 and isinstance(ac_data, dict):
            for item in ac_data.get("criteria", []):
                k = item.get("key", "")
                if k:
                    available_criteria_keys.append(k)
                    criteria_labels[k] = f"{item.get('name', k)}  [{k}]"

        if available_criteria_keys:
            selected_criteria_keys = st.multiselect(
                "Limit preflight scoring to criteria (empty = all active criteria)",
                options=available_criteria_keys,
                format_func=lambda k: criteria_labels.get(k, k),
                help="When set, only these custom eval criteria are run during the optimizer preflight pass.",
            )
        else:
            st.caption("ℹ️ No published custom eval criteria found — all criteria will run if a set is published.")

    st.divider()

    if st.button("🚀 Start Workflow", type="primary", use_container_width=True):
        # Validate
        if workflow_mode == "batch_simulation" and not selected_datasets and not generate_dataset_config:
            st.error("Please select at least one dataset or configure dataset generation.")
            st.stop()

        payload: dict = {
            "mode": workflow_mode,
            "use_single_shot": use_single_shot,
            "run_custom_evaluators": run_custom_evaluators,
            "score_threshold": score_threshold,
            "max_changes": max_changes,
            "enable_ab_test": enable_ab_test,
        }
        if selected_criteria_keys:
            payload["select_criteria_keys"] = selected_criteria_keys

        if workflow_mode == "batch_simulation":
            if selected_datasets:
                payload["dataset_names"] = selected_datasets
            if generate_dataset_config:
                payload["generate_dataset"] = generate_dataset_config
        else:  # live_traces
            payload["max_traces"] = lt_max_traces
            payload["qualification_filter"] = lt_qualification
            if lt_quality:
                payload["trace_quality_filter"] = lt_quality
            if lt_extra_tags:
                payload["langfuse_tags"] = [
                    t.strip() for t in lt_extra_tags.split(",") if t.strip()
                ]
            if lt_since:
                payload["override_since_date"] = lt_since.isoformat()
            if lt_until:
                payload["override_until_date"] = lt_until.isoformat()

        with st.spinner("Starting workflow..."):
            code, data = api_post(
                f"/api/evals/optimization-workflows/{ORG_ID}/start",
                payload,
            )

        if code == 200:
            st.success(f"Workflow started!  Batch ID: `{data['batch_id']}`")
            st.session_state["active_batch_id"] = data["batch_id"]
            st.session_state["auto_monitor"] = True
        else:
            st.error(f"Failed to start workflow (HTTP {code})")
            st.json(data)


# ======================== MONITOR WORKFLOW ==========================
with tab_monitor:
    st.header("Monitor Workflow")

    batch_id_input = st.text_input(
        "Batch ID to monitor",
        value=st.session_state.get("active_batch_id", ""),
        placeholder="Enter batch_id from the Start tab",
    )

    col_poll, col_auto = st.columns([1, 1])
    with col_poll:
        poll_once = st.button("🔄 Poll Once")
    with col_auto:
        auto_poll = st.checkbox(
            "Auto-poll until complete",
            value=st.session_state.get("auto_monitor", False),
        )
        # Clear the auto-monitor flag so it doesn't persist across reruns
        if "auto_monitor" in st.session_state:
            del st.session_state["auto_monitor"]

    if batch_id_input and (poll_once or auto_poll):
        status_container = st.empty()
        detail_container = st.container()
        progress_bar = st.progress(0)

        status_order_batch = [
            "pending",
            "generating_dataset",
            "selecting_datasets",
            "running_experiments",
            "running",
            "polling_scores",
            "scoring",
            "optimizing",
            "awaiting_review",
            "ab_testing",
            "workflow_complete",
            "workflow_complete_no_changes",
            "workflow_complete_regression",
            "workflow_complete_inconclusive",
        ]
        status_order_live = [
            "pending",
            "fetching_traces",
            "optimizing",
            "awaiting_review",
            "ab_testing",
            "workflow_complete",
            "workflow_complete_no_changes",
            "workflow_complete_regression",
            "workflow_complete_inconclusive",
        ]

        def poll_and_display():
            code, data = api_get(
                f"/api/evals/optimization-workflows/{ORG_ID}/workflows/{batch_id_input}"
            )
            if code != 200:
                status_container.error(f"Error (HTTP {code}): {data.get('detail', 'Unknown')}")
                return None

            current = data.get("status", "unknown")

            # Pick mode-aware status order
            wf_mode = (data.get("workflow_config") or {}).get("mode", "batch_simulation")
            status_order = status_order_live if wf_mode == "live_traces" else status_order_batch

            # Progress bar
            if current in status_order:
                pct = (status_order.index(current) + 1) / len(status_order)
            elif current in ("completed", "workflow_complete", "workflow_complete_no_changes",
                             "workflow_complete_regression", "workflow_complete_inconclusive"):
                pct = 1.0
            elif current == "failed":
                pct = 1.0
            else:
                pct = 0.0
            progress_bar.progress(pct)

            status_container.markdown(
                f"### Status: {status_badge(current)}"
            )

            with detail_container:
                c1, c2, c3 = st.columns(3)
                c1.metric("Batch ID", data.get("batch_id", "—")[:12] + "…")
                c2.metric("Datasets", len(data.get("dataset_names", [])))

                opt_run = data.get("optimization_run_id")
                c3.metric("Opt Run", (opt_run[:12] + "…") if opt_run else "—")

                if data.get("prompt_name"):
                    st.info(f"**Prompt:** {data['prompt_name']}")

                if data.get("new_prompt_version"):
                    st.success(f"**New version:** {data['new_prompt_version']}")

                if data.get("diff_summary"):
                    st.markdown("**Diff Summary:**")
                    st.code(data["diff_summary"], language="diff")

                # Rich A/B test results
                ab_summary = data.get("ab_test_summary")
                if ab_summary:
                    st.divider()
                    render_ab_test_results(ab_summary)

                # ── Awaiting-review panel ──────────────────────────────────
                if current == "awaiting_review":
                    st.divider()
                    st.warning(
                        "### 🟣 Awaiting Review\n"
                        "The optimizer has proposed prompt changes. "
                        "Review below and click **Apply** to upload and run the A/B test, "
                        "or edit the prompt text before applying."
                    )
                    review = data.get("review_artifacts") or {}

                    if review.get("feedback_summary"):
                        with st.expander("📋 Feedback Summary", expanded=True):
                            st.markdown(review["feedback_summary"])

                    if review.get("diff_summary"):
                        with st.expander("📝 Diff Summary", expanded=True):
                            st.code(review["diff_summary"], language="diff")

                    proposed_prompt = review.get("updated_prompt") or ""
                    edited_prompt = st.text_area(
                        "Proposed prompt (edit if needed before applying)",
                        value=proposed_prompt,
                        height=300,
                        key=f"review_prompt_{batch_id_input}",
                    )

                    apply_ab = st.checkbox(
                        "Run A/B test after applying",
                        value=True,
                        key=f"review_ab_{batch_id_input}",
                    )

                    if st.button(
                        "✅ Apply Prompt & Continue",
                        type="primary",
                        key=f"apply_btn_{batch_id_input}",
                    ):
                        apply_body: dict = {"enable_ab_test": apply_ab}
                        if edited_prompt and edited_prompt != proposed_prompt:
                            apply_body["updated_prompt"] = edited_prompt
                        apply_code, apply_data = api_post(
                            f"/api/evals/optimization-workflows/{ORG_ID}/workflows/{batch_id_input}/apply",
                            apply_body,
                        )
                        if apply_code == 200:
                            st.success("Prompt applied — workflow resuming. Click Poll Once or enable Auto-poll to continue monitoring.")
                            st.session_state["auto_monitor"] = True
                        else:
                            st.error(f"Apply failed (HTTP {apply_code}): {apply_data.get('detail', apply_data)}")

                if data.get("aggregate_metrics"):
                    with st.expander("Aggregate Metrics", expanded=False):
                        st.json(data["aggregate_metrics"])

                if data.get("error"):
                    st.error(f"**Error:** {data['error']}")

                if data.get("workflow_config"):
                    with st.expander("Workflow Config", expanded=False):
                        st.json(data["workflow_config"])

                # Timestamps
                ts_col1, ts_col2 = st.columns(2)
                if data.get("started_at"):
                    ts_col1.caption(f"Started: {data['started_at']}")
                if data.get("completed_at"):
                    ts_col2.caption(f"Completed: {data['completed_at']}")

            return current

        if poll_once and not auto_poll:
            poll_and_display()

        if auto_poll:
            terminal_states = {
                "workflow_complete", "workflow_complete_regression",
                "workflow_complete_no_changes", "workflow_complete_inconclusive",
                "completed", "failed",
                "awaiting_review",  # pause for human review — auto-poll stops here
            }
            placeholder = st.empty()
            while True:
                status = poll_and_display()
                if status is None or status in terminal_states:
                    if status in terminal_states:
                        placeholder.success(f"Workflow reached terminal state: **{status}**")
                    break
                placeholder.caption(
                    f"Polling every {POLL_INTERVAL}s... (current: {status})"
                )
                time.sleep(POLL_INTERVAL)
                # Clear containers for fresh render
                status_container.empty()
                detail_container.empty()


# ======================== WORKFLOW HISTORY ============================
with tab_list:
    st.header("Workflow History")

    limit = st.slider("Max results", 1, 50, 10)

    if st.button("🔄 Refresh", key="refresh_list"):
        pass  # Just triggers re-run

    code, data = api_get(
        f"/api/evals/optimization-workflows/{ORG_ID}/workflows?limit={limit}"
    )

    if code != 200:
        st.error(f"Error (HTTP {code}): {data.get('detail', 'Unknown')}")
    elif not data:
        st.info("No workflows found for this organization.")
    else:
        for wf in data:
            status = wf.get("status", "unknown")
            batch_id = wf.get("batch_id", "—")
            datasets = wf.get("dataset_names", [])
            started = wf.get("started_at", "—")

            with st.expander(
                f"{status_badge(status)}  |  {batch_id[:12]}…  |  "
                f"{len(datasets)} dataset(s)  |  {started}",
                expanded=False,
            ):
                col_a, col_b = st.columns(2)

                with col_a:
                    st.markdown(f"**Batch ID:** `{batch_id}`")
                    st.markdown(f"**Status:** {status_badge(status)}")
                    st.markdown(f"**Datasets:** {', '.join(datasets) if datasets else '—'}")

                    if wf.get("optimization_run_id"):
                        st.markdown(f"**Opt Run:** `{wf['optimization_run_id']}`")
                    if wf.get("prompt_name"):
                        st.markdown(f"**Prompt:** {wf['prompt_name']}")

                    ab = wf.get("ab_test_summary")
                    if ab and ab.get("result"):
                        st.markdown(f"**A/B Result:** {ab['result']}")

                with col_b:
                    if wf.get("aggregate_metrics"):
                        st.json(wf["aggregate_metrics"])
                    if wf.get("error"):
                        st.error(wf["error"])

                if st.button(
                    f"📊 Monitor this workflow",
                    key=f"monitor_{batch_id}",
                ):
                    st.session_state["active_batch_id"] = batch_id
                    st.rerun()


# ======================== DATASET MANAGEMENT ===========================
with tab_datasets:
    st.header("Dataset Management")

    ds_action = st.radio(
        "Action",
        ["List Datasets", "Generate Dataset"],
        horizontal=True,
        key="ds_action",
    )

    if ds_action == "List Datasets":
        st.subheader("Organization Datasets")
        ds_code, ds_data = api_get(
            f"/api/evals/optimization-workflows/{ORG_ID}/datasets"
        )
        if ds_code != 200:
            st.error(f"Error (HTTP {ds_code})")
        elif not ds_data:
            st.info("No datasets found for this organization.")
        else:
            for d in ds_data:
                st.markdown(f"- **{d['name']}** — {d['item_count']} items")

    else:  # Generate Dataset
        st.subheader("Generate Dataset with AI Personas")
        gen_name = st.text_input(
            "Dataset name",
            placeholder="e.g. demo-personas-v1",
            key="ds_gen_name",
        )
        gen_num = st.slider("Number of personas", 1, 50, 10, key="ds_gen_num")

        if st.button("🗂️ Generate Dataset", type="primary"):
            if not gen_name or len(gen_name) < 2:
                st.error("Please enter a dataset name.")
            else:
                with st.spinner("Generating personas with AI..."):
                    code, data = api_post(
                        f"/api/evals/optimization-workflows/{ORG_ID}/datasets/generate",
                        {"dataset_name": gen_name, "num_personas": gen_num},
                        timeout=120,
                    )
                if code == 200:
                    st.success(
                        f"Dataset **{data.get('dataset_name')}** created! "
                        f"{data.get('personas_added', 0)} personas added."
                    )
                else:
                    st.error(f"Failed (HTTP {code})")
                    st.json(data)


# ======================== BATCH SCORING ================================
with tab_scoring:
    st.header("Batch Scoring")

    scoring_action = st.radio(
        "Action",
        ["Trigger Scoring", "View Runs", "View Schedule"],
        horizontal=True,
    )

    if scoring_action == "Trigger Scoring":
        st.subheader("Trigger On-Demand Batch Scoring")

        # Fetch active criteria to allow selection
        ac_code, ac_data = api_get(
            f"/api/evals/optimization-workflows/{ORG_ID}/custom-evals/active-criteria"
        )
        available_keys: list[str] = []
        if ac_code == 200 and isinstance(ac_data, dict):
            for item in ac_data.get("criteria", []):
                available_keys.append(item.get("key", ""))

        selected_keys = st.multiselect(
            "Filter to specific criteria keys (empty = all)",
            options=available_keys,
        )

        max_traces_scoring = st.slider("Max traces", 10, 500, 200, key="scoring_max")

        if st.button("🎯 Trigger Scoring", type="primary"):
            payload: dict = {"max_traces": max_traces_scoring}
            if selected_keys:
                payload["select_criteria_keys"] = selected_keys
            code, data = api_post(
                f"/api/evals/custom-eval-scoring/{ORG_ID}/trigger",
                payload,
            )
            if code == 200:
                st.success(f"Scoring triggered! Run ID: `{data.get('run_id', '—')}`")
            else:
                st.error(f"Failed (HTTP {code})")
                st.json(data)

    elif scoring_action == "View Runs":
        st.subheader("Scoring Run History")
        run_limit = st.slider("Max results", 1, 50, 10, key="scoring_run_limit")
        code, data = api_get(
            f"/api/evals/custom-eval-scoring/{ORG_ID}/runs?limit={run_limit}"
        )
        if code != 200:
            st.error(f"Error (HTTP {code})")
        elif not data.get("runs"):
            st.info("No scoring runs found.")
        else:
            for run in data["runs"]:
                run_status = run.get("status", "unknown")
                run_id = str(run.get("id", "—"))
                icon = STATUS_COLORS.get(run_status, "⚪")
                with st.expander(
                    f"{icon} {run_status}  |  {run_id[:12]}…  |  "
                    f"scored={run.get('traces_scored', 0)}  "
                    f"failed={run.get('traces_failed', 0)}  "
                    f"posted={run.get('scores_posted', 0)}"
                ):
                    col_a, col_b = st.columns(2)
                    with col_a:
                        st.markdown(f"**Run ID:** `{run_id}`")
                        st.markdown(f"**Trigger:** {run.get('trigger_type', '—')}")
                        st.markdown(f"**Fetched:** {run.get('traces_fetched', 0)}")
                        st.markdown(f"**Already Scored:** {run.get('traces_already_scored', 0)}")
                    with col_b:
                        if run.get("error_message"):
                            st.error(run["error_message"])
                        if run.get("started_at"):
                            st.caption(f"Started: {run['started_at']}")
                        if run.get("completed_at"):
                            st.caption(f"Completed: {run['completed_at']}")

    else:  # View Schedule
        st.subheader("Scoring Schedule")
        code, data = api_get(
            f"/api/evals/custom-eval-scoring/{ORG_ID}/schedule"
        )
        if code == 200:
            st.json(data)
        elif code == 404:
            st.info("No schedule configured for this organization.")
        else:
            st.error(f"Error (HTTP {code})")
            st.json(data)


# ======================== CUSTOM EVALUATORS ============================
with tab_evals:
    st.header("Custom Evaluators")

    eval_action = st.radio(
        "Action",
        ["List Sets", "Generate & Create", "Manage Versions"],
        horizontal=True,
        key="eval_action",
    )

    EVAL_API = "/api/evals/custom-evaluator-sets"

    # ---- List Sets -------------------------------------------------
    if eval_action == "List Sets":
        st.subheader("Eval Sets for Organization")
        include_ver = st.checkbox("Include version details", value=True)
        code, data = api_get(
            f"{EVAL_API}?organization_id={ORG_ID}&include_versions={str(include_ver).lower()}"
        )
        if code != 200:
            st.error(f"Error (HTTP {code})")
            st.json(data)
        else:
            sets = data.get("sets", [])
            st.caption(f"Total: {data.get('total', len(sets))}")
            if not sets:
                st.info("No eval sets found. Use **Generate & Create** to create one.")
            for s in sets:
                active_v = s.get("active_version_id") or "none"
                with st.expander(f"📦 {s.get('name', '—')}  (active version: {str(active_v)[:8]}…)"):
                    st.markdown(f"**ID:** `{s['id']}`")
                    st.markdown(f"**Description:** {s.get('description') or '—'}")
                    st.caption(f"Created: {s.get('created_at', '—')}")

                    versions = s.get("versions", [])
                    if versions:
                        st.markdown("**Versions:**")
                        for v in versions:
                            v_status = v.get("status", "draft")
                            v_icon = "🟢" if v_status == "active" else ("📝" if v_status == "draft" else "📦")
                            st.markdown(
                                f"- {v_icon} **v{v.get('version_number', '?')}** "
                                f"({v_status}) — {len(v.get('criteria', []))} criteria"
                            )
                            for c in v.get("criteria", []):
                                st.markdown(f"  - `{c.get('key', '?')}`: {c.get('name', '—')}")

    # ---- Generate & Create -----------------------------------------
    elif eval_action == "Generate & Create":
        st.subheader("Generate Eval Set with AI")

        st.markdown(
            "Describe what you want to evaluate. The AI agent will generate "
            "a structured rubric with scoring criteria."
        )

        gen_name = st.text_input("Set name (optional)", key="gen_name")
        gen_desc = st.text_area(
            "Primary criterion description",
            placeholder="e.g. Evaluate whether the agent greets the customer warmly and professionally",
            key="gen_desc",
        )

        # Additional criteria
        num_extra = st.number_input(
            "Additional criteria (0-9)",
            min_value=0,
            max_value=9,
            value=0,
            key="num_extra_criteria",
        )
        additional_criteria = []
        for i in range(int(num_extra)):
            col_d, col_n = st.columns([3, 1])
            with col_d:
                desc_i = st.text_area(
                    f"Criterion {i + 2} description",
                    key=f"extra_desc_{i}",
                    placeholder="e.g. Evaluate whether objections are handled effectively",
                )
            with col_n:
                hint_i = st.text_input(
                    f"Name hint (optional)",
                    key=f"extra_hint_{i}",
                )
            if desc_i and len(desc_i) >= 10:
                entry: dict = {"description": desc_i}
                if hint_i:
                    entry["name_hint"] = hint_i
                additional_criteria.append(entry)

        col_model, col_temp = st.columns(2)
        with col_model:
            model_name = st.selectbox(
                "Model",
                ["gemini-2.5-flash", "gemini-2.0-flash"],
                key="gen_model",
            )
        with col_temp:
            temperature = st.slider("Temperature", 0.0, 2.0, 0.0, 0.1, key="gen_temp")

        if st.button("🧪 Generate & Create", type="primary"):
            if not gen_desc or len(gen_desc) < 10:
                st.error("Primary description must be at least 10 characters.")
            else:
                payload = {
                    "organization_id": ORG_ID,
                    "description": gen_desc,
                    "model_name": model_name,
                    "temperature": temperature,
                }
                if gen_name:
                    payload["name"] = gen_name
                if additional_criteria:
                    payload["additional_criteria"] = additional_criteria

                with st.spinner("Generating rubric with AI agent..."):
                    code, data = api_post(
                        f"/api/evals/optimization-workflows/{ORG_ID}/custom-evals/generate-and-create",
                        payload,
                        timeout=120,
                    )

                if code in (200, 201):
                    st.success(f"Eval set created!  ID: `{data.get('id', '—')}`")
                    st.markdown(f"**Name:** {data.get('name', '—')}")

                    versions = data.get("versions", [])
                    if versions:
                        criteria = versions[0].get("criteria", [])
                        st.markdown(f"**Generated {len(criteria)} criterion/criteria:**")
                        for c in criteria:
                            with st.expander(f"📋 {c.get('name', '—')} (`{c.get('key', '?')}`)"):
                                st.text(c.get("rubric", ""))
                else:
                    st.error(f"Failed (HTTP {code})")
                    st.json(data)

    # ---- Manage Versions -------------------------------------------
    else:
        st.subheader("Manage Eval Set Versions")
        st.caption(
            "To add a criterion to an existing set: select the set, expand the active version, "
            "and use **Add Criterion** at the bottom to generate a new one via AI. "
            "This creates a new draft version that copies all existing criteria plus the new one. "
            "Publish the new draft to make it active."
        )

        # Let user pick a set
        code, data = api_get(
            f"{EVAL_API}?organization_id={ORG_ID}&include_versions=true"
        )
        if code != 200:
            st.error(f"Error loading sets (HTTP {code})")
            st.json(data)
            st.stop()

        sets = data.get("sets", [])
        if not sets:
            st.info("No eval sets found. Create one first.")
            st.stop()

        set_options = {s["id"]: s["name"] for s in sets}
        selected_set_id = st.selectbox(
            "Select eval set",
            options=list(set_options.keys()),
            format_func=lambda sid: set_options[sid],
        )
        selected_set = next((s for s in sets if s["id"] == selected_set_id), None)

        if selected_set:
            st.markdown(f"**Active version:** `{selected_set.get('active_version_id') or 'none'}`")

            versions = selected_set.get("versions", [])
            for v in versions:
                v_id = str(v["id"])
                v_num = v.get("version_number", "?")
                v_status = v.get("status", "draft")
                v_icon = "🟢" if v_status == "active" else ("📝" if v_status == "draft" else "📦")

                with st.expander(f"{v_icon} Version {v_num} ({v_status}) — {v_id[:12]}…"):
                    st.markdown(f"**Status:** {v_status}")
                    st.markdown(f"**Model:** {v.get('model_name', '—')}")
                    st.markdown(f"**Notes:** {v.get('notes') or '—'}")

                    criteria = v.get("criteria", [])
                    st.markdown(f"**Criteria ({len(criteria)}):**")
                    for c in criteria:
                        st.markdown(f"- `{c.get('key', '?')}`: {c.get('name', '—')}")
                        if st.checkbox(
                            f"Show rubric for {c.get('key', '?')}",
                            key=f"rubric_{v_id}_{c.get('key')}",
                        ):
                            st.text(c.get("rubric", ""))

                    # Actions
                    action_cols = st.columns(3)
                    with action_cols[0]:
                        if v_status == "draft" and st.button(
                            "✅ Publish",
                            key=f"pub_{v_id}",
                        ):
                            pub_code, pub_data = api_post(
                                f"/api/evals/optimization-workflows/{ORG_ID}/custom-evals/sets/{selected_set_id}/versions/{v_id}/publish",
                                {},
                            )
                            if pub_code in (200, 201):
                                st.success("Published!")
                                st.rerun()
                            else:
                                st.error(f"Failed (HTTP {pub_code})")
                                st.json(pub_data)

                    with action_cols[2]:
                        if v_status == "draft" and st.button(
                            "🗑️ Delete",
                            key=f"del_{v_id}",
                        ):
                            del_code, del_data = api_delete(
                                f"{EVAL_API}/{selected_set_id}/versions/{v_id}"
                                f"?organization_id={ORG_ID}"
                            )
                            if del_code in (200, 204):
                                st.success("Deleted!")
                                st.rerun()
                            else:
                                st.error(f"Failed (HTTP {del_code})")
                                st.json(del_data)

                    # ── Add Criterion to this set ──────────────────────
                    st.divider()
                    st.markdown("#### ➕ Add a New Criterion")
                    st.caption(
                        "Generates a new criterion with AI and creates a new draft version "
                        "that keeps all existing criteria plus the new one."
                    )
                    new_crit_desc = st.text_area(
                        "Describe the new criterion",
                        placeholder="e.g. Evaluate whether the agent clearly explains the pricing structure",
                        key=f"new_crit_desc_{v_id}",
                    )
                    new_crit_hint = st.text_input(
                        "Name hint (optional)",
                        placeholder="e.g. pricing_clarity",
                        key=f"new_crit_hint_{v_id}",
                    )
                    if st.button("🧬 Generate & Add Criterion", key=f"add_crit_{v_id}"):
                        if not new_crit_desc or len(new_crit_desc) < 10:
                            st.error("Description must be at least 10 characters.")
                        else:
                            # Step 1: Generate the rubric via the builder agent
                            gen_payload = {
                                "organization_id": ORG_ID,
                                "description": new_crit_desc,
                            }
                            if new_crit_hint:
                                gen_payload["name_hint"] = new_crit_hint
                            with st.spinner("Generating rubric with AI…"):
                                gen_code, gen_data = api_post(
                                    f"/api/evals/optimization-workflows/{ORG_ID}/custom-evals/generate-preview",
                                    gen_payload,
                                    timeout=120,
                                )
                            if gen_code not in (200, 201):
                                st.error(f"Generation failed (HTTP {gen_code})")
                                st.json(gen_data)
                            else:
                                # Step 2: Create a new version copying existing criteria
                                # and appending the generated one
                                new_criterion = {
                                    "key": gen_data.get("suggested_slug", ""),
                                    "name": gen_data.get("suggested_name", ""),
                                    "rubric": gen_data.get("rubric", ""),
                                    "score_type": "integer_0_100",
                                    "weight": 1.0,
                                    "is_required": True,
                                }
                                ver_payload = {
                                    "organization_id": ORG_ID,
                                    "copy_from_active": True,
                                    "criteria": [new_criterion],
                                    "notes": f"Added criterion: {gen_data.get('suggested_name', new_crit_hint or 'new')}",
                                }
                                with st.spinner("Creating new draft version…"):
                                    ver_code, ver_data = api_post(
                                        f"{EVAL_API}/{selected_set_id}/versions"
                                        f"?organization_id={ORG_ID}",
                                        ver_payload,
                                    )
                                if ver_code in (200, 201):
                                    new_v_num = ver_data.get("version_number", "?")
                                    total_c = len(ver_data.get("criteria", []))
                                    st.success(
                                        f"✅ Draft version {new_v_num} created with {total_c} criteria. "
                                        "Publish it to make it active."
                                    )
                                    st.rerun()
                                else:
                                    st.error(f"Version creation failed (HTTP {ver_code})")
                                    st.json(ver_data)
