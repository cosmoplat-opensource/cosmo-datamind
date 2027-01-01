"""界面修复的可执行行为测试:每个用例在 node:vm 里运行 ui/modules 的真实代码(tests/frontend/ui-fixes.cjs)。"""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    "home_lists_only_pending_work_and_links_to_the_page_that_handles_it",
    "home_says_which_part_failed_instead_of_reporting_nothing_to_do",
    "home_without_an_ontology_or_model_points_to_the_first_steps",
    "home_ignores_replies_that_arrive_after_a_newer_visit",
    "action_log_csv_escapes_formula_prefixes",
    "viewing_the_unfinished_attempt_keeps_progress_polling",
    "starting_a_run_resets_the_attempt_toggle",
    "a_stale_attempt_reply_is_dropped_after_the_page_reloads",
    "a_failed_status_read_retries_with_backoff_and_recovers",
    "a_rejected_run_reports_the_reason",
    "a_wrong_model_id_can_be_corrected_and_retried_and_a_busy_reply_follows_the_running_job",
    "completed_results_with_a_few_unrun_attempts_are_scored_without_them",
    "questions_without_data_are_scored_by_refusal",
    "evaluation_pairs_list_the_questions_that_changed",
    "evaluation_reports_the_share_for_each_question_type",
    "evaluation_can_show_only_the_questions_with_problems",
    "a_starting_query_is_written_from_the_tables_at_hand",
    "a_starting_query_never_replaces_what_was_typed",
    "ontology_edits_are_described_in_words",
    "an_answer_is_added_to_the_question_set_with_its_query",
    "evaluation_results_unfit_to_quote_say_so_next_to_the_numbers",
    "evaluation_records_saved_before_the_health_check_still_open",
    "results_without_data_are_stored_and_summarised_as_empty",
    "steps_without_an_applicable_check_are_neutral_not_failed",
    "metric_source_without_a_column_shows_the_table_only",
    "copy_sql_preserves_original_text_for_each_result",
    "copy_uses_the_clipboard_api_and_falls_back_on_plain_http",
    "charts_are_disposed_before_their_container_is_cleared",
    "a_finished_answer_scrolls_to_its_question_not_to_the_last_chart",
    "scope_precheck_only_fires_for_a_limiting_phrase_and_not_twice_for_the_same_text",
    "an_unrecognised_scope_says_the_whole_database_will_be_built",
    "a_failed_scope_check_on_send_tells_the_user_and_does_not_build",
    "readable_view_keeps_the_hub_and_its_neighbours_whole_and_inside_the_graph",
    "graph_view_fits_when_legible_and_a_resize_never_overrides_the_user",
    "review_rows_demote_delete_and_keep_focus_on_the_toggled_checkbox",
    "a_running_task_refresh_keeps_unsaved_answers_and_backs_off_on_failure",
    "agent_studio_duplicate_creates_independent_unsaved_draft",
]


@pytest.mark.parametrize("case", CASES)
def test_ui_fix_behavior(case):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for executable frontend behavior tests")
    result = subprocess.run([node, str(ROOT / "tests/frontend/ui-fixes.cjs"), case],
                            cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
