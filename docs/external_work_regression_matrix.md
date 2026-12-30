# External work regression matrix

This matrix maps R01 through R30 from the 0.9.0 unblock brief to regression tests.

Focused verification:

```bash
python -m pytest \
  tests/external_work \
  tests/test_implementation_checks.py \
  tests/test_implementation_change_scan.py \
  tests/test_todo_implementation_gate.py \
  tests/test_lock_lease_renewal.py \
  tests/test_next_action_expired_lock.py
```

| Requirement | Regression coverage |
| --- | --- |
| R01 | `test_known_unchanged_target_is_not_blocked_by_ambient_truncation` |
| R02, R03 | `test_unattributed_snapshot_delta_blocks_even_after_git_is_clean`, parameterized for dirty and committed changes |
| R04 | `test_exact_resolution_is_idempotent_and_does_not_mutate_target`, including source bytes, Git status, HEAD, and project registration comparisons |
| R05 | `test_resolving_one_target_does_not_bypass_other_pending_target`, with both target files compared after blocked finish |
| R06 | `test_explicit_target_cannot_be_excluded`; `test_command_status_cannot_be_excluded_with_external_target` |
| R07 | `test_command_status_cannot_be_excluded_with_external_target` covers pending, unknown, and recorded evidence; `test_interrupted_target_artifact_persistence_is_not_replayed` covers recovery of an interrupted command |
| R08 | `test_validation_attempt_cannot_be_excluded_with_external_target` covers passed and failed attempts; `test_changed_external_target_requires_current_validation_evidence` checks validation gating |
| R09 | `test_unavailable_target_keeps_finish_retryable`; `test_duplicate_project_uuid_blocks_finish_for_known_target`; `test_managed_command_rejects_symlinked_external_target`; `test_worktree_gitfile_is_discovered_and_duplicate_identity_is_ambiguous` |
| R10 | `test_target_resolution_rejects_malformed_and_mismatched_identity`; `test_external_resolution_cli_lists_read_only_and_returns_machine_evidence` |
| R11 | `test_resolution_rejects_wrong_task_and_finished_implementation`; `test_cancel_preserves_origin_resolution_without_target_record`; shared mutation-gate coverage in `test_expired_implementation_lock_is_not_resurrected` |
| R12 | `test_resolution_retry_recovers_after_atomic_save_before_error`; `test_external_resolution_cli_lists_read_only_and_returns_machine_evidence` invokes separate subprocesses |
| R13 | `test_resolution_replacement_preserves_stale_decision_history`; `test_previous_acknowledgement_is_rechecked_before_finish` |
| R14 | `test_origin_finish_retry_preserves_resolved_target_after_snapshot_failure` |
| R15 | `test_truncated_discovery_rechecks_34_known_unchanged_targets` compares every target registration, Git status, and HEAD before and after finish |
| R16 | `test_unattributed_snapshot_delta_blocks_even_after_git_is_clean`; `test_exact_resolution_is_idempotent_and_does_not_mutate_target`; `test_resolution_replacement_preserves_stale_decision_history` |
| R17 | `test_truncated_discovery_finalizes_explicit_work_in_two_targets` asserts one ExternalWork record per explicit target |
| R18 | `test_duplicate_project_uuid_blocks_finish_for_known_target` verifies blocked finish leaves target records, registration, status, and HEAD unchanged |
| R19 | `test_known_target_reconciles_when_ambient_discovery_fails` |
| R20 | `test_target_resolution_round_trip_and_legacy_default`; `test_project_archive_preserves_external_records_and_artifact_bytes` |
| R21 | `test_target_resolution_rejects_malformed_and_mismatched_identity`; `test_doctor_reports_pending_manifest_without_probing_target` |
| R22 | `test_resolution_compare_and_save_rejects_concurrent_manifest_change`; `test_concurrent_touch_cannot_be_overwritten_by_resolution`; `test_resolution_retry_recovers_after_atomic_save_before_error` |
| R23 | `test_cancel_preserves_origin_resolution_without_target_record` |
| R24 | `test_external_resolution_cli_lists_read_only_and_returns_machine_evidence`; `test_task_report_and_dashboard_project_run_history_without_resolving_targets`; `test_release_projection_windows_external_work_without_duplicate_counts` |
| R25 | `test_a_b_c_d_workflow_uses_target_local_records_and_offline_history` |
| R26 | `test_capture_preserves_destination_active_task_and_lock`; `test_capture_excludes_preexisting_unrelated_target_changes` |
| R27 | `test_interrupted_target_artifact_persistence_is_not_replayed` |
| R28 | `test_exact_command_target_ignores_ambient_truncation`; `test_exact_command_target_still_rejects_identity_ambiguity` |
| R29 | `test_previous_acknowledgement_is_rechecked_before_finish`; `test_target_write_before_ack_is_idempotent_on_retry`; `test_empty_touch_cleanup_can_retry_after_acknowledgement_failure` |
| R30 | `tests/test_implementation_checks.py`, `tests/test_implementation_change_scan.py`, and `tests/test_todo_implementation_gate.py` remain in the focused gate run above |

Resolution decisions remain origin-run evidence, not destination work records. The release projection test verifies that a not-in-scope decision does not add an external-work count.
